"""Taught tasks: the user does a task once in a desktop app, JARVIS replays it exactly.

Port of the phone's "teach by showing" (aura-android `memory/demonstration.ts`,
`core/src/memory/demonstration.rs`, `WorkflowCore.kt`), on Windows UI Automation:

    record (actions/teach_uia.Recorder) → compile() → a candidate in the store
    → three verified test runs → verified → the model may run it (`run_taught_task`).

A replay never guesses: every step's control must match exactly one element, and
every postcondition recorded from the next screen must hold, or the run fails and
says why. A changed screen (drift) or a postcondition that never held turns the task
off until it is recorded again. Recording starts only from the HUD's Memory view,
which is local only: `teach.*` is never on the phone's remote allowlist (main.py).

Typed text is never stored: a field the user typed into becomes a parameter, and
password fields are refused. A control is anchored by its AutomationId or, when it
has none (two thirds of controls in Notepad, Explorer and Settings, measured
2026-12-09), by its Name and control type; a name with digits in it is refused, since
counts and times change between runs.
"""

from __future__ import annotations

import hashlib
import re
import time
import uuid

import memory_store

_FILE = "taught_tasks.json"
REQUIRED_RUNS = 3
MAX_STEPS = 24

# Mirrors the phone core's CONSEQUENCE (demonstration.rs): steps that send, delete,
# pay, install or sign in are never learned.
_CONSEQUENCE = re.compile(
    r"\b(send|submit|publish|post|share|upload|delete|trash|erase|remove|purchase|pay|"
    r"buy|checkout|transfer|install|uninstall|password|passcode|otp|one time|"
    r"verification code|credential|log in|login|sign in|security|administrator|root|"
    r"permission)\b", re.I)
_SENSITIVE_PARAM = re.compile(r"pass|pin|otp|code|card|secret|token|key", re.I)

_stop_check = lambda: False  # noqa: E731 — main.py wires STOP in (set_stop_check)


def set_stop_check(fn) -> None:
    global _stop_check
    _stop_check = fn


# ── Anchors ───────────────────────────────────────────────────────────────────
# {"automation_id", "name", "control_type"}; plus "count" (how many controls on that
# screen matched) and "password" on a recorded target.

def key(a: dict) -> tuple:
    """What a replay matches on: the id when there is one, else name + type."""
    if a.get("automation_id"):
        return ("id", a["automation_id"], a.get("control_type") or "")
    return ("name", a.get("name") or "", a.get("control_type") or "")


def usable(a: "dict | None") -> bool:
    if not a or not a.get("control_type"):
        return False
    aid, name = a.get("automation_id") or "", a.get("name") or ""
    if aid:
        return len(aid) <= 128 and aid.isprintable()
    return bool(name) and len(name) <= 128 and name.isprintable() \
        and not re.search(r"\d", name)


def _consequential(a: dict) -> bool:
    text = re.sub(r"[_./:\-]+", " ", f"{a.get('automation_id') or ''} {a.get('name') or ''}")
    return bool(_CONSEQUENCE.search(text))


def _shown(a: "dict | None") -> str:
    if not a:
        return "a control"
    return a.get("name") or a.get("automation_id") or a.get("control_type") or "a control"


def _new_anchors(after: "list | None", before: "list | None") -> list:
    """Usable anchors unique on `after` that weren't on `before`, ids first."""
    if after is None or before is None:
        return []
    seen = {key(a) for a in before}
    counts: dict = {}
    for a in after:
        counts[key(a)] = counts.get(key(a), 0) + 1
    fresh = [a for a in after if key(a) not in seen and counts[key(a)] == 1
             and usable(a) and not _consequential(a)]
    fresh.sort(key=lambda a: not a.get("automation_id"))
    return fresh


def digest(anchors: list) -> str:
    """The screen's structure, without values: did a step change anything?"""
    # Usable anchors only: a ticking clock or a counter would always look "changed".
    return hashlib.sha256("\n".join(sorted("|".join(key(a)) for a in anchors if usable(a)))
                          .encode()).hexdigest()[:16]


def _param_name(a: dict, taken: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", (a.get("name") or a.get("automation_id") or "")
                  .lower()).strip("_")[:32]
    if not base or _SENSITIVE_PARAM.search(base):
        base = f"text_{len(taken) + 1}"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


# ── Compile ───────────────────────────────────────────────────────────────────

def compile_recording(rec: dict, name: str, triggers: "list | None" = None) -> dict:
    """A recording → {ok, problems, steps (plain lines for the review), task}.

    rec: {exe, exe_path, app_label, start: [anchors], truncated, events: [{kind:
    "click"|"set_text", target, after: [anchors] | None}]}. `after` is the screen once
    that step settled (None when the next click came first); the last one is taken
    at Finish.
    """
    problems: list = []
    events = rec.get("events") or []
    label = rec.get("app_label") or rec.get("exe") or "the app"
    lines = [f"Open {label}"]
    if not events:
        problems.append("Nothing was recorded: click through the task in the app, then Finish.")
    if rec.get("truncated") or len(events) > MAX_STEPS:
        problems.append(f"That's more than {MAX_STEPS} steps; record a shorter task.")
    if not (name or "").strip():
        problems.append("Give it a name.")
    elif _CONSEQUENCE.search(name):
        problems.append("The name sounds like sending, deleting, paying or signing in.")

    taken: set = set()
    params, steps = [], []
    for i, ev in enumerate(events):
        n, t = i + 1, ev.get("target")
        kind = ev.get("kind")
        lines.append(f"Type into “{_shown(t)}”" if kind == "set_text" else f"Click “{_shown(t)}”")
        if not t or not (t.get("automation_id") or t.get("name")):
            problems.append(f"Step {n}: that control has no name or id JARVIS can find again.")
            continue
        if t.get("password"):
            problems.append(f"Step {n}: that's a password field. Those are never recorded.")
            continue
        if _consequential(t):
            problems.append(f"Step {n} (“{_shown(t)}”) sends, deletes, pays, installs or "
                            "signs in. Those steps can't be learned.")
            continue
        if not usable(t):
            problems.append(f"Step {n}: “{_shown(t)}” changes (it has numbers in it), so "
                            "JARVIS couldn't find it again.")
            continue
        if (t.get("count") or 1) > 1:
            problems.append(f"Step {n}: {t['count']} controls in that window look like "
                            f"“{_shown(t)}”, so JARVIS couldn't tell which one you meant.")
            continue

        before = rec.get("start") if i == 0 else events[i - 1].get("after")
        nxt = events[i + 1].get("target") if i + 1 < len(events) else None
        # The next control being there is the best check (a click into a field
        # changes nothing else); then what newly appeared; else "something changed".
        post = []
        if nxt and usable(nxt):
            post.append(_anchor(nxt))
        post += [_anchor(a) for a in _new_anchors(ev.get("after"), before)
                 if not post or key(a) != key(post[0])][:2]
        step = {"kind": kind, "target": _anchor(t), "post": post,
                "changed": not post and kind == "click"}
        if kind == "set_text":
            step["param"] = _param_name(t, taken)
            params.append(step["param"])
        steps.append(step)

    task = None
    if not problems:
        task = {
            "name": name.strip(), "triggers": [x for x in (triggers or []) if x.strip()],
            "app": {"exe": rec.get("exe") or "", "exe_path": rec.get("exe_path") or "",
                    "label": label},
            "params": params, "steps": steps,
        }
    return {"ok": not problems, "problems": problems, "steps": lines, "task": task}


def _anchor(a: dict) -> dict:
    return {k: a.get(k) or "" for k in ("automation_id", "name", "control_type")}


# ── Store ─────────────────────────────────────────────────────────────────────

def all_tasks() -> list:
    data = memory_store.read_json(_FILE, [])
    return data if isinstance(data, list) else []


def _save(items: list) -> None:
    memory_store.write_json(_FILE, items)


def get(tid: str) -> "dict | None":
    return next((t for t in all_tasks() if t.get("id") == tid), None)


def verified() -> list:
    return [t for t in all_tasks() if t.get("status") == "verified"]


def save_task(task: dict) -> dict:
    """Store a compiled task as a candidate. Recording one with the same name again
    replaces it: a new revision with no runs counted yet."""
    items = all_tasks()
    old = next((t for t in items if t["name"].lower() == task["name"].lower()), None)
    saved = {**task, "id": old["id"] if old else "tt" + uuid.uuid4().hex[:12],
             "revision": (old or {}).get("revision", 0) + 1, "status": "candidate",
             "runs": [], "created": (old or {}).get("created") or time.time(),
             "disabled_reason": ""}
    _save([t for t in items if t is not old] + [saved])
    return saved


def remove(tid: str) -> bool:
    items = all_tasks()
    kept = [t for t in items if t.get("id") != tid]
    _save(kept)
    return len(kept) != len(items)


def record_outcome(tid: str, revision: int, out: dict) -> str:
    """Count a run. Returns a sentence about what changed ("" when nothing did)."""
    items = all_tasks()
    task = next((t for t in items if t.get("id") == tid), None)
    if not task or task.get("revision") != revision:
        return ""        # recorded again while it ran: this run was of the old one
    note = ""
    if out.get("ok") and out.get("checked", 0) >= out.get("expected", 1) > 0:
        task["runs"].append({"at": time.time(), "checked": out["checked"]})
        if task["status"] == "candidate" and len(task["runs"]) >= REQUIRED_RUNS:
            task["status"] = "verified"
            note = f"“{task['name']}” is now verified and can run on its own."
        elif task["status"] == "candidate":
            note = f"{len(task['runs'])} of {REQUIRED_RUNS} verified runs."
    elif out.get("kind") in ("drift", "postcondition_failed"):
        task["status"] = "disabled"
        task["disabled_reason"] = out.get("summary") or out["kind"]
        note = f"“{task['name']}” is off until you record it again."
    _save(items)
    return note


# ── Replay ────────────────────────────────────────────────────────────────────

def replay(task: dict, params: dict, ui, *, resolve_s: float = 3.0, post_s: float = 8.0,
           poll_s: float = 0.25, on_step=None, should_stop=None) -> dict:
    """Run a task through `ui` (actions/teach_uia.UiaScreen, or a fake in tests):
    open_app(app) -> bool, find(anchor) -> [element], click(el), set_value(el, text),
    value(el) -> str | None, anchors() -> [anchor].

    Returns {ok, kind: succeeded|cancelled|execution_failed|postcondition_failed|drift,
    summary, checked, expected}. ok only when every postcondition was seen to hold.
    """
    stop = should_stop or _stop_check
    steps = task.get("steps") or []
    expected = sum(len(s["post"]) + (1 if s.get("changed") else 0)
                   + (1 if s.get("param") else 0) for s in steps) + 1
    checked = 0

    def done(kind: str, summary: str) -> dict:
        return {"ok": kind == "succeeded", "kind": kind, "summary": summary,
                "checked": checked, "expected": expected}

    def report(line: str, ok: bool = True) -> None:
        if on_step:
            on_step(line, ok)

    missing = [p for p in task.get("params") or [] if not str(params.get(p) or "").strip()]
    if missing:
        return done("execution_failed", "It needs a value for " + ", ".join(missing) + ".")
    label = task["app"].get("label") or task["app"].get("exe")
    if not ui.open_app(task["app"]):
        return done("execution_failed", f"I couldn't open {label}.")
    first = steps[0]["target"] if steps else None
    if first and not _wait(lambda: len(ui.find(first)) == 1, resolve_s, poll_s, stop):
        return done("drift", f"{label} didn't show “{_shown(first)}” where the task starts")
    checked += 1
    report(f"Open {label}")

    for n, s in enumerate(steps, 1):
        if stop():
            return done("cancelled", "Stopped.")
        t = s["target"]
        found: list = []

        def one() -> bool:
            found[:] = ui.find(t)
            return len(found) == 1
        if not _wait(one, resolve_s, poll_s, stop):
            if stop():
                return done("cancelled", "Stopped.")
            why = "it isn't there any more" if not found else f"{len(found)} controls match it"
            return done("drift", f"Step {n} (“{_shown(t)}”): {why}")
        before = digest(ui.anchors()) if s.get("changed") else ""
        try:
            if s["kind"] == "set_text":
                ui.set_value(found[0], str(params[s["param"]]))
            else:
                ui.click(found[0])
        except Exception as e:  # noqa: BLE001 — the app refused the action
            return done("execution_failed", f"Step {n} (“{_shown(t)}”) failed: {e}")

        conds = [lambda a=a: len(ui.find(a)) >= 1 for a in s["post"]]
        if s.get("param"):
            want = str(params[s["param"]])
            conds.append(lambda: ui.value(found[0]) == want)
        if s.get("changed"):
            conds.append(lambda: digest(ui.anchors()) != before)
        if not _wait(lambda: all(c() for c in conds), post_s, poll_s, stop):
            if stop():
                return done("cancelled", "Stopped.")
            report(f"Step {n}: “{_shown(t)}”", False)
            return done("postcondition_failed",
                        f"Step {n} (“{_shown(t)}”) ran, but the screen after it wasn't "
                        "the one you recorded")
        checked += len(conds)
        report(("Type into" if s["kind"] == "set_text" else "Click") + f" “{_shown(t)}”")
    return done("succeeded", "Every step checked.")


def _wait(cond, timeout: float, poll: float, stop) -> bool:
    end = time.monotonic() + timeout
    while True:
        try:
            if cond():
                return True
        except Exception:  # noqa: BLE001 — an element that vanished mid-read
            pass
        if stop() or time.monotonic() >= end:
            return False
        time.sleep(poll)


# ── The model's tool ──────────────────────────────────────────────────────────

def tool_description() -> str:
    """`run_taught_task`'s description: the verified tasks, metadata only."""
    rows = [f"- task_id={t['id']}; name={t['name']!r}; triggers={t.get('triggers') or []}; "
            f"app={t['app'].get('label')}; parameters={t.get('params') or 'none'}"
            for t in verified()]
    return ("Run a desktop task the user taught JARVIS by doing it once. It replays the "
            "recorded clicks with no guessing and checks each step, so prefer it to "
            "computer_task for that exact task. Only these:\n" + "\n".join(rows))


def run(spec: dict, ui=None) -> dict:
    """The `taught_task` action (actions.run_specs). Only a verified task runs here."""
    task = get(str(spec.get("task_id") or ""))
    if not task or task.get("status") != "verified":
        return {"ok": False, "message": "I don't have that as a verified taught task."}
    params = spec.get("parameters") or {}
    if isinstance(params, str):
        import json
        try:
            params = json.loads(params or "{}")
        except ValueError:
            params = None
    if not isinstance(params, dict):
        return {"ok": False, "message": "The parameters must be a JSON object."}
    values = {k: str(v) for k, v in params.items()}
    if ui is None:
        from actions.teach_uia import UiaScreen
        with UiaScreen() as screen:
            out = replay(task, values, screen)
    else:
        out = replay(task, values, ui)
    note = record_outcome(task["id"], task["revision"], out)
    msg = (f"Done — every step of “{task['name']}” checked." if out["ok"]
           else f"{out['summary']}.")
    return {"ok": out["ok"], "message": " ".join(x for x in (msg, note) if x)}
