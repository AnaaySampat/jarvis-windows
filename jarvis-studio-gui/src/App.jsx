import LocalFeatures from "./components/LocalFeatures";
import { useLocalExploration } from "./hooks/useLocalExploration";
import { useState, useEffect, useRef, useMemo, useCallback } from "react";
import { useWebSocket } from "./hooks/useWebSocket";
import { JarvisHUD, DIRECTIONS } from "./hud/HudApp";
import Settings from "./components/Settings";
import Onboarding from "./components/Onboarding";
import SetupProgress from "./components/SetupProgress";
import BootOverlay from "./components/BootOverlay";
import Customize from "./components/Customize";
import AgentActivity from "./components/AgentActivity";
import CameraOCR from "./components/CameraOCR";
import CommandPalette from "./components/CommandPalette";
import { Icon } from "./hud/icons";
import { AGENT_PICKS, agentPick } from "./hud/agents";
import { syncBrowserPanel } from "./components/browserPanelWindow";
import { syncControlOverlay } from "./components/controlOverlayWindow";
import { useGestureModes } from "./gestures/useGestureModes";
import { WebcamCamera } from "./gestures/webcam";
import { windowsGestureHost } from "./gestures/windowsHost";
import GestureWorkspace from "./gestures/GestureWorkspace";
import { syncAuxiliaryWindow, voiceOverlayVisible } from "./components/auxiliaryWindows";
import { controlPresentation, shouldShowControlTint, startControlTintLease } from "./components/controlTint";

// Section name (as JARVIS says it) → panels-state key. Module-scope constant —
// it never changes, so there's no reason to rebuild it on every render.
const SECTION_KEY = {
  system: "system", power_panel: "power", weather: "weather",
  network: "network", agenda: "agenda", schedule: "agenda", terminal: "terminal",
};

// Settings pages the command palette can open directly (ids from Settings.jsx).
const SETTINGS_PAGES = [
  ["ai", "Intelligence", "spark", "provider model llm vertex ollama"],
  ["keys", "API Keys", "key", "groq gemini openai anthropic credentials"],
  ["routing", "Routing & Quota", "route", "rate limit benched rank"],
  ["autopilot", "Autopilot", "cursor", "operator browser desktop"],
  ["gestures", "Gestures", "camera", "hand gesture camera practice motion hands free"],
  ["voice", "Voice", "volume", "tts wake word heartbeat digest alerts"],
  ["interface", "Interface", "layout", "overlay pill shortcuts"],
  ["files", "Files & Location", "folder", "storage folders location skills"],
  ["devices", "Devices", "phone", "phone pairing tv whatsapp"],
  ["connectors", "Connectors", "plug", "connect gmail email github notion calendar todoist home assistant zapier apps integrations"],
  ["mcp", "MCP Servers", "plug", "tools integrations"],
  ["system", "System", "wrench", "repair components ram"],
];

// Mid-task clarify dialog: the autopilot hit genuine ambiguity and asked ONE
// question. Holds its own input state so typing doesn't re-render the whole app.
function ClarifyPrompt({ request, onRespond }) {
  const [answer, setAnswer] = useState("");
  useEffect(() => { setAnswer(""); }, [request?.id]);
  if (!request) return null;
  const submit = () => onRespond(request.id, answer.trim());
  return (
    <div className="perm-overlay">
      <div className="perm-dialog perm-dialog--ask" role="alertdialog" aria-modal="true" aria-label="JARVIS needs your input">
        <div className="perm-icon"><Icon name="caps" size={34} stroke={1.4} /></div>
        <div className="perm-kicker">JARVIS has a question</div>
        <div className="perm-desc">{request.question}</div>
        <input
          className="clarify-input"
          autoFocus
          value={answer}
          onChange={(e) => setAnswer(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && answer.trim()) submit(); }}
          placeholder="Type your answer…"
        />
        <div className="perm-actions">
          <button className="perm-deny" onClick={() => onRespond(request.id, "")}>Skip</button>
          <button className="perm-approve" disabled={!answer.trim()} onClick={submit}>Send</button>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const [exploring, exploreLocal] = useLocalExploration();
  const {
    status, messages, warnings, sysInfo, isConnected, ocrResult, sendOcr,
    telemetry, netInfo, weather, schedule, uiCommand, permissionRequest, clarifyRequest, muted,
    commands, recordings, browserState, controlState, screen, alwaysOn, conversationMode,
    overlay, activeApp, agentTasks, conversations, setupProgress,
    devicePairing, devices, tvState, waState, mcpState, connState,
    createPairing, listDevices, revokeDevice, taskPasskeyState, loadTaskPasskey, setTaskPasskey,
    dismissWarning, clearAgentTasks, sendConfig, refreshModels, rerankModels, repairSetup, sendMessage,
    resetConversation, newConversation, openConversation, deleteConversation, listConversations, clearConversations,
    memory, listMemory, rememberFact, forgetMemory, saveRoutine, runRoutine, routineResult, teach,
    artifacts, artifact, artifactCmd,
    sendLocation, sendManualLocation, triggerListen, stopSpeech,
    stopControl, finishListen, pttStart,
    respondPermission, respondClarify, setMute, runAction, setBrowserOpen, sendUpload,
    sendScreen, setAlwaysOnMode, setConversationModeOn, wsSend, gestureAction,
  } = useWebSocket();

  // App owns the overlay state so JARVIS can drive them via ui_action too.
  const [chatOpen, setChatOpen] = useState(false);
  const [showSettings, setShowSettings] = useState(false);
  const [handsFreeOpen, setHandsFreeOpen] = useState(false);
  const closeHandsFree = useCallback(() => setHandsFreeOpen(false), []);
  const [settingsPage, setSettingsPage] = useState(null);   // section to open Settings at
  const [skillsOpen, setSkillsOpen] = useState(false);
  const openHandsFree = useCallback(() => { setChatOpen(false); setSkillsOpen(false); setShowSettings(false); setHandsFreeOpen(true); }, []);
  const [capsOpen, setCapsOpen] = useState(false);
  const [powerOpen, setPowerOpen] = useState(false);
  const [memoryOpen, setMemoryOpen] = useState(false);
  const [artifactsOpen, setArtifactsOpen] = useState(false);
  const [customizeOpen, setCustomizeOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const [cameraOpen, setCameraOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [toast, setToast] = useState(null);   // {text, id} — brief confirmation pill
  const notify = useCallback((text) => setToast({ text, id: Date.now() }), []);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 2200);
    return () => clearTimeout(t);
  }, [toast]);

  const openSettings = useCallback((page = null) => {
    setHandsFreeOpen(false);
    setSettingsPage(page);
    setShowSettings(true);
  }, []);

  const gestureCamera=useMemo(()=>new WebcamCamera(),[]);
  const gestureHost=useMemo(()=>windowsGestureHost({
    listen:triggerListen,pttStart,finishListen,stopSpeech,request:gestureAction,
    order:screen?.order||{left:["system","power","agenda"],right:["weather","network","terminal"]},
    sendScreen,routines:Array.isArray(memory?.routines)?memory.routines:[],runRoutine,
    ready:status==="idle" && !agentTasks.some((task)=>task.status==="running"),
    armControl:()=>runAction({type:"computer",do:"arm"}),
    availability: {
      pc: { ready: Boolean(isConnected && controlState.armed), detail: controlState.armed ? "PC controls are armed. Keep JARVIS visible beside your presentation." : isConnected ?
        "Enable PC controls, then keep JARVIS visible beside your presentation." : "Connect JARVIS to its local backend first.",
        setupLabel: "Enable PC controls", setup: () => runAction({type:"computer",do:"arm"}) },
      tv: { ready: isConnected ? undefined : false, detail: "Pair your TV in Devices. Keep JARVIS visible while using gestures.",
        setupLabel: "Open Devices", setup: () => openSettings("devices") },
      media: { ready: isConnected, detail: isConnected ? "Controls music playing on this PC." : "Start the JARVIS backend to control music." },
    },
  }),[triggerListen,pttStart,finishListen,stopSpeech,gestureAction,screen,sendScreen,memory,runRoutine,status,agentTasks,runAction,isConnected,openSettings,controlState.armed]);
  const gestures=useGestureModes({
    camera:gestureCamera,enabled:true,host:gestureHost, listening:status === "listening",
    blocked:Boolean(permissionRequest||clarifyRequest),
    canListen:status==="idle" && !agentTasks.some((task)=>task.status==="running"),
    latestReply:[...messages].reverse().find((message)=>message.role==="jarvis")?.text||"",
  });
  useEffect(()=>()=>{void gestureCamera.stop();},[gestureCamera]);
  useEffect(()=>{if(gestures.config.mode==="routines")listMemory();},[gestures.config.mode,listMemory]);

  // Keyboard: Ctrl+, opens Settings (the desktop-app convention), Ctrl+K the command
  // palette, and Esc closes the topmost panel. Panels that use Esc themselves first
  // (Settings, the palette, a zoomed screenshot, chat's Recents) call preventDefault.
  const blocking = !!permissionRequest || !!clarifyRequest;
  useEffect(() => {
    const onKey = (e) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && e.key === ",") { e.preventDefault(); openSettings(); return; }
      if (mod && e.key.toLowerCase() === "k" && !showSettings && !blocking) {
        e.preventDefault(); setPaletteOpen((o) => !o); return;
      }
      if (e.key !== "Escape" || e.defaultPrevented || showSettings || paletteOpen || blocking) return;
      const open = [
        [cameraOpen, setCameraOpen], [customizeOpen, setCustomizeOpen], [activityOpen, setActivityOpen], [memoryOpen, setMemoryOpen],
        [powerOpen, setPowerOpen], [chatOpen, setChatOpen], [skillsOpen, setSkillsOpen], [capsOpen, setCapsOpen],
        [artifactsOpen, setArtifactsOpen],
      ].find(([isOpen]) => isOpen);
      if (open) { e.preventDefault(); open[1](false); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [openSettings, showSettings, paletteOpen, blocking, customizeOpen, activityOpen, memoryOpen,
      powerOpen, chatOpen, skillsOpen, capsOpen, cameraOpen, artifactsOpen]);

  // Effective HUD config: the base preset recolored by the user/JARVIS screen
  // settings. Memoized so it keeps a stable identity across the many re-renders
  // driven by the websocket hot path (telemetry ~1.5s, stream_delta many/sec) —
  // otherwise a fresh object every render cascades new props through the whole
  // HUD tree and defeats any child memoization.
  const hudConfig = useMemo(() => ({
    ...DIRECTIONS[0],
    accent: screen?.accent || DIRECTIONS[0].accent,
    accent2: screen?.accent2 || DIRECTIONS[0].accent2,
    rgb: screen?.rgb || DIRECTIONS[0].rgb,
  }), [screen?.accent, screen?.accent2, screen?.rgb]);

  // The menus outside the HUD stage (Settings, Customize, dialogs) take the same
  // accent, so a theme change recolours the whole app rather than just the HUD.
  useEffect(() => {
    const root = document.documentElement.style;
    root.setProperty("--accent", hudConfig.accent);
    root.setProperty("--accent-soft", hudConfig.accent2);
  }, [hudConfig.accent, hudConfig.accent2]);

  // Collapsible data panels — expanded by default; terminal starts collapsed.
  const [panels, setPanels] = useState({
    system: true, power: true, weather: true, network: true, agenda: true, terminal: false,
  });
  const togglePanel = useCallback((key, val) =>
    setPanels((p) => ({ ...p, [key]: val === undefined ? !p[key] : val })), []);
  const setAllPanels = useCallback((open) =>
    setPanels((p) => Object.fromEntries(Object.keys(p).map((k) => [k, open]))), []);

  // Save the read-only-terminal directory allowlist (Skills panel + Settings).
  const saveDirs = useCallback((dirs) => sendConfig({ allowed_dirs: dirs }), [sendConfig]);
  // Chat ▸ code block ▸ Preview: the backend opens the page in the default browser.
  const previewHtml = useCallback((html) => wsSend({ type: "preview_html", data: { html } }), [wsSend]);

  // ── Precise location for accurate weather + distances (browser GPS → backend) ─
  // enableHighAccuracy:true asks Windows for WiFi-based positioning (~tens–hundreds
  // of metres) instead of coarse IP geolocation, which was 2–3 km off. maximumAge:0
  // forces a fresh fix (not a stale cached one); we keep the MOST accurate reading
  // and let watchPosition refine it for ~30 s (the first fix is often coarse and
  // tightens as more readings arrive), then stop the sensor.
  const coordsRef = useRef(null);
  useEffect(() => {
    if (!navigator.geolocation) return;
    let best = null;
    const opts = { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 };
    const onPos = (pos) => {
      const { latitude, longitude, accuracy } = pos.coords;
      if (!best || accuracy < best.accuracy) {       // keep the tightest fix seen
        best = { lat: latitude, lon: longitude, accuracy };
        coordsRef.current = best;
        sendLocation(best.lat, best.lon, accuracy);
      }
    };
    navigator.geolocation.getCurrentPosition(onPos, () => {}, opts);
    const watchId = navigator.geolocation.watchPosition(onPos, () => {}, opts);
    const stop = setTimeout(() => navigator.geolocation.clearWatch(watchId), 30000);
    return () => { navigator.geolocation.clearWatch(watchId); clearTimeout(stop); };
  }, [sendLocation]);

  // ── Global Ctrl+Space (registered in Rust) → push-to-talk ───────────────────
  // Hold to talk: pressing emits "ptt-start" (begin recording, ignore silence),
  // releasing emits "ptt-stop" (finish + transcribe what was said). Works even
  // when JARVIS is in the background. "trigger-listen" is kept as a back-compat
  // single-shot (tap-to-listen) in case an older binary emits it.
  useEffect(() => {
    const unlisteners = [];
    let disposed = false;
    (async () => {
      try {
        const { listen } = await import("@tauri-apps/api/event");
        unlisteners.push(await listen("ptt-start", () => pttStart()));
        unlisteners.push(await listen("ptt-stop", () => finishListen()));
        unlisteners.push(await listen("trigger-listen", () => triggerListen()));
        if (disposed) unlisteners.forEach((u) => u && u());
      } catch { /* browser dev preview — no Tauri runtime */ }
    })();
    return () => {
      disposed = true;
      unlisteners.forEach((u) => u && u());
    };
  }, [pttStart, finishListen, triggerListen]);

  // ── Bring JARVIS to the front when it needs your approval ───────────────────
  // FALLBACK only: the floating overlay pill now shows the Approve/Deny card
  // wherever the user is, so the main window doesn't need to steal focus. Only
  // when the overlay is disabled in Settings do we surface this window instead
  // (otherwise the prompt would sit unseen behind other apps).
  useEffect(() => {
    if (!permissionRequest) return;
    if (overlay?.enabled !== false) return;   // overlay pill is handling it
    (async () => {
      try {
        const { getCurrentWindow } = await import("@tauri-apps/api/window");
        const win = getCurrentWindow();
        await win.show();
        await win.unminimize();
        await win.setFocus();
      } catch { /* browser dev preview — no Tauri runtime */ }
    })();
  }, [permissionRequest, overlay?.enabled]);

  // ── Browser companion panel (right rail beside Playwright Chromium) ─────────
  const browserPanelOpen = !!browserState.open
    || !!browserState.setup
    || (agentTasks || []).some((t) => t.kind === "browser" && t.status === "running");
  useEffect(() => {
    syncBrowserPanel(browserPanelOpen, wsSend);
  }, [browserPanelOpen, wsSend]);

  const voiceOverlayOpen = voiceOverlayVisible(activeApp, overlay, permissionRequest);
  useEffect(() => {
    syncAuxiliaryWindow("overlay", voiceOverlayOpen);
  }, [voiceOverlayOpen]);

  // ── "JARVIS CONTROLLING" overlay (shown during desktop computer control) ────
  // Driven from the main window (a hidden window can't reliably show itself).
  const computerTaskRunning = (agentTasks || []).some((t) => t.kind === "computer" && t.status === "running");
  const controlOverlayActive = !!controlState.armed || computerTaskRunning;
  useEffect(() => {
    syncControlOverlay(controlOverlayActive);
  }, [controlOverlayActive]);

  const controlTintActive = shouldShowControlTint(isConnected, controlState, agentTasks);
  useEffect(() => {
    let disposed = false;
    let stop = () => {};
    (async () => {
      try {
        const { invoke } = await import("@tauri-apps/api/core");
        if (!disposed) stop = startControlTintLease(controlTintActive, invoke);
      } catch { /* browser preview has no native screen overlay */ }
    })();
    return () => { disposed = true; stop(); };
  }, [controlTintActive]);

  // Memory view: pull a fresh snapshot on open, and again after any executed
  // action while it's open (a spoken "remember…"/"forget…" changes what it shows).
  // The palette reads it too, for its "Run routine" entries.
  useEffect(() => {
    if (memoryOpen || paletteOpen || screen?.layout === "simple") listMemory(); // simple home: routines to try
  }, [memoryOpen, paletteOpen, screen?.layout, commands, listMemory]);
  // Artifacts: the list on open; closed by any means (Esc too), nothing is on screen for
  // edit_artifact any more. A chat card's Open shows that one.
  useEffect(() => { artifactCmd(artifactsOpen ? "list" : "close"); }, [artifactsOpen, artifactCmd]);
  const openArtifact = useCallback((id) => {
    setChatOpen(false);
    setArtifactsOpen(true);
    artifactCmd("open", id);
  }, [artifactCmd]);

  // Re-send coords once the socket (re)connects, in case GPS resolved first.
  useEffect(() => {
    if (isConnected && coordsRef.current) {
      sendLocation(coordsRef.current.lat, coordsRef.current.lon);
    }
  }, [isConnected, sendLocation]);

  // ── JARVIS controlling its own interface (ui_action events) ────────────────
  useEffect(() => {
    if (!uiCommand) return;
    const cmd = uiCommand.cmd;
    // Generic expand_/collapse_/toggle_<section>
    const m = /^(expand|collapse|toggle)_(.+)$/.exec(cmd || "");
    if (m) {
      // "minimize/expand ALL the panels" — apply the verb to every panel at once.
      if (m[2] === "all") {
        setPanels((p) => Object.fromEntries(Object.keys(p).map((k) =>
          [k, m[1] === "toggle" ? !p[k] : m[1] === "expand"])));
        return;
      }
      const key = SECTION_KEY[m[2]] || m[2];
      if (m[1] === "expand") togglePanel(key, true);
      else if (m[1] === "collapse") togglePanel(key, false);
      else togglePanel(key);
      // terminal lives in a rail too — toggling its panel is enough
      return;
    }
    switch (cmd) {
      case "open_camera": case "open_ocr": setCameraOpen(true); break;
      case "close_camera": case "close_ocr": setCameraOpen(false); break;
      case "open_chat": case "open_conversation": case "conversation": setChatOpen(true); break;
      case "close_chat": setChatOpen(false); break;
      case "open_settings": case "settings": openSettings(); break;
      case "close_settings": setShowSettings(false); break;
      case "open_skills": case "skills": setSkillsOpen(true); break;
      case "close_skills": setSkillsOpen(false); break;
      case "open_capabilities": case "capabilities": setCapsOpen(true); break;
      case "close_capabilities": setCapsOpen(false); break;
      case "open_power": case "power_menu": setPowerOpen(true); break;
      case "close_power": setPowerOpen(false); break;
      case "open_memory": case "memory": setMemoryOpen(true); break;
      case "close_memory": setMemoryOpen(false); break;
      case "open_terminal": case "terminal": togglePanel("terminal", true); break;
      case "close_terminal": togglePanel("terminal", false); break;
      case "open_activity": case "activity": setActivityOpen(true); break;
      case "close_activity": setActivityOpen(false); break;
      case "listen": case "mic": triggerListen(); break;
      case "stop_speaking": case "stop": stopSpeech(); break;
      case "clear_chat": case "new_conversation": case "reset": resetConversation(); break;
      default: break;
    }
  }, [uiCommand?.nonce]); // eslint-disable-line react-hooks/exhaustive-deps

  // Send a message as if typed in chat, and show the chat so the reply is seen.
  const askInChat = useCallback((text) => {
    sendMessage(text);
    setChatOpen(true);
  }, [sendMessage]);

  const running = agentTasks.some((t) => t.status === "running");

  // Agent mode from the header switch, the agent row or the palette (agents.py).
  const toggleAgentMode = useCallback(() => {
    sendConfig({ agent_mode: !sysInfo.agent_mode });
    notify(sysInfo.agent_mode ? "Simple mode" : "Agent mode: specialists on each request");
  }, [sysInfo.agent_mode, sendConfig, notify]);
  const pickAgent = useCallback((id) => {
    sendConfig({ agent_mode: true, active_agent: id });
    notify(id === "auto" ? "Auto: JARVIS picks the agents" : `${agentPick(id).name} agent: your requests go to it`);
  }, [sendConfig, notify]);

  // ── Command palette entries ────────────────────────────────────────────────
  const paletteCommands = useMemo(() => {
    const cmd = (id, group, label, icon, run, extra = {}) => ({ id, group, label, icon, run, ...extra });
    const rec = (media, label) => cmd(`rec-${media}`, "Tools",
      `${recordings[media] ? "Stop" : "Start"} ${label} recording`, "record",
      () => runAction({ type: "record", media, do: recordings[media] ? "stop" : "start" }),
      { keywords: `record capture ${media}`, state: recordings[media] ? "Recording" : null });
    return [
      cmd("chat", "Panels", "Open conversation", "chat", () => setChatOpen(true), { keywords: "chat talk messages log" }),
      cmd("new-chat", "Panels", "New conversation", "plus", () => { newConversation(); setChatOpen(true); },
        { keywords: "chat reset clear fresh" }),
      cmd("memory", "Panels", "Memory — what JARVIS knows", "memory", () => setMemoryOpen(true),
        { keywords: "facts routines playbooks remember forget saved chats" }),
      cmd("artifacts", "Panels", "Artifacts — pages, documents and code JARVIS made", "note", () => setArtifactsOpen(true),
        { keywords: "artifact page app game document doc report code pdf versions" }),
      cmd("skills", "Panels", "Skills", "skills", () => setSkillsOpen(true), { keywords: "record qr screenshot folders" }),
      cmd("caps", "Panels", "What can JARVIS do?", "caps", () => setCapsOpen(true), { keywords: "capabilities help features" }),
      cmd("activity", "Panels", "Agent activity", "activity", () => setActivityOpen(true),
        { keywords: "autopilot steps screenshots tasks", state: running ? "Running" : null }),
      cmd("power", "Panels", "Power options", "power", () => setPowerOpen(true), { keywords: "shutdown restart sleep lock" }),
      cmd("customize", "Panels", "Customize the home screen", "palette", () => setCustomizeOpen(true),
        { keywords: "theme preset colour color accent font glow corners background picture image layout panels cards drag arrange iron man" }),
      cmd("hands-free", "Panels", "Hands-free activities", "skills", openHandsFree, { keywords: "read reader reading steps recipe instructions music gestures practice" }),
      cmd("settings", "Panels", "Settings", "settings", () => openSettings(), { keys: ["Ctrl", ","] }),
      cmd("agent-mode", "Assistant", sysInfo.agent_mode ? "Switch to simple mode" : "Switch to agent mode", "route",
        toggleAgentMode,
        { keywords: "agents agent mode simple mode coordinator browser desktop specialist plan", state: sysInfo.agent_mode ? "Agents" : null }),
      ...AGENT_PICKS.map((a) => cmd(`agent-${a.id}`, "Assistant",
        a.id === "auto" ? "Agents: let JARVIS pick (Auto)" : `Agents: use the ${a.name} agent`, "route",
        () => pickAgent(a.id),
        { keywords: `agent ${a.name} @${a.handle} ${a.hint}`,
          state: sysInfo.agent_mode && (sysInfo.active_agent || "auto") === a.id ? "On" : null })),
      cmd("connect-gmail", "Connections", "Connect Gmail", "message", () => openSettings("connectors"),
        { keywords: "email mail inbox connector app password" }),
      cmd("connectors", "Connections", "Connect an app (GitHub, Notion, Calendar…)", "plug", () => openSettings("connectors"),
        { keywords: "connectors integrations github notion google calendar todoist home assistant zapier brave folders" }),

      cmd("listen", "Voice", "Start listening", "mic", triggerListen, { keywords: "talk speak microphone", keys: ["Ctrl", "Space"] }),
      cmd("stop", "Voice", "Stop speaking", "stop", stopSpeech, { keywords: "silence quiet interrupt" }),
      cmd("mute", "Voice", muted ? "Unmute JARVIS" : "Mute JARVIS (text only)", muted ? "volume" : "mute",
        () => setMute(!muted), { keywords: "sound silence voice", state: muted ? "Muted" : null }),
      cmd("always-on", "Voice", alwaysOn ? "Turn off always-on listening" : "Turn on always-on listening", "wake",
        () => setAlwaysOnMode(!alwaysOn), { keywords: "wake word continuous hands free", state: alwaysOn ? "On" : null }),
      cmd("conv-mode", "Voice", conversationMode ? "Turn off conversation mode" : "Turn on conversation mode", "talk",
        () => setConversationModeOn(!conversationMode), { keywords: "natural brief chatty", state: conversationMode ? "On" : null }),

      cmd("screenshot", "Tools", "Take a screenshot", "camera", () => runAction({ type: "screenshot" }), { keywords: "capture screen" }),
      cmd("camera", "Tools", "Camera text & translation", "camera", () => setCameraOpen(true),
        { keywords: "camera webcam optic ocr read translate text" }),
      rec("audio", "audio"), rec("video", "webcam"), rec("screen", "screen"),
      ...(browserState.available ? [cmd("browser", "Tools", browserState.open ? "Close JARVIS's browser" : "Open JARVIS's browser",
        "globe", () => setBrowserOpen(!browserState.open), { keywords: "web chromium", state: browserState.open ? "Open" : null })] : []),
      cmd("lock", "Tools", "Lock the screen", "lock", () => runAction({ type: "power", command: "lock" }), { keywords: "power away" }),

      cmd("expand-all", "Home screen", "Expand all panels", "chevDown", () => setAllPanels(true), { keywords: "open show" }),
      cmd("collapse-all", "Home screen", "Collapse all panels", "chevUp", () => setAllPanels(false), { keywords: "minimize hide close" }),
      cmd("terminal", "Home screen", panels.terminal ? "Collapse the terminal log" : "Expand the terminal log", "keyboard",
        () => togglePanel("terminal"), { keywords: "command log" }),

      ...((memory?.routines) || []).map((r) => cmd(`routine-${r.id}`, "Routines", `Run routine: ${r.name}`, "play",
        () => { runRoutine(r.id); notify(`Running “${r.name}”`); }, { keywords: `routine ${r.when || ""}` })),

      ...SETTINGS_PAGES.map(([id, label, icon, words]) => cmd(`settings-${id}`, "Settings", `Settings: ${label}`, icon,
        () => openSettings(id), { keywords: `preferences configure ${words}` })),
    ];
  }, [openHandsFree, recordings, runAction, newConversation, running, openSettings, triggerListen, stopSpeech, muted, setMute,
      alwaysOn, setAlwaysOnMode, conversationMode, setConversationModeOn, browserState.available, browserState.open,
      setBrowserOpen, setAllPanels, panels.terminal, togglePanel, memory?.routines, runRoutine, notify,
      sysInfo.agent_mode, sysInfo.active_agent, toggleAgentMode, pickAgent]);

  // Quick controls, shown in the home screen's header.
  const toolbar = (
    <div className="tb" role="toolbar" aria-label="Quick controls">
      <div className="tb-group" role="group" aria-label="Voice">
        {/* Tap-to-cut: stop whatever JARVIS is saying right now (only while speaking) */}
        {status === "speaking" && (
          <button className="hud-fixed-btn hud-fixed-btn--silence" data-tip="Stop speaking now"
                  aria-label="Stop speaking now" onClick={stopSpeech}>
            <Icon name="stop" size={16} />
          </button>
        )}
        {/* Persistent mute toggle: keeps speech off (text still shows) until untoggled */}
        <button
          className={`hud-fixed-btn ${muted ? "hud-fixed-btn--muted" : ""}`}
          data-tip={muted ? "Muted — replies show as text. Click to unmute" : "Mute JARVIS (text only)"}
          aria-label={muted ? "Unmute JARVIS" : "Mute JARVIS"}
          aria-pressed={muted}
          onClick={() => setMute(!muted)}
        >
          <Icon name={muted ? "mute" : "volume"} />
        </button>
        {/* Always-on continuous voice (no wake word) */}
        <button
          className={`hud-fixed-btn ${alwaysOn ? "hud-fixed-btn--listening" : ""}`}
          data-tip={alwaysOn
            ? "Always listening — click for wake-word mode"
            : "Listen without the wake word"}
          aria-label="Always-on listening"
          aria-pressed={alwaysOn}
          onClick={() => setAlwaysOnMode(!alwaysOn)}
        >
          <Icon name={alwaysOn ? "mic" : "wake"} />
        </button>
        {/* Natural conversation mode (shorter, chattier replies) */}
        <button
          className={`hud-fixed-btn ${conversationMode ? "hud-fixed-btn--listening" : ""}`}
          data-tip={conversationMode ? "Conversation mode is on — click to turn off" : "Conversation mode: short, natural replies"}
          aria-label="Conversation mode"
          aria-pressed={conversationMode}
          onClick={() => setConversationModeOn(!conversationMode)}
        >
          <Icon name="talk" />
        </button>
      </div>
      <div className="tb-group" role="group" aria-label="Agents">
        {/* JARVIS's own web browser: open / close */}
        {browserState.available && (
          <button
            className={`hud-fixed-btn ${browserState.open ? "hud-fixed-btn--armed" : ""}`}
            data-tip={browserState.open ? "JARVIS's browser is open — click to close it" : "Open JARVIS's web browser"}
            aria-label="JARVIS's web browser"
            aria-pressed={browserState.open}
            onClick={() => setBrowserOpen(!browserState.open)}
          >
            <Icon name="globe" />
          </button>
        )}
        {/* Agent Activity — JARVIS's autopilot steps + the screenshots it saw */}
        <button
          className={`hud-fixed-btn ${running ? "hud-fixed-btn--busy" : ""}`}
          data-tip={running ? "A task is running — see its steps" : "Agent activity: steps and screenshots"}
          aria-label="Agent activity"
          aria-pressed={activityOpen}
          onClick={() => setActivityOpen(true)}
        >
          <Icon name="activity" />
        </button>
      </div>
      <div className="tb-group" role="group" aria-label="App">
        <button className="hud-fixed-btn" data-tip="Command palette  (Ctrl+K)" aria-label="Command palette"
                onClick={() => setPaletteOpen(true)}><Icon name="search" /></button>
        <button className="hud-fixed-btn" data-tip="Customize the home screen" aria-label="Customize the home screen"
                onClick={() => setCustomizeOpen(true)}><Icon name="palette" /></button>
        <button className="hud-fixed-btn" data-tip="Settings  (Ctrl+,)" aria-label="Settings"
                onClick={() => openSettings()}><Icon name="settings" /></button>
        <button className="hud-fixed-btn" data-tip="Power: lock, sleep, restart…" aria-label="Power options"
                onClick={() => setPowerOpen(true)}><Icon name="power" /></button>
      </div>
    </div>
  );

  return (
    <>
      <GestureWorkspace controls={gestures} open={handsFreeOpen} onClose={closeHandsFree} onOpen={openHandsFree}
        routines={Array.isArray(memory?.routines) ? memory.routines : []} />
      <div className="app-shell">
        {exploring && (!isConnected || sysInfo.needs_setup) &&
          <LocalFeatures connected={isConnected} onConnect={() => openSettings("keys")} />}
        <JarvisHUD
          config={hudConfig}
          toolbar={toolbar}
          onOpenHandsFree={openHandsFree}
          activeTask={agentTasks.find((t) => t.status === "running")}
          agentMode={!!sysInfo.agent_mode}
          activeAgent={sysInfo.active_agent || "auto"}
          onToggleAgents={toggleAgentMode}
          covered={showSettings || (isConnected && sysInfo.needs_setup && !exploring)}
          onPickAgent={pickAgent}
          screen={screen}
          onArrange={(order) => sendScreen({ order })}
          status={status}
          telemetry={telemetry}
          weather={weather}
          netInfo={netInfo}
          schedule={schedule}
          messages={messages}
          commands={commands}
          recordings={recordings}
          isConnected={isConnected}
          allowedDirs={sysInfo.allowed_dirs || []}
          panels={panels} onTogglePanel={togglePanel}
          chatOpen={chatOpen} setChatOpen={setChatOpen}
          skillsOpen={skillsOpen} setSkillsOpen={setSkillsOpen}
          onOpenCamera={() => { setSkillsOpen(false); setCameraOpen(true); }}
          capsOpen={capsOpen} setCapsOpen={setCapsOpen}
          powerOpen={powerOpen} setPowerOpen={setPowerOpen}
          memoryOpen={memoryOpen} setMemoryOpen={setMemoryOpen}
          artifactsOpen={artifactsOpen} setArtifactsOpen={setArtifactsOpen}
          artifacts={artifacts} artifact={artifact} onArtifactCmd={artifactCmd} onOpenArtifact={openArtifact}
          memory={memory} onRemember={rememberFact} onForget={forgetMemory}
          onSaveRoutine={saveRoutine} onRunRoutine={runRoutine} routineResult={routineResult} teach={teach}
          onSend={sendMessage}
          onAsk={askInChat}
          onStop={stopSpeech}
          onListen={triggerListen}
          onReset={resetConversation}
          onUpload={sendUpload}
          onNotify={notify}
          taskModelTiers={sysInfo.task_model_tiers || []}
          taskTier={sysInfo.task_tier || "auto"}
          onTaskTier={(t) => sendConfig({ task_tier: t === "auto" ? "" : t })}
          runAction={runAction}
          onPreview={previewHtml}
          onSaveDirs={saveDirs}
          conversations={conversations}
          onNewChat={newConversation}
          onOpenConversation={openConversation}
          onDeleteConversation={deleteConversation}
          onRefreshConversations={listConversations}
          onClearConversations={clearConversations}
        />
      </div>

      {/* Top status stack — banners share one column so they never sit on top of each other */}
      {(browserState.open || controlState.armed || (!isConnected && !exploring)) && (
        <div className="hud-top-stack" role="status">
          {controlState.armed && (
            <div className="hud-armed-banner hud-armed-banner--control">
              <span className="hud-armed-dot" />
              <span><Icon name="keyboard" size={15} /> {controlPresentation(controlState.armed, computerTaskRunning, controlState.paused).banner}</span>
              <button className="hud-armed-disarm hud-armed-disarm--stop" onClick={stopControl}>Stop</button>
            </div>
          )}
          {browserState.open && (
            <div className="hud-armed-banner">
              <span className="hud-armed-dot" />
              <span><Icon name="globe" size={15} /> JARVIS&apos;s browser{browserState.title || browserState.url ? `: ${browserState.title || browserState.url}` : " is open"}</span>
              <button className="hud-armed-disarm" onClick={() => setBrowserOpen(false)}>Close</button>
            </div>
          )}
          {!isConnected && !exploring && (
            <div className="hud-offline">
              <Icon name="warning" size={15} /> Can&apos;t reach JARVIS — start <code>python main.py</code> in <code>jarvis-studio-backend/</code>
            </div>
          )}
        </div>
      )}

      {/* Dependency / runtime warnings from the backend */}
      {warnings.length > 0 && (
        <div className="hud-warns" role="status">
          {warnings.map((w) => (
            <div key={w.id} className="hud-warn">
              <Icon name={w.link ? "arrowRight" : "warning"} size={15} />
              <span className="hud-warn-txt">{w.text}</span>
              {w.link && (
                <button className="hud-warn-act" onClick={() => { runAction({ type: "open_url", url: w.link }); dismissWarning(w.id); }}>
                  Get it
                </button>
              )}
              <button aria-label="Dismiss" title="Dismiss" onClick={() => dismissWarning(w.id)}>
                <Icon name="close" size={14} />
              </button>
            </div>
          ))}
        </div>
      )}

      {showSettings && (
        <Settings
          gestureControls={gestures} onOpenHandsFree={openHandsFree} gestureRoutines={Array.isArray(memory?.routines) ? memory.routines : []}
          sysInfo={sysInfo}
          initialSection={settingsPage}
          onClose={() => setShowSettings(false)}
          onSave={(cfg) => sendConfig(cfg)}
          onSaved={notify}
          onSetLocation={sendManualLocation}
          onRefreshModels={refreshModels}
          onRerankModels={rerankModels}
          onRepairSetup={repairSetup}
          onOpenCustomize={() => { setShowSettings(false); setCustomizeOpen(true); }}
          devicePairing={devicePairing}
          devices={devices}
          onCreatePairing={createPairing}
          onListDevices={listDevices}
          onRevokeDevice={revokeDevice}
          taskPasskeyState={taskPasskeyState}
          onLoadTaskPasskey={loadTaskPasskey}
          onSetTaskPasskey={setTaskPasskey}
          tvState={tvState}
          waState={waState}
          mcpState={mcpState}
          connState={connState}
          onTv={(type, data) => wsSend({ type, data })}
        />
      )}

      {paletteOpen && (
        <CommandPalette commands={paletteCommands} onClose={() => setPaletteOpen(false)} onAsk={askInChat} />
      )}

      {toast && <div key={toast.id} className="hud-toast" role="status">{toast.text}</div>}

      {customizeOpen && (
        <Customize
          screen={screen}
          onClose={() => setCustomizeOpen(false)}
          onPatch={(patch) => sendScreen(patch)}
        />
      )}

      {activityOpen && (
        <AgentActivity
          tasks={agentTasks}
          onClose={() => setActivityOpen(false)}
          onClear={clearAgentTasks}
        />
      )}

      {cameraOpen && (
        <CameraOCR onClose={() => setCameraOpen(false)} sendOcr={sendOcr}
                   result={ocrResult} connected={isConnected} onNotify={notify} />
      )}

      {/* Booting: shown until the backend WebSocket connects (frozen backend start
          + first-run download). Client-side only, so it shows even if the backend
          is slow or failed to start. */}
      <BootOverlay connected={(isConnected && typeof sysInfo.needs_setup === "boolean") || exploring} onContinue={exploreLocal} />

      {/* First-run setup: API keys + storage location (blocks until done) */}
      {isConnected && sysInfo.needs_setup && !exploring && (
        <Onboarding onExplore={exploreLocal} sysInfo={sysInfo} onSave={(cfg) => sendConfig(cfg)} />
      )}

      {/* First-run asset download (Chromium / Whisper / Piper). Shown after the
          API-key onboarding so the flow reads keys → setup → ready. */}
      {isConnected && !sysInfo.needs_setup && (
        <SetupProgress progress={setupProgress} onRepair={repairSetup} />
      )}

      {/* ── Approve/Deny gate for dangerous actions ── */}
      {permissionRequest && (
        <div className="perm-overlay">
          <div className="perm-dialog" role="alertdialog" aria-modal="true" aria-label="Permission required">
            <div className="perm-icon"><Icon name="warning" size={34} stroke={1.4} /></div>
            <div className="perm-kicker">Your approval is needed</div>
            <div className="perm-desc">
              JARVIS wants to <strong>{permissionRequest.description}</strong>.
            </div>
            <div className="perm-sub">This action needs your explicit approval.</div>
            <div className="perm-actions">
              <button className="perm-deny" onClick={() => respondPermission(permissionRequest.id, false)}>
                Deny
              </button>
              <button className="perm-approve" onClick={() => respondPermission(permissionRequest.id, true)}>
                Allow
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Mid-task clarify: the autopilot needs one answer to proceed ── */}
      <ClarifyPrompt request={clarifyRequest} onRespond={respondClarify} />
    </>
  );
}
