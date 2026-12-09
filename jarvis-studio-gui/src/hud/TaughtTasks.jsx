/* TaughtTasks.jsx — Memory ▸ Taught tasks: record a task by doing it once in a
   desktop app, review and save it, then test-run it until three verified runs let
   JARVIS run it on its own (backend taught_tasks.py, actions/teach_uia.py). Recording
   starts only here: the backend's teach.* handlers are local-HUD only. */

import { useState } from "react";

const STATUS = { candidate: "Learning", verified: "Verified", disabled: "Off" };

function Recorder({ teach }) {
  const { state = {}, windows, send } = teach;
  const [picking, setPicking] = useState(false);
  const [hwnd, setHwnd] = useState("");
  const [name, setName] = useState("");
  const [triggers, setTriggers] = useState("");
  const review = state.review;

  if (state.recording) {
    return (
      <div className="memx-row">
        <span className="memx-text">
          Recording in {state.recording}. Do the task with the mouse, then come back and press
          Finish. Typed text and password fields are never kept.
        </span>
        <button type="button" className="memx-open" onClick={() => send("cancel")}>Discard</button>
        <button type="button" className="memx-open memx-open--run" onClick={() => send("finish")}>Finish</button>
      </div>
    );
  }
  if (review) {
    return (
      <div className="memx-card">
        <ol className="memx-ol">{review.steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
        {review.problems.length > 0 && (
          <ul className="memx-ol memx-problems">{review.problems.map((p) => <li key={p}>{p}</li>)}</ul>
        )}
        <div className="memx-add">
          <input value={name} onChange={(e) => setName(e.target.value)} aria-label="Name"
                 placeholder={`Name, e.g. ${review.app} zoom in`} maxLength={80} />
          <input value={triggers} onChange={(e) => setTriggers(e.target.value)} aria-label="Trigger phrases"
                 placeholder="When you say… (comma-separated, optional)" maxLength={200} />
          <button type="button" disabled={!name.trim()}
                  onClick={() => { send("save", { name, triggers }); setName(""); setTriggers(""); }}>
            Save
          </button>
          <button type="button" className="memx-open" onClick={() => send("cancel")}>Discard</button>
        </div>
      </div>
    );
  }
  if (picking) {
    const list = windows || [];
    return (
      <div className="memx-add">
        <select value={hwnd} onChange={(e) => setHwnd(e.target.value)} aria-label="Window to record">
          <option value="">{windows ? "Pick a window…" : "Looking…"}</option>
          {list.map((w) => <option key={w.hwnd} value={w.hwnd}>{w.title} — {w.exe}</option>)}
        </select>
        <button type="button" disabled={!hwnd}
                onClick={() => { send("start", { hwnd: Number(hwnd) }); setPicking(false); setHwnd(""); }}>
          Start
        </button>
        <button type="button" className="memx-open" onClick={() => setPicking(false)}>Cancel</button>
      </div>
    );
  }
  return (
    <button type="button" className="memx-open" disabled={state.running}
            onClick={() => { setPicking(true); send("windows"); }}>
      Record a task
    </button>
  );
}

function TestRun({ task, teach }) {
  const [open, setOpen] = useState(false);
  const [values, setValues] = useState({});
  const running = teach.state?.running;
  const ready = task.params.every((p) => (values[p] || "").trim());
  if (!open) {
    return (
      <button type="button" className="memx-open memx-open--run" disabled={running} onClick={() => setOpen(true)}>
        {task.status === "verified" ? "Run" : `Test run (${task.runs}/3)`}
      </button>
    );
  }
  return (
    <div className="memx-add">
      {task.params.map((p) => (
        <input key={p} value={values[p] || ""} aria-label={p} placeholder={p.replace(/_/g, " ")} maxLength={200}
               onChange={(e) => setValues((v) => ({ ...v, [p]: e.target.value }))} />
      ))}
      <button type="button" disabled={running || !ready}
              onClick={() => { teach.send("run", { id: task.id, params: values }); setOpen(false); }}>
        {running ? "Running…" : "Run"}
      </button>
      <button type="button" className="memx-open" onClick={() => setOpen(false)}>Close</button>
    </div>
  );
}

export function TaughtTasksTab({ tasks, teach, forgetBtn, row, memDate }) {
  const st = teach.state || {};
  return (
    <>
      <div className="memx-teach"><Recorder teach={teach} /></div>
      {(st.lines?.length > 0 || st.note) && (
        <div className="memx-card">
          {st.lines?.length > 0 && <ol className="memx-ol">{st.lines.map((l, i) => <li key={i}>{l}</li>)}</ol>}
          {st.note && <p className="memx-steps">{st.note}</p>}
        </div>
      )}
      <ul className="memx-list">
        {tasks.map((t) => (
          <li key={t.id} {...row(t.id)}>
            <div className="memx-card">
              <div className="memx-row">
                <span className="memx-name">{t.name}</span>
                <span className="memx-badge">{STATUS[t.status] || t.status}</span>
                <span className="memx-meta">{t.steps} steps in {t.app} · {memDate(t.ts)}</span>
                {forgetBtn("taught", t.id, "Remove")}
                {t.status !== "disabled" && <TestRun task={t} teach={teach} />}
              </div>
              {t.triggers.length > 0 && (
                <div className="memx-trig"><span>When you say</span>{t.triggers.map((x) => <em key={x}>{x}</em>)}</div>
              )}
              {t.why && <p className="memx-steps">Off: {t.why}. Record it again to turn it back on.</p>}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
