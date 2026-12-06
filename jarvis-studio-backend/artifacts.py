"""Artifacts: web pages, documents and code JARVIS makes for the user to open, keep and
print (the make_artifact tool), and the editor that changes one in place (edit_artifact).
Ported from the phone (brain/artifacts.ts + core/src/content/artifacts.rs, 3.1).

The chat model writes only a brief; a second model call writes the content. So a page's
code never rides in a tool call's JSON or in the history resent every turn: the tool
result is a receipt (id, title, kind), never the content. A page runs only in the
default browser (main.handle_preview_html), never in the HUD's WebView.

One JSON file per artifact under <storage root>/artifacts, with its last 20 versions.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import random
import re
import string
import time
from pathlib import Path

import storage

KINDS = ("page", "doc", "code")
NOUN = {"page": "web page", "doc": "document", "code": "code"}
MAX_CONTENT = 400_000          # far more than one reply holds; stops a runaway filling the disk
MAX_VERSIONS = 20              # ponytail: older versions drop off; keep more if anyone misses one
READ_CAP = 12_000              # what one edit_artifact read hands the model (~3k tokens)
_WRITE_TIMEOUT = 180.0         # a whole page from a slow model

_ASK = {
    "page": ("Write ONE complete, self-contained HTML file: inline <style> and <script>, "
             "libraries only from https CDNs (cdnjs.cloudflare.com, cdn.jsdelivr.net, "
             "unpkg.com). It opens in the user's web browser on a Windows PC: make it fit a "
             "desktop window and still work narrow, and make it look polished. It can't reach "
             "JARVIS or any files: keep its data in the page or in localStorage. Reply with "
             "only the file, from <!DOCTYPE html> to </html>."),
    "doc": ("Write the document in Markdown, using only # headings, paragraphs, - or 1. lists, "
            "**bold**, > quotes, ``` code blocks and | tables: no other Markdown and no HTML. "
            "Reply with only the document."),
    "code": ("Write the code. Reply with only the code (comments are fine): no Markdown fences "
             "and nothing before or after it."),
}

# The writer runs on the backend's event loop; actions run on a worker thread.
_loop: "asyncio.AbstractEventLoop | None" = None
_stop: "asyncio.Event | None" = None
# The artifact open in the HUD's viewer: edit_artifact's default when no id is given.
on_screen = ""


def attach(loop: "asyncio.AbstractEventLoop", stop: "asyncio.Event | None") -> None:
    """main.py, at startup: the loop the writer runs on and STOP's event."""
    global _loop, _stop
    _loop, _stop = loop, stop


# ── The pure parts (core/src/content/artifacts.rs) ────────────────────────────

def _what(kind: str, language: str) -> str:
    return f"{language or 'source'} code" if kind == "code" else f"a {NOUN[kind]}"


def writer_messages(kind: str, title: str, request: str, language: str = "",
                    current: str = "") -> "tuple[str, str]":
    """(system, user) for the model call that writes, or rewrites, an artifact."""
    what = _what(kind, language)
    system = f"You write {what} for JARVIS's user. {_ASK[kind]}"
    if current:
        system += (" You are changing an existing version: reply with the WHOLE new version "
                   "with the change made, never a diff or only the part that changed.")
    user = f'Build {what}: "{title}".\n\n{request}'
    if current:
        user += f"\n\nTHE CURRENT VERSION:\n<<<CURRENT\n{current}\nCURRENT>>>"
    return system, user


def clean_output(kind: str, text: str) -> str:
    """The content out of a model's reply: without a Markdown fence around it or chatter."""
    t = (text or "").strip()
    if kind == "doc":           # a document may hold code blocks: only a whole-fence goes
        return re.sub(r"^```(?:markdown|md)?[ \t]*\n([\s\S]*?)\n?```$", r"\1", t,
                      flags=re.I).strip()
    fenced = re.search(r"```[^\n]*\n([\s\S]*?)\n?```", t)
    body = (fenced.group(1) if fenced else t).strip()
    if kind != "page":
        return body
    start = re.search(r"<!doctype html|<html", body, re.I)
    return body[start.start():] if start and start.start() > 0 else body


def receipt(a: dict, changed: bool) -> str:
    """The id sits in a fixed place: the model passes it back as edit_id / id."""
    what = f"{a.get('language') or ''} code".strip() if a["kind"] == "code" else NOUN[a["kind"]]
    return (f'{"Updated" if changed else "Made"} the {what} "{a["title"]}" (artifact {a["id"]}). '
            "It's in the chat as a card: click it to open it.")


def apply_edit(content: str, find: str, text: str) -> "tuple[str | None, str]":
    """One change: ``find`` becomes ``text``. ``find`` must occur exactly once, so a change
    never lands in the wrong place or in several; empty ``find`` adds ``text`` at the end.
    (new content, "") or (None, why not)."""
    if not find:
        if not text.strip():
            return None, "Say what to change: the exact text to replace, and what replaces it."
        kept = content.rstrip()
        return (f"{kept}\n\n{text}" if kept else text), ""
    n = content.count(find)
    if n == 0:
        return None, ("That text isn't in it, word for word: read it again and copy the "
                      "exact words.")
    if n > 1:
        return None, (f"That text is in it {n} times: include more of the words around it "
                      "so it matches once.")
    return content.replace(find, text, 1), ""


# ── Storage ───────────────────────────────────────────────────────────────────

def _dir() -> Path:
    d = storage.get_root() / "artifacts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(aid: str) -> "Path | None":
    return _dir() / f"{aid}.json" if re.fullmatch(r"[a-z0-9]{4,24}", aid or "") else None


def get(aid: str) -> "dict | None":
    p = _path(str(aid or "").strip().removeprefix("artifact ").strip())
    if not p or not p.exists():
        return None
    try:
        a = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return a if isinstance(a, dict) and a.get("kind") in KINDS else None


def _save(a: dict) -> None:
    p = _path(a["id"])
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(a, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def listing() -> list:
    """Every artifact, newest first, without its content (Artifacts list)."""
    out = []
    for p in _dir().glob("*.json"):
        a = get(p.stem)
        if a:
            out.append({k: a.get(k) for k in ("id", "title", "kind", "language", "created",
                                               "updated")})
    return sorted(out, key=lambda a: a.get("updated") or 0, reverse=True)


def delete(aid: str) -> None:
    p = _path(aid)
    if p and p.exists():
        p.unlink()


def _with_past(a: dict) -> list:
    now = {k: a.get(k) for k in ("title", "kind", "language", "content", "updated")}
    return [*(a.get("versions") or []), now][-MAX_VERSIONS:]


def _new_id(now: float) -> str:
    base = ""
    n = int(now * 1000)
    while n:
        n, r = divmod(n, 36)
        base = (string.digits + string.ascii_lowercase)[r] + base
    return base + "".join(random.choices(string.ascii_lowercase + string.digits, k=4))


def _card(a: dict) -> dict:
    return {"id": a["id"], "title": a["title"], "kind": a["kind"]}


# ── make_artifact ─────────────────────────────────────────────────────────────

class _Stopped(Exception):
    pass


def _write(system: str, user: str) -> str:
    """The writer call, from the action's worker thread on the backend's loop. STOP
    cancels it (the phone's per-turn abort covers the writer too)."""
    if _loop is None or not _loop.is_running():
        raise RuntimeError("the model isn't reachable from here")
    try:
        on_loop = asyncio.get_running_loop() is _loop
    except RuntimeError:
        on_loop = False
    if on_loop:   # waiting here would block the very loop the writer needs
        raise RuntimeError("it was asked from the backend's own thread")
    from llm import groq_bridge
    fut = asyncio.run_coroutine_threadsafe(groq_bridge.quick_completion(
        system, user, max_tokens=8192, temperature=0.4, task_tier="moderate",
        timeout=_WRITE_TIMEOUT), _loop)
    deadline = time.monotonic() + _WRITE_TIMEOUT * 2
    while True:
        try:
            return fut.result(timeout=0.25)
        except concurrent.futures.TimeoutError:
            if _stop is not None and _stop.is_set():
                fut.cancel()
                raise _Stopped from None
            if time.monotonic() > deadline:
                fut.cancel()
                raise TimeoutError("it took too long") from None


def make(spec: dict, write=None, now: "float | None" = None) -> dict:
    """The make_artifact action: write a new artifact, or rewrite one (edit_id)."""
    now = now or time.time()
    out = {"type": "artifact"}
    edit_id = str(spec.get("edit_id") or "").strip().removeprefix("artifact ").strip()
    old = get(edit_id) if edit_id else None
    if edit_id and not old:
        return {**out, "ok": False,
                "message": f"There's no artifact {edit_id} on this PC any more: it may have "
                           "been deleted."}
    kind = spec.get("kind") if spec.get("kind") in KINDS else (old or {}).get("kind")
    if not kind:
        return {**out, "ok": False, "message": "Say whether to make a web page, a document or code."}
    request = str(spec.get("request") or "").strip()
    if not request:
        return {**out, "ok": False, "message": "What should it be?"}
    title = str(spec.get("title") or "").strip() or (old or {}).get("title") or "Untitled"
    language = (str(spec.get("language") or "").strip() or (old or {}).get("language") or "") \
        if kind == "code" else ""
    try:
        content = clean_output(kind, (write or _write)(*writer_messages(
            kind, title, request, language, (old or {}).get("content", ""))))
    except _Stopped:
        return {**out, "ok": False, "status": "stopped", "message": "Stopped: nothing was saved."}
    except Exception as exc:  # noqa: BLE001
        return {**out, "ok": False, "message": f"I couldn't write it: {exc}"}
    if not content or (kind == "page" and not re.search(r"<[a-z!]", content, re.I)):
        return {**out, "ok": False,
                "message": f"The {NOUN[kind]} came back empty, so nothing was saved."}
    if len(content) > MAX_CONTENT:
        return {**out, "ok": False,
                "message": f"The {NOUN[kind]} came back too long to keep, so nothing was saved."}
    a = {"id": old["id"] if old else _new_id(now), "title": title, "kind": kind,
         **({"language": language} if language else {}), "content": content,
         "created": old["created"] if old else now, "updated": now,
         **({"versions": _with_past(old)} if old else {})}
    try:
        _save(a)
    except OSError as exc:
        return {**out, "ok": False, "message": f"I wrote it, but it couldn't be saved: {exc}"}
    return {**out, "ok": True, "message": receipt(a, bool(old)), "artifact": _card(a)}


# ── edit_artifact (the model's editor) and the user's own edits ───────────────

def _save_content(a: dict, content: str, now: float) -> dict:
    out = {"type": "edit_artifact", "artifact": _card(a)}
    if content == a["content"]:
        return {**out, "ok": False, "message": "That leaves it as it was: nothing changed."}
    if not content.strip():
        return {**out, "ok": False, "message": "That would leave it empty, so nothing was saved."}
    if len(content) > MAX_CONTENT:
        return {**out, "ok": False, "message": "That makes it too long to keep, so nothing was saved."}
    nxt = {**a, "content": content, "updated": now, "versions": _with_past(a)}
    _save(nxt)
    return {**out, "ok": True, "message": receipt(nxt, True)}


def edit(spec: dict, now: "float | None" = None) -> dict:
    """The edit_artifact action: read one (the chat model never saw its text: a writer
    made it), or change one exact part in place. No writer call: quick, and the rest
    stays word for word."""
    now = now or time.time()
    out = {"type": "edit_artifact"}
    aid = str(spec.get("id") or "").strip().removeprefix("artifact ").strip() or on_screen
    if not aid:
        return {**out, "ok": False,
                "message": "Which one? Give its id from when it was made, or ask the user to open it."}
    a = get(aid)
    if not a:
        return {**out, "ok": False,
                "message": f"There's no artifact {aid} on this PC any more: it may have been deleted."}
    if spec.get("do") == "read":
        start = min(max(0, int(spec.get("from") or 0)), len(a["content"]))
        part = a["content"][start:start + READ_CAP]
        end = start + len(part)
        more = f" To read on, call again with from={end}." if end < len(a["content"]) else ""
        return {**out, "ok": True, "artifact": _card(a),
                "message": f'The {NOUN[a["kind"]]} "{a["title"]}" (id {a["id"]}): characters '
                           f'{start}-{end} of {len(a["content"])}.{more}',
                "feed_to_model": {"name": f'artifact {a["id"]}', "content": part}}
    if spec.get("do") != "change":
        return {**out, "ok": False, "message": "Say read or change."}
    content, why = apply_edit(a["content"], str(spec.get("find") or ""),
                              str(spec.get("text") or ""))
    if content is None:
        return {**out, "ok": False, "message": why}
    return _save_content(a, content, now)


def save_draft(aid: str, content: str, now: "float | None" = None) -> dict:
    """The user's own edit (viewer ▸ Edit ▸ Save). Read fresh, so a change JARVIS made
    while they typed becomes the version theirs replaces, kept in the history."""
    a = get(aid)
    if not a:
        return {"type": "edit_artifact", "ok": False, "message": "It was deleted."}
    return _save_content(a, content, now or time.time())


def restore(aid: str, index: int, now: "float | None" = None) -> "dict | None":
    """Make an earlier version current again. The one it replaces joins the history, so
    restoring loses nothing and can itself be undone."""
    a = get(aid)
    versions = (a or {}).get("versions") or []
    if not a or not 0 <= index < len(versions):
        return None
    restored = {"id": a["id"], "created": a["created"], **versions[index],
                "updated": now or time.time(), "versions": _with_past(a)}
    if not restored.get("language"):
        restored.pop("language", None)
    _save(restored)
    return restored
