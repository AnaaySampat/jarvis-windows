import { useState, useEffect, useCallback, useRef } from "react";
import { GestureRequests } from "../gestures/request";

const RECONNECT_MS = 3000;

async function resolveWsUrl(view) {
  let token = import.meta.env.VITE_JARVIS_WS_TOKEN || "";
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    token = (await invoke("get_ws_token")) || token;
  } catch {
    // Not running inside Tauri (e.g. Vite-only preview).
  }
  const query = new URLSearchParams();
  if (token) query.set("token", token);
  if (view !== "main") query.set("view", view);
  return `ws://127.0.0.1:8765${query.size ? `?${query}` : ""}`;
}
const MAX_UPLOAD_BYTES = 8 * 1024 * 1024;
const AGENT_TASK_CAP = 10;   // keep the last N autopilot tasks in the activity feed
const AGENT_SHOT_CAP = 30;   // keep the most recent N screenshots per task (bound memory)
const AUX_EVENTS = {
  overlay: new Set(["status", "screen", "overlay", "active_app", "permission_request"]),
  "browser-panel": new Set(["status", "screen", "browser_state", "control_state", "agent_task", "agent_step", "agent_shot", "agent_task_end"]),
  "control-overlay": new Set(["status", "screen", "control_state", "agent_task", "agent_step", "agent_shot", "agent_task_end"]),
};

// An approved action's result settles the row that was waiting for it (same type, oldest
// first), with the state the result itself reports: the backend's tool_activity._state.
export function settleApproved(rows, results) {
  if (!rows?.length) return rows;
  const out = rows.map((r) => ({ ...r }));
  for (const res of results || []) {
    const row = out.find((r) => r.state === "waiting_for_approval" && r.spec_type === res.type);
    if (!row) continue;
    row.state = res.status === "stopped" ? "stopped" : res.ok ? "completed"
      : ["unverified", "partial"].includes(res.status) ? "unconfirmed" : "failed";
    row.summary = String(res.message || "").slice(0, 200);
    row.elapsedMs = Math.max(0, Date.now() - row.startedAt);
  }
  return out;
}

export function viewAcceptsEvent(view, event) {
  return !AUX_EVENTS[view] || AUX_EVENTS[view].has(event);
}

// Keep recent observations within a byte budget as well as a per-task count.
// Older step text remains available after its screenshot is evicted.
export function boundAgentImages(tasks, budget = 8 * 1024 * 1024) {
  let remaining = budget;
  return [...tasks].reverse().map(task => {
    const items = [...task.items].reverse().filter(item => {
      if (item.kind !== "shot") return true;
      const size = (item.image || "").length;
      if (size > remaining) return false;
      remaining -= size;
      return true;
    }).reverse();
    return items.length === task.items.length ? task : { ...task, items };
  }).reverse();
}

export function agentTaskStatus(data) {
  if (data.stopped) return "stopped";
  if (data.status === "succeeded") return "done";
  if (["unverified", "partial", "blocked", "failed"].includes(data.status)) return data.status;
  return data.ok ? "done" : "failed";
}

// Fold the backend's staged `setup_progress` events (first-run asset download)
// into one UI state: { total, order:[key], items:{key:{label,status,error}}, complete }.
export function reduceSetupProgress(prev, data) {
  if (!data || typeof data !== "object") return prev;
  const stage = data.stage;
  // A "snapshot" is the backend replaying cumulative state to a late/reloading HUD
  // (so the setup screen survives the websocket-connect race). Adopt it wholesale.
  if (stage === "snapshot") {
    return {
      total: data.total || (data.order || []).length || 0,
      order: [...(data.order || [])],
      items: { ...(data.items || {}) },
      complete: !!data.complete,
    };
  }
  if (stage === "start") {
    return { total: data.total || 0, order: [], items: {}, complete: false };
  }
  const s = prev && !prev.complete
    ? { ...prev, order: [...prev.order], items: { ...prev.items } }
    : { total: data.total || 0, order: [], items: {}, complete: false };
  if (stage === "complete") { s.complete = true; return s; }
  const key = data.asset;
  if (key && (stage === "downloading" || stage === "done" || stage === "error")) {
    if (!s.items[key]) s.order.push(key);
    s.items[key] = { label: data.label || key, status: stage, error: data.error || "" };
  }
  return s;
}

export function useWebSocket(view = "main") {
  const [status, setStatus]         = useState("idle");
  const [messages, setMessages]     = useState([]);
  const [warnings, setWarnings]     = useState([]);
  const [sysInfo, setSysInfo]       = useState({ model_override: "", tts: "edge-tts", wakeWord: "hey_jarvis", ram: null, vram: null });
  const [isConnected, setIsConnected] = useState(false);
  const [wakeTriggered, setWakeTriggered] = useState(0); // increments on each wake event
  const [ocrResult, setOcrResult] = useState(null);      // latest camera OCR/translate result
  const [telemetry, setTelemetry] = useState(null);      // live CPU/RAM/GPU/disk/net/battery
  const [netInfo, setNetInfo]     = useState(null);      // local/public IP + location
  const [weather, setWeather]     = useState(null);      // current conditions + hourly
  const [schedule, setSchedule]   = useState(null);      // today's agenda items
  const [uiCommand, setUiCommand] = useState(null);      // {cmd, nonce} — JARVIS controlling the app
  const [permissionRequest, setPermissionRequest] = useState(null); // {id, kind, description}
  const [clarifyRequest, setClarifyRequest] = useState(null);       // {id, question} — autopilot mid-task question
  const [muted, setMutedState] = useState(false);        // persistent mute toggle (speech off, text on)
  const [commands, setCommands] = useState([]);          // executed-action log for the mini terminal
  const [recordings, setRecordings] = useState({});      // {audio,video,screen} active flags
  const [browserState, setBrowserState] = useState({ open: false, url: "", title: "", available: false, approved: false }); // JARVIS's own web browser
  const [controlState, setControlState] = useState({ armed: false, available: false, seconds_left: 0, paused: false }); // desktop mouse/keyboard control window
  const [screen, setScreen] = useState(null);            // home-screen look & layout (accent/bg/density/panels/order)
  const [alwaysOn, setAlwaysOn] = useState(false);       // continuous voice mode (no wake word)
  const [conversationMode, setConversationMode] = useState(false);
  const [activeApp, setActiveApp] = useState(null);      // foreground app {app,title,on_jarvis} for the floating pill
  const [overlay, setOverlayState] = useState({ enabled: true, mode: "except", apps: [] }); // floating-pill config
  const [setupProgress, setSetupProgress] = useState(null); // first-run asset download {total, order, items, complete}
  const [agentTasks, setAgentTasks] = useState([]); // autopilot activity feed: steps + screenshots per task
  const [conversations, setConversations] = useState([]); // saved-chat "Recents" metadata [{id,title,ts,count}]
  const [artifacts, setArtifacts] = useState([]);          // Artifacts list, newest first, without content
  const [artifact, setArtifact] = useState(null);          // the one open in the viewer, with versions
  const [memory, setMemory] = useState(null);             // Memory view snapshot {facts, playbooks, learned, conversations, current, location}
  const [teachState, setTeachState] = useState({});        // Memory ▸ Taught tasks (backend teach.state)
  const [teachWindows, setTeachWindows] = useState(null);   // windows offered for a recording
  const [routineResult, setRoutineResult] = useState(null);  // last Memory ▸ Routines save {ok, message}
  const [devicePairing, setDevicePairing] = useState(null); // active QR pairing payload {ok,payload,pin,host,...}
  const [devices, setDevices] = useState([]);              // paired-phone roster
  const [taskPasskeyState, setTaskPasskeyState] = useState(null);
  const [tvState, setTvState] = useState(null);
  const [mcpState, setMcpState] = useState(null);          // MCP servers {available, config, servers, result}
  const [connState, setConnState] = useState(null);        // Connectors {connectors:[…], mcp_available}
  const [waState, setWaState] = useState(null);            // WhatsApp channel {status, qr, number, error, enabled, allow}            // {config:{host,model}|null, result:{ok,summary}|null}

  const wsRef      = useRef(null);
  const gestureRequestsRef = useRef(null);
  if (gestureRequestsRef.current === null) gestureRequestsRef.current = new GestureRequests();
  const wsUrlRef   = useRef(null);
  const retryTimer = useRef(null);

  const connect = useCallback(() => {
    const url = wsUrlRef.current;
    if (!url) return;
    try {
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        if (wsRef.current !== ws) return;
        setIsConnected(true);
        clearTimeout(retryTimer.current);
        // The backend checks GitHub for a newer release (once a day) against this.
        if (view === "main") import("@tauri-apps/api/app")
          .then(({ getVersion }) => getVersion())
          .then((version) => {
            if (wsRef.current === ws && ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ type: "app_version", data: { version } }));
            }
          })
          .catch(() => {});        // not inside Tauri (Vite preview): no version, no check
      };

      ws.onmessage = (ev) => {
        if (wsRef.current !== ws) return;
        let msg;
        try { msg = JSON.parse(ev.data); } catch { return; }
        if (!viewAcceptsEvent(view, msg.event)) return;

        switch (msg.event) {
            case "gesture_result":
              gestureRequestsRef.current.receive(msg.data);
              break;
          case "status":
            setStatus(msg.data);
            break;
          case "transcription": {
            // Normal pipeline sends a plain string → one user bubble per turn.
            // Native-audio sends {text, uid} as the live transcript builds, so we
            // UPSERT a single bubble (otherwise every partial — "Can", "Can you",
            // "Can you stop"… — would spawn its own bubble).
            const d = msg.data;
            if (d && typeof d === "object" && d.uid != null) {
              setMessages(prev => prev.some(m => m.id === d.uid)
                ? prev.map(m => (m.id === d.uid ? { ...m, text: d.text } : m))
                : [...prev, { role: "user", text: d.text, id: d.uid }]);
            } else {
              setMessages(prev => [...prev, { role: "user", text: d, id: Date.now() + Math.random() }]);
            }
            break;
          }
          case "response":
            // Non-streamed reply (startup greeting, proactive alerts).
            setMessages(prev => [...prev, { role: "jarvis", text: msg.data, actions: [], id: Date.now() + Math.random() }]);
            break;
          case "history":
            // Restored conversation from last session. Only apply when the log is
            // still empty so an HMR/StrictMode reconnect can't wipe a live chat.
            if (Array.isArray(msg.data) && msg.data.length === 0) {
              setMessages([]);
            } else if (Array.isArray(msg.data) && msg.data.length) {
              setMessages(prev => prev.length ? prev : msg.data.map((m, i) => ({
                role: m.role, text: m.text, actions: [], finalized: true, id: `hist_${i}` })));
            }
            break;
          case "conversations":
            // The saved-chat "Recents" list (metadata only).
            setConversations(Array.isArray(msg.data) ? msg.data : []);
            break;
          case "memory":
            setMemory(msg.data || null);
            break;
          case "teach.state":
            setTeachState(msg.data || {});
            break;
          case "teach.windows":
            setTeachWindows(msg.data?.windows || []);
            break;
          case "artifacts":
            setArtifacts(Array.isArray(msg.data?.items) ? msg.data.items : []);
            break;
          case "artifact":
            setArtifact(msg.data || null);
            break;
          case "routine_saved":
            setRoutineResult({ ...(msg.data || {}) });    // a new object each time
            break;
          case "conversation_loaded":
            // Reopened an archived chat — replace the visible log unconditionally
            // (unlike "history", which only fills an empty log on reconnect).
            setMessages(Array.isArray(msg.data)
              ? msg.data.map((m, i) => ({ role: m.role, text: m.text, actions: [], finalized: true, id: `conv_${i}` }))
              : []);
            break;
          case "stream_start": {
            // Idempotent: the backend stamps a stream id; dedupe so duplicate
            // socket deliveries don't create multiple bubbles.
            const sid = msg.data?.sid;
            setMessages(prev => prev.some(m => m.id === sid)
              ? prev
              : [...prev, { role: "jarvis", text: "", actions: [], streaming: true, finalized: false, id: sid }]);
            break;
          }
          case "stream_delta": {
            const sid = msg.data?.sid;
            if (sid == null) break;
            // Upsert: if the matching bubble doesn't exist yet (delta delivered
            // before its stream_start, or after a mid-stream reset cleared it),
            // create it instead of dropping the text on the floor.
            setMessages(prev => prev.some(m => m.id === sid)
              ? prev.map(m => (m.id === sid && !m.finalized) ? { ...m, text: msg.data.text } : m)
              : [...prev, { role: "jarvis", text: msg.data.text, actions: [], streaming: true, finalized: false, id: sid }]);
            break;
          }
          case "response_end": {
            // Finalize + lock: a late/duplicate stream_delta can't overwrite this.
            // Upsert so the final text + action cards aren't lost if no bubble
            // matches sid (missed/deduped start, reset mid-stream, reordering).
            const sid = msg.data?.sid;
            if (sid == null) break;
            setMessages(prev => prev.some(m => m.id === sid)
              ? prev.map(m => m.id === sid
                  ? { ...m, text: msg.data.text, actions: msg.data.actions || [], streaming: false, finalized: true }
                  : m)
              : [...prev, { role: "jarvis", text: msg.data.text, actions: msg.data.actions || [], streaming: false, finalized: true, id: sid }]);
            break;
          }
          case "agent_message":
            // One agent passing work, a question or an answer to another (agent mode).
            if (msg.data?.from && msg.data?.to) {
              setMessages(prev => [...prev, { ...msg.data, role: "agents", id: Date.now() + Math.random() }]);
            }
            break;
          case "ocr_result":
            setOcrResult({ ...msg.data, id: Date.now() + Math.random() });
            break;
          case "action":
            // Append action results to the most recent Jarvis message (post-approval).
            setMessages(prev => {
              const next = [...prev];
              for (let i = next.length - 1; i >= 0; i--) {
                if (next[i].role === "jarvis") {
                  next[i] = { ...next[i], actions: [...(next[i].actions || []), ...msg.data],
                              toolActivity: settleApproved(next[i].toolActivity, msg.data) };
                  break;
                }
              }
              return next;
            });
            break;
          case "tool_activity": {
            // The reply's "Tools used" rows (backend tool_activity.py): running, then final.
            const { sid, rows } = msg.data || {};
            if (sid == null || !Array.isArray(rows)) break;
            setMessages(prev => prev.some(m => m.id === sid)
              ? prev.map(m => (m.id === sid ? { ...m, toolActivity: rows } : m))
              : [...prev, { role: "jarvis", text: "", actions: [], toolActivity: rows, streaming: true, finalized: false, id: sid }]);
            break;
          }
          case "warning":
            setWarnings(prev => [...prev, { text: msg.data, id: Date.now() + Math.random() }]);
            break;
          case "update_available":
            setWarnings(prev => [...prev, {
              text: `JARVIS ${msg.data?.version} is available.`,
              link: msg.data?.url, id: Date.now() + Math.random(),
            }]);
            break;
          case "sysinfo":
          case "config":
            // Same payload shape; the backend emits both for legacy reasons.
            setSysInfo(prev => ({ ...prev, ...msg.data }));
            break;
          case "wake_triggered":
            setWakeTriggered(prev => prev + 1);
            break;
          case "telemetry":
            setTelemetry(msg.data);
            break;
          case "netinfo":
            setNetInfo(msg.data);
            break;
          case "weather":
            setWeather(msg.data);
            break;
          case "schedule":
            setSchedule(msg.data);
            break;
          case "ui_action":
            setUiCommand({ cmd: msg.data, nonce: Date.now() + Math.random() });
            break;
          case "permission_request":
            setPermissionRequest(msg.data);
            break;
          case "setup_progress":
            setSetupProgress((prev) => reduceSetupProgress(prev, msg.data));
            break;
          case "clarify_request":
            setClarifyRequest(msg.data);
            break;
          case "mute":
            setMutedState(!!msg.data);
            break;
          case "command_log":
            // Append executed actions; keep the most recent 100.
            setCommands(prev => [...prev, ...(Array.isArray(msg.data) ? msg.data : [msg.data])].slice(-100));
            break;
          case "recordings":
            setRecordings(msg.data || {});
            break;
          case "browser_state":
            setBrowserState(msg.data || { open: false, url: "", title: "", available: false, approved: false });
            break;
          case "control_state":
            setControlState(msg.data || { armed: false, available: false, seconds_left: 0 });
            break;
          case "screen":
            if (msg.data) setScreen(msg.data);
            break;
          case "always_on":
            setAlwaysOn(!!msg.data);
            break;
          case "conversation_mode":
            setConversationMode(!!msg.data);
            break;
          case "active_app":
            setActiveApp(msg.data || null);
            break;
          case "overlay":
            if (msg.data) setOverlayState(msg.data);
            break;
          // ── Remote mobile control (Tailscale + QR pairing) ────────────────
          case "device.pairing":
            setDevicePairing(msg.data || null);
            break;
          case "device.list":
            setDevices(Array.isArray(msg.data) ? msg.data : []);
            break;
          case "device.passkey_state":
            setTaskPasskeyState(msg.data || null);
            break;
          case "tv.state":
            setTvState(msg.data || null);
            break;
          case "mcp.state":
            setMcpState(msg.data || null);
            break;
          case "whatsapp.state":
            setWaState(msg.data || null);
            break;
          case "connectors.state":
            setConnState(msg.data || null);
            break;
          // ── Agent Activity feed (autopilot steps + page screenshots) ──────
          case "agent_task": {
            const d = msg.data || {};
            if (!d.id) break;
            if (view === "browser-panel" && d.kind !== "browser") break;
            if (view === "control-overlay" && d.kind !== "computer") break;
            setAgentTasks(prev => {
              // Reconnecting HUDs receive the current active tasks again. Keep
              // observations already displayed for that ID while accepting the
              // backend's fresh declaration that it is still running.
              const prior = prev.find(t => t.id === d.id);
              return [
                ...prev.filter(t => t.id !== d.id),
                { id: d.id, kind: d.kind, goal: d.goal || "", source: d.source || "", agent: d.agent || "",
                  items: prior?.items || [], status: "running", summary: "" },
              ].slice(-(view === "main" ? AGENT_TASK_CAP : 1));
            });
            break;
          }
          case "agent_step": {
            const d = msg.data || {};
            setAgentTasks(prev => prev.map(t => t.id === d.id
              ? { ...t, items: [...t.items, { kind: "step", line: d.line || "", ok: d.ok !== false }] }
              : t));
            break;
          }
          case "agent_shot": {
            const d = msg.data || {};
            if (!d.image) break;
            setAgentTasks(prev => boundAgentImages(prev.map(t => {
              if (t.id !== d.id) return t;
              const items = [...t.items, { kind: "shot", image: d.image }];
              // Drop the oldest screenshots beyond the cap (step rows are tiny, kept).
              let shots = items.filter(it => it.kind === "shot").length;
              while (shots > (view === "main" ? AGENT_SHOT_CAP : 1)) {
                const idx = items.findIndex(it => it.kind === "shot");
                if (idx < 0) break;
                items.splice(idx, 1);
                shots--;
              }
              return { ...t, items };
            })));
            break;
          }
          case "agent_task_end": {
            const d = msg.data || {};
            setAgentTasks(prev => prev.map(t => t.id === d.id
              ? { ...t, status: agentTaskStatus(d), summary: d.summary || "" }
              : t));
            break;
          }
        }
      };

      ws.onclose = () => {
        // Guard against stale sockets (React StrictMode mounts effects twice)
        if (wsRef.current !== ws) return;
        gestureRequestsRef.current.close();
        // The old connection can no longer establish consent or report task
        // completion. Keep its audit history, but stop presenting it as live.
        // Fresh backend snapshots/events restore state after reconnect.
        wsRef.current = null;
        setIsConnected(false);
        setControlState({ armed: false, available: false, seconds_left: 0, paused: false });
        setAgentTasks(prev => prev.map(task => task.status === "running"
          ? { ...task, status: "unverified", summary: "Connection lost; task completion could not be verified." }
          : task));
        setPermissionRequest(null);
        setClarifyRequest(null);
        setStatus("idle");
        retryTimer.current = setTimeout(connect, RECONNECT_MS);
      };

      ws.onerror = () => ws.close();
    } catch {
      retryTimer.current = setTimeout(connect, RECONNECT_MS);
    }
  }, [view]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      wsUrlRef.current = await resolveWsUrl(view);
      if (!cancelled) connect();
    })();
    return () => {
      cancelled = true;
      clearTimeout(retryTimer.current);
      const sock = wsRef.current;
      gestureRequestsRef.current.close();
      wsRef.current = null;
      sock?.close();
    };
  }, [connect, view]);

  // The armed control window auto-expires after a bounded time, but the backend
  // only emits control_state on arm/disarm — so without this the "CONTROLLING"
  // banner could linger after the window already lapsed. Clear it locally when
  // its countdown runs out; a fresh arm pushes a new state and resets the timer.
  useEffect(() => {
    if (!controlState.armed || !controlState.seconds_left) return;
    const t = setTimeout(
      () => setControlState(s => ({ ...s, armed: false, seconds_left: 0 })),
      controlState.seconds_left * 1000,
    );
    return () => clearTimeout(t);
  }, [controlState.armed, controlState.seconds_left]);

  const dismissWarning = useCallback((id) => {
    setWarnings(prev => prev.filter(w => w.id !== id));
  }, []);

  const clearAgentTasks = useCallback(() => setAgentTasks([]), []);

  // Single send guard for every outgoing message: serialise + write only when
  // the socket is open. Returns whether the payload was actually sent so callers
  // can couple local state updates to a successful send.
  const wsSend = useCallback((payload) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      try {
        wsRef.current.send(JSON.stringify(payload));
        return true;
      } catch {
        return false;
      }
    }
    return false;
  }, []);

  const sendConfig = useCallback((cfg) => {
    wsSend({ type: "set_config", data: cfg });
  }, [wsSend]);

  // Ask the backend to re-discover the available models per the active keys
  // (Phase 3). The refreshed list arrives via a sysinfo/config push. Called when
  // the Settings panel opens; cheap (backend skips the network if creds unchanged).
  const refreshModels = useCallback(() => {
    wsSend({ type: "refresh_models" });
  }, [wsSend]);

  // Smart routing: re-discover the models and rank them again now (the backend
  // otherwise re-ranks only when a key is added). Progress + outcome arrive in
  // sysinfo.routing.
  const rerankModels = useCallback(() => {
    wsSend({ type: "rerank_models" });
  }, [wsSend]);

  // Re-run first-run setup: re-fetch any missing/corrupt runtime asset (Chromium /
  // Whisper / Piper). Driven by the SetupProgress "Retry" button and the Settings
  // "Repair components" action; progress streams back as setup_progress events.
  const repairSetup = useCallback(() => {
    wsSend({ type: "rerun_setup" });
  }, [wsSend]);

  const sendMessage = useCallback((text, taskTier = "") => {   // "" = the saved level
    if (wsSend({ type: "text_input", data: { text, task_tier: taskTier } })) {
      setMessages(prev => [...prev, { role: "user", text, id: Date.now() + Math.random() }]);
    }
  }, [wsSend]);

  // Fire a backend command (quick-action buttons) without echoing a user
  // bubble — the [ACTION] result + Jarvis reply surface on their own.
  const sendCommand = useCallback((text) => {
    wsSend({ type: "text_input", data: text });
  }, [wsSend]);

  const triggerListen = useCallback(() => {
    wsSend({ type: "trigger_listen" });
  }, [wsSend]);

  // End the current listening turn now and transcribe what was captured (overlay
  // ✓ button, and push-to-talk key release). Distinct from stopSpeech, which
  // cancels/drops the turn.
  const finishListen = useCallback(() => {
    wsSend({ type: "finish_listen" });
  }, [wsSend]);

  // Push-to-talk start (Ctrl+Space pressed): records until release (finishListen),
  // ignoring silence so a pause mid-sentence doesn't cut you off.
  const pttStart = useCallback(() => {
    return wsSend({ type: "trigger_listen", data: { ptt: true } });
  }, [wsSend]);

  const stopSpeech = useCallback(() => {
    wsSend({ type: "stop_speech" });
  }, [wsSend]);

  // Panic stop for JARVIS's hands: disarm desktop mouse/keyboard control and
  // revoke browser-autopilot consent immediately. Optimistically clears local
  // state; the backend confirms via control_state / browser_state.
  const stopControl = useCallback(() => {
    setControlState({ armed: false, available: true, seconds_left: 0, paused: false });
    wsSend({ type: "stop_control" });
  }, [wsSend]);

  // Pause / resume the running computer-control autopilot loop (the control
  // overlay's Pause button). Optimistically reflects the flag; the backend
  // confirms via a control_state push.
  const pauseControl = useCallback((paused) => {
    setControlState(s => ({ ...s, paused: !!paused }));
    wsSend({ type: "pause_control", data: { paused: !!paused } });
  }, [wsSend]);

  // Send a live correction to the running computer-control task (the overlay's
  // textbox) — injected into the operator's next step decision.
  const sendCorrection = useCallback((text) => {
    const t = (text || "").trim();
    if (t) wsSend({ type: "agent_correction", data: { text: t } });
  }, [wsSend]);

  // Persistent mute toggle. Optimistically flips local state; the backend
  // confirms via a "mute" event.
  const setMute = useCallback((next) => {
    setMutedState(next);
    wsSend({ type: "set_mute", data: { muted: next } });
  }, [wsSend]);

  const resetConversation = useCallback(() => {
    wsSend({ type: "reset" });
    setMessages([]);
  }, [wsSend]);

  // Save the current chat to Recents and start fresh (vs resetConversation, which
  // discards it). Optimistically clears the visible log.
  const newConversation = useCallback(() => {
    wsSend({ type: "new_conversation" });
    setMessages([]);
  }, [wsSend]);

  // Reopen an archived conversation (the current one is auto-saved to Recents).
  const openConversation = useCallback((id) => {
    wsSend({ type: "open_conversation", data: { id } });
  }, [wsSend]);

  // Permanently remove a conversation from Recents. Optimistic.
  const deleteConversation = useCallback((id) => {
    setConversations(prev => prev.filter(c => c.id !== id));
    wsSend({ type: "delete_conversation", data: { id } });
  }, [wsSend]);

  // Re-pull the Recents list (e.g. when the history drawer opens).
  const listConversations = useCallback(() => {
    wsSend({ type: "list_conversations" });
  }, [wsSend]);

  // Wipe the whole Recents archive. Optimistic.
  const clearConversations = useCallback(() => {
    setConversations([]);
    wsSend({ type: "clear_conversations" });
  }, [wsSend]);

  // Memory view: pull the snapshot, teach a fact, forget one item by id.
  const listMemory = useCallback(() => wsSend({ type: "memory_list" }), [wsSend]);
  const rememberFact = useCallback((text) => wsSend({ type: "memory_remember", data: { text } }), [wsSend]);
  const forgetMemory = useCallback((kind, id) => wsSend({ type: "memory_forget", data: { kind, id } }), [wsSend]);
  // Taught tasks: record / finish / save / test-run (backend teach.*, local only).
  const teachSend = useCallback((cmd, data = {}) => {
    if (cmd === "windows") setTeachWindows(null);
    wsSend({ type: `teach.${cmd}`, data });
  }, [wsSend]);
  const teach = { state: teachState, windows: teachWindows, send: teachSend };
  // Artifacts viewer: list / open / close / save / restore / delete (backend handle_artifact).
  const artifactCmd = useCallback((cmd, id = "", extra = {}) =>
    wsSend({ type: "artifact", data: { do: cmd, id, ...extra } }), [wsSend]);
  const saveRoutine = useCallback((r) => wsSend({ type: "routine_save", data: r }), [wsSend]);
  // With a name (the simple home), the chat shows what started the reply, as the phone does.
  const runRoutine = useCallback((id, name) => {
    if (name) setMessages(prev => [...prev, { role: "user", text: `Run ${name}`, id: Date.now() + Math.random() }]);
    wsSend({ type: "routine_run", data: { id } });
  }, [wsSend]);

  // Approve/Deny a gated dangerous action.
  const respondPermission = useCallback((id, approved) => {
    wsSend({ type: "permission_response", data: { id, approved } });
    setPermissionRequest(null);
  }, [wsSend]);

  // Answer (or skip) an autopilot mid-task clarify question.
  const respondClarify = useCallback((id, answer) => {
    wsSend({ type: "clarify_response", data: { id, answer } });
    setClarifyRequest(null);
  }, [wsSend]);

  // Run an action spec deterministically (Skills/Power buttons), bypassing the
  // LLM. Destructive actions still hit the Approve/Deny gate on the backend.
  const runAction = useCallback((spec) => {
    wsSend({ type: "run_action", data: { spec } });
  }, [wsSend]);

  const gestureAction = useCallback((action, data = {}) =>
    gestureRequestsRef.current.request((payload) => wsSend({type:"gesture_action",data:payload}), action, data),
  [wsSend]);

  // Open or close JARVIS's own web browser from the HUD toggle.
  const setBrowserOpen = useCallback((open) => {
    wsSend({ type: "browser_control", data: { open } });
  }, [wsSend]);

  // Home-screen customization (accent/background/density/panels/order). Sends a
  // patch; the backend persists it and broadcasts the full new config back.
  const sendScreen = useCallback((patch) => {
    wsSend({ type: "set_screen", data: patch });
  }, [wsSend]);

  // Toggle always-on continuous voice mode (no wake word).
  const setAlwaysOnMode = useCallback((on) => {
    wsSend({ type: "set_always_on", data: { on } });
  }, [wsSend]);

  // Toggle natural conversation mode (shorter, chattier replies).
  const setConversationModeOn = useCallback((on) => {
    wsSend({ type: "set_conversation_mode", data: { on } });
  }, [wsSend]);

  // Update the floating-overlay config (enabled / mode / hide-list). Optimistic.
  const setOverlay = useCallback((patch) => {
    setOverlayState(prev => ({ ...prev, ...patch }));
    wsSend({ type: "set_overlay", data: patch });
  }, [wsSend]);

  // Send precise browser-GPS coordinates (+ accuracy in metres) so weather and
  // distances are accurate to the user.
  const sendLocation = useCallback((lat, lon, accuracy) => {
    wsSend({ type: "set_location", data: { lat, lon, accuracy } });
  }, [wsSend]);

  // Pin a manual location (by place name → backend geocodes it) or clear it.
  // Overrides browser-GPS/IP everywhere (weather, places, distances, autopilot).
  const sendManualLocation = useCallback((data) => {
    wsSend({ type: "set_manual_location", data: data || {} });
  }, [wsSend]);

  // Attach a file in chat: read it as a data URL and send to the backend (images
  // → vision, PDFs/text → extracted + answered). Shows a local "📎 file" bubble.
  const sendUpload = useCallback((file, prompt = "", taskTier = "") => {
    if (!file || wsRef.current?.readyState !== WebSocket.OPEN) return;
    if (file.size > MAX_UPLOAD_BYTES) {
      setWarnings(prev => [...prev, {
        text: `Upload too large. Please choose a file under ${MAX_UPLOAD_BYTES / (1024 * 1024)} MB.`,
        id: Date.now() + Math.random(),
      }]);
      return;
    }
    const reader = new FileReader();
    reader.onerror = () => {
      setWarnings(prev => [...prev, { text: `Couldn't read ${file.name}.`, id: Date.now() + Math.random() }]);
    };
    reader.onload = () => {
      if (wsRef.current?.readyState !== WebSocket.OPEN) return;
      setMessages(prev => [...prev, {
        role: "user",
        text: `📎 ${file.name}${prompt ? " — " + prompt : ""}`,
        id: Date.now() + Math.random(),
      }]);
      wsSend({
        type: "chat_upload",
        data: {
          name: file.name, mime: file.type, data: reader.result, prompt,
          task_tier: taskTier,
        },
      });
    };
    reader.readAsDataURL(file);
  }, [wsSend]);

  // ── Remote mobile control senders ───────────────────────────────────────
  // Mint a fresh QR pairing challenge (the payload streams back as device.pairing).
  const createPairing = useCallback((name = "Aura phone") => {
    wsSend({ type: "device.pairing_create", data: { device_name: name } });
  }, [wsSend]);
  // Pull the paired-device roster (device.list event).
  const listDevices = useCallback(() => {
    wsSend({ type: "device.list" });
  }, [wsSend]);
  // Revoke a device and kill its live sockets immediately.
  const revokeDevice = useCallback((id) => {
    wsSend({ type: "device.revoke", data: { device_id: id } });
  }, [wsSend]);
  const loadTaskPasskey = useCallback(() => wsSend({ type: "device.passkey_state" }), [wsSend]);
  const setTaskPasskey = useCallback((passkey) => wsSend({
    type: "device.passkey_set", data: { passkey },
  }), [wsSend]);

  // Send a captured camera frame (base64 data URL) for OCR + translation.
  const sendOcr = useCallback((image, from = "auto", to = "en") => {
    const requestId = Date.now() + Math.random();
    return wsSend({ type: "ocr_translate", data: { image, from, to, requestId } })
      ? requestId
      : null;
  }, [wsSend]);

  return {
    status, messages, warnings, sysInfo, isConnected, wakeTriggered, ocrResult,
    telemetry, netInfo, weather, schedule, uiCommand, permissionRequest, clarifyRequest, muted,
    commands, recordings, browserState, controlState, screen, alwaysOn, conversationMode,
    activeApp, overlay, agentTasks, conversations, setupProgress,
    devicePairing, devices, tvState, waState, mcpState, connState,
    createPairing, listDevices, revokeDevice, taskPasskeyState, loadTaskPasskey, setTaskPasskey,
    dismissWarning, clearAgentTasks, sendConfig, refreshModels, rerankModels, repairSetup, sendMessage, sendCommand, triggerListen, stopSpeech,
    stopControl, pauseControl, sendCorrection, finishListen, pttStart,
    resetConversation, newConversation, openConversation, deleteConversation, listConversations, clearConversations,
    memory, listMemory, rememberFact, forgetMemory, saveRoutine, runRoutine, routineResult, teach,
    artifacts, artifact, artifactCmd,
    sendOcr, sendLocation, sendManualLocation, respondPermission, respondClarify, setMute, runAction,
    setBrowserOpen, sendUpload, sendScreen, setAlwaysOnMode, setConversationModeOn,
    setOverlay, wsSend, gestureAction,
  };
}
