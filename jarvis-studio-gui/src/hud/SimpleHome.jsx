/* SimpleHome.jsx — the phone's home (PhoneHome.jsx, 3.1) as a layout for the PC: Customize ▸
   Layout ▸ Simple. JARVIS speaks in sentences (a greeting and the weather) instead of the
   HUD's cards, offers a few things to try, and answers what you just asked right here, in
   large type. One bar at the bottom to type or talk; the orb is the talk button. The
   phone's + menu (photo, web search for the next request) isn't here: attach files in the
   chat window; routines are among the things to try. */
import { useEffect, useRef, useState } from "react";
import { Icon } from "./icons";
import ResponseRenderer from "../components/ResponseRenderer";
import { plainPreview as plain } from "../utils/markdown";
import { greeting, weatherLine } from "./homeData";
import "./phone-home.css";

// Ones that run at once with no model (direct_commands.py), so a first click works.
const STARTERS = [
  { text: "What time is it?", icon: "clock" },
  { text: "Set a timer for 5 minutes", icon: "hourglass" },
  { text: "Open Notepad", icon: "note" },
];

const BUSY_LINE = {
  listening: "Listening…",
  thinking: "Thinking…",
  working: "Working on it…",
  speaking: "Speaking…",
};

/** What was asked here since this screen opened (or since Clear), each request with its
 *  answer once there is one. A chat restored at launch, a new chat or a reset replaces the
 *  whole list (its first message changes); a request only appends to it. So home opens on
 *  the greeting, not on yesterday's answer. */
function useThread(messages) {
  const [seen, setSeen] = useState({ first: messages[0], since: messages.length });
  let { since } = seen;
  if (messages[0] !== seen.first) {
    const appended = seen.first === undefined && messages.length <= 2 && !messages[0]?.finalized;
    since = appended ? 0 : messages.length;
    setSeen({ first: messages[0], since });
  }
  const clear = () => setSeen({ first: messages[0], since: messages.length });
  const thread = [];
  for (const m of messages.slice(since)) {
    if (m.role === "user") thread.push({ q: m, a: null });
    else if (m.role === "jarvis" && thread.length) thread[thread.length - 1].a = m;
  }
  return { thread, clear };
}

export default function SimpleHome({
  status, messages = [], weather, schedule, routines = [], onSend, onRunRoutine,
  runAction, onPreview, onOpenArtifact, onOpenChat, agentRow, activeGoal,
}) {
  const { thread, clear } = useThread(messages);
  const end = useRef(null);
  const latest = thread[thread.length - 1];
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end", behavior: "smooth" });
  }, [thread.length, latest?.a]);
  const reply = (a) => (
    <ResponseRenderer text={a.text} actions={a.actions} runAction={runAction} onPreview={onPreview}
                      onOpenArtifact={onOpenArtifact} />
  );

  if (latest) {
    const answer = latest.a;
    const said = answer ? plain(answer.text) : "";
    const size = said.length <= 80 ? "short" : said.length <= 220 ? "medium" : "long";
    return (
      <section className="ph ph--answer" aria-label="JARVIS">
        {thread.slice(0, -1).map(({ q, a }, i) => (
          <div key={q.id ?? i} className="ph-earlier">
            <p className="ph-q">{plain(q.text)}</p>
            {a && <div className="ph-a ph-a--earlier">{reply(a)}</div>}
          </div>
        ))}
        <p className="ph-q">{plain(latest.q.text)}</p>
        {answer && (said || answer.actions?.length) ? (
          <div className={`ph-a ph-a--${size}`} aria-live="polite">{reply(answer)}</div>
        ) : (
          <p className="ph-wait" role="status">
            {(status === "working" && activeGoal) || BUSY_LINE[status] || "Thinking…"}
          </p>
        )}
        {answer && status === "idle" && (
          <div className="ph-after">
            <button type="button" onClick={onOpenChat}>Open chat</button>
            <button type="button" onClick={clear}>Clear</button>
          </div>
        )}
        <span ref={end} aria-hidden="true" />
      </section>
    );
  }

  const next = (schedule || []).find((it) => it.now) || (schedule || []).find((it) => !it.done);
  const tries = [
    ...routines.slice(0, 2).map((r) => ({
      text: r.name.charAt(0).toUpperCase() + r.name.slice(1), icon: "play", run: () => onRunRoutine(r.id, r.name),
    })),
    ...STARTERS.map((s) => ({ ...s, run: () => onSend(s.text) })),
  ].slice(0, 3);

  return (
    <section className={`ph${status === "listening" ? " ph--hushed" : ""}`} aria-label="JARVIS">
      <h1 className="ph-hello">
        {greeting(new Date().getHours())}.
        <span className="ph-brief">{weatherLine(weather) || "What can I do for you?"}</span>
      </h1>
      {next && (
        <div className="ph-notes">
          <p className="ph-note">
            <Icon name="calendar" size={16} />
            <span className="ph-note-text">{next.task}{next.time ? `, ${next.time}` : ""}</span>
          </p>
        </div>
      )}
      {agentRow}
      <ul className="ph-try" aria-label="Things to try">
        {tries.map((t) => (
          <li key={t.text}>
            <button type="button" onClick={t.run}><Icon name={t.icon} size={18} />{t.text}</button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/* The one bar to type or talk. The orb is the talk button; it becomes Send once something
   is typed, and Stop while JARVIS is busy. */
export function Composer({ inputRef, Core, rgb, paused, active, status, busy, onSend, onListen, onStop }) {
  const [text, setText] = useState("");
  const typed = Boolean(text.trim());
  const submit = (e) => {
    e.preventDefault();
    if (!typed) return;
    onSend(text.trim());
    setText("");
  };
  const hint = status === "listening" ? BUSY_LINE.listening
    : busy && status === "idle" ? BUSY_LINE.working
    : "Ask JARVIS";
  return (
    <div className={`ph-bar ph-bar--${busy && status === "idle" ? "working" : status}`}>
      <span className="ph-glow" aria-hidden="true" />
      <form className="ph-field" onSubmit={submit}>
        <input ref={inputRef} value={text} onChange={(e) => setText(e.target.value)} placeholder={hint}
               aria-label="Ask JARVIS" enterKeyHint="send" />
        {typed ? (
          <button type="submit" className="ph-go ph-go--send" aria-label="Send">
            <Icon name="arrowUp" size={22} stroke={2} />
          </button>
        ) : busy ? (
          <button type="button" className="ph-go ph-go--stop" onClick={onStop} aria-label="Stop">
            <Icon name="stop" size={18} stroke={2} />
          </button>
        ) : (
          <span className="ph-go ph-go--orb">
            <Core status={status} rgb={rgb} paused={paused} active={active} onClick={onListen}
                  label={status === "listening" ? "Send now" : "Talk"} />
          </span>
        )}
      </form>
    </div>
  );
}
