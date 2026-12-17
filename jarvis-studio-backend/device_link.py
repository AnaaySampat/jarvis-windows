"""Phone and PC as one JARVIS — the PC's half of contract devices-v1.

The phone repo's ``docs/DEVICES.md`` and ``contracts/devices-v1`` (vendored here byte for
byte) are the source of truth. Every message rides the paired phone's signed link
(server/websocket_server.py): the phone sends ``{type, data}``, this PC answers
``{event, data}``, both carrying ``contract_version: "1.0.0"``.

What this PC does:

* **Node status.** ``node.hello`` → ``node.status``: this PC (its host id, its name, the
  capabilities it will honour *right now*) and whether the user is at it — on Windows
  from ``GetLastInputInfo`` (active under 120 s idle, idle under 900 s, away after) and
  a locked-session check; ``unknown`` elsewhere. When that state changes, every phone
  that said hello gets an unsolicited ``node.status`` (``request_id: ""``); the check
  runs every 15 s on the main loop (``presence_loop``).
* **Hand-offs from the phone.** ``handoff.offer`` → a link opens in the default browser
  (http/https only, checked again here), text shows in the HUD and goes on the
  clipboard; ``handoff.result`` says what really happened. Setting "Open what my phone
  hands over" (``devices.json`` ``open_handoffs``, on by default — the phone already
  asked its user) off → ``refused`` / ``not_accepted``.
* **Files from the phone.** ``artifact.offer`` → the manifest is checked (size ≤ 50 MiB,
  the bundle's blocked extensions and media types, a bare file name), the file is
  fetched chunk by chunk (``artifact.fetch`` / ``artifact.chunk``) into a temp file, its
  SHA-256 checked, then moved into ``Downloads\\JARVIS`` under a name that never
  overwrites, and ``artifact.done`` says ``saved`` / ``refused`` / ``failed``. Setting
  "Accept files from my phone" (``accept_files``, on by default) off → ``not_accepted``.
* **Files to the phone.** ``artifact.pull`` (an id ``files.recent`` listed) →
  ``artifact.offer`` purpose ``pull``; ``send_to_phone`` (the PC's own model, through
  ``actions.run_specs`` and its consent gate) → purpose ``send``. Chunks are served only
  for ids this PC registered and offered to that phone (device_artifacts.py).
* **Continue on the phone.** ``continue_on_phone`` sends ``handoff.offer`` (the browser's
  current page, a link or text) and reports the phone's ``handoff.result``.

Nothing here is ever reported done on this PC's word: a send or hand-off is ``ok`` only
when the phone's own answer says so, and silence is reported as silence (10 s, or the
time a transfer of that size needs).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import socket
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import contract_schema
import device_artifacts
import jarvis_paths

CONTRACT = "1.0.0"
ANSWER_S = 10.0             # a side that doesn't know a type doesn't answer: give up then
CHUNK_WAIT_S = 30.0
PRESENCE_EVERY_S = 15.0
_SETTINGS = "devices.json"
_DEFAULTS = {"open_handoffs": True, "accept_files": True}
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_PARTIAL = {"crdownload", "part", "partial", "download", "tmp", "opdownload"}
_RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$")
_LATEST = re.compile(r"(?i)^\s*(latest|newest|last)?\s*(download(ed)?( file)?)?\s*$")

NOT_CONNECTED = ("Your phone isn't connected to me right now, sir. Open JARVIS on the phone "
                 "(it connects over Tailscale) and ask again.")
NO_ANSWER = ("Your phone didn't answer within {s} seconds — JARVIS on it may be closed, "
             "or it needs an update that knows about the PC.")


def limits() -> dict:
    return contract_schema.bundle(contract_schema.DEVICES)["limits"]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean(s, cap: int) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", str(s or "")).strip()[:cap]


# ── Settings ──────────────────────────────────────────────────────────────────

def _settings_path() -> Path:
    return jarvis_paths.app_data_dir() / _SETTINGS


def settings() -> dict:
    try:
        raw = json.loads(_settings_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing or corrupt: defaults
        raw = {}
    out = dict(_DEFAULTS)
    out.update({k: bool(raw[k]) for k in _DEFAULTS if isinstance(raw, dict) and k in raw})
    return out


def save_settings(patch: dict) -> dict:
    cur = settings()
    cur.update({k: bool(patch[k]) for k in _DEFAULTS if k in (patch or {})})
    try:
        p = _settings_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(cur), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        print(f"[Devices] couldn't save settings: {exc}", flush=True)
    return cur


# ── Folders ───────────────────────────────────────────────────────────────────

def known_folders() -> "dict[str, Path]":
    try:
        from actions.app_launcher import real_known_folders
        found = real_known_folders()
    except Exception:  # noqa: BLE001
        home = Path.home()
        found = {k: str(home / k) for k in ("Desktop", "Downloads", "Documents")}
    return {k: Path(found[k]) for k in ("Downloads", "Desktop", "Documents") if found.get(k)}


def readable_folders() -> "list[tuple[str, Path]]":
    """(label, folder) for Downloads / Desktop / Documents — or folders inside them —
    that the user allowed JARVIS to read (Settings ▸ allowed folders)."""
    from actions import fs_access
    allowed = []
    for a in fs_access.get_allowed():
        try:
            allowed.append(Path(a).resolve())
        except OSError:
            continue
    out = []
    for label, folder in known_folders().items():
        try:
            folder = folder.resolve()
        except OSError:
            continue
        if not folder.is_dir():
            continue
        if fs_access.is_allowed(folder):
            out.append((label, folder))
            continue
        for a in allowed:          # an allowed folder inside it, e.g. Downloads\\school
            try:
                a.relative_to(folder)
            except ValueError:
                continue
            if a.is_dir():
                out.append((label, a))
    return out


def downloads_folder() -> Path:
    return known_folders().get("Downloads") or Path.home() / "Downloads"


_KINDS = {
    "PDF": {"pdf"},
    "image": {"jpg", "jpeg", "png", "gif", "webp", "heic", "bmp", "svg", "tif", "tiff"},
    "video": {"mp4", "mkv", "mov", "avi", "webm", "m4v"},
    "audio": {"mp3", "m4a", "wav", "flac", "ogg", "aac", "opus"},
    "document": {"doc", "docx", "odt", "rtf", "pages"},
    "spreadsheet": {"xls", "xlsx", "csv", "ods", "numbers"},
    "slides": {"ppt", "pptx", "odp", "key"},
    "archive": {"zip", "rar", "7z", "tar", "gz"},
    "text": {"txt", "md", "json", "log", "xml", "html", "htm"},
}


def kind_of(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return next((k for k, exts in _KINDS.items() if ext in exts), "file")


def _hidden(entry: "os.DirEntry") -> bool:
    if entry.name.startswith(".") or entry.name.lower() in ("desktop.ini", "thumbs.db"):
        return True
    try:
        return bool(getattr(entry.stat(), "st_file_attributes", 0) & 0x6)   # hidden|system
    except OSError:
        return True


def _sendable(name: str, size: int) -> bool:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext not in _PARTIAL and device_artifacts.file_ok_to_send(name, size, limits()) is None


def _scan(root: Path, depth: int, budget: list, out: list, label: str, since: float) -> None:
    try:
        it = os.scandir(root)
    except OSError:
        return
    with it:
        for e in it:
            if budget[0] <= 0:
                return
            budget[0] -= 1
            if _hidden(e):
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    if depth > 0:
                        _scan(Path(e.path), depth - 1, budget, out, label, since)
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
                st = e.stat()
            except OSError:
                continue
            if st.st_mtime >= since and _sendable(e.name, st.st_size):
                out.append((st.st_mtime, e.name, st.st_size, label, Path(e.path)))


def recent_files(query: str = "", since_hours: int = 24, max_results: int = 10,
                 now: "float | None" = None) -> "list[dict]":
    since_hours = min(max(int(since_hours or 24), 1), 168)
    max_results = min(max(int(max_results or 10), 1), 20)
    since = (time.time() if now is None else now) - since_hours * 3600
    found, seen = [], set()
    for label, folder in readable_folders():
        budget = [4000]
        _scan(folder, 1, budget, found, label, since)
    words = [w for w in str(query or "").lower().split() if w]
    rows = []
    for mtime, name, size, label, path in sorted(found, key=lambda r: -r[0]):
        if path in seen or not all(w in name.lower() for w in words):
            continue
        seen.add(path)
        rows.append({"name": name, "kind": kind_of(name), "size": size, "folder": label,
                     "modified": mtime, "path": path})
        if len(rows) >= max_results:
            break
    return rows


def recent_files_text(query: str = "", since_hours: int = 24, max_results: int = 10) -> str:
    """``files.recent``: one line per file, each with an id registered for 30 minutes.
    Never a path."""
    lines = []
    for r in recent_files(query, since_hours, max_results):
        entry = device_artifacts.register(r["path"])
        when = datetime.fromtimestamp(r["modified"]).strftime("%d %b %H:%M")
        name = device_artifacts.safe_display_name(r["name"])
        lines.append(f"{name} · {r['kind']} · {device_artifacts.human_size(r['size'])} · "
                     f"{r['folder']} · {when} · [file:{entry.artifact_id}]")
    return "\n".join(lines)


def newest_download() -> "Path | None":
    found = []
    _scan(downloads_folder(), 0, [4000], found, "Downloads", 0)
    return max(found, key=lambda r: r[0])[4] if found else None


# ── Presence ──────────────────────────────────────────────────────────────────

def presence_supported() -> bool:
    return os.name == "nt"


def _idle_seconds() -> "int | None":
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        return max(0, ((tick - info.dwTime) & 0xFFFFFFFF) // 1000)
    except Exception:  # noqa: BLE001
        return None


def _locked() -> "bool | None":
    """True while the session is locked: the input desktop is then Winlogon's, which a
    user process can't open."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        handle = user32.OpenInputDesktop(0, False, 0x0100)   # DESKTOP_SWITCHDESKTOP
        if not handle:
            return True
        user32.CloseDesktop(handle)
        return False
    except Exception:  # noqa: BLE001
        return None


def classify(idle_s: "int | None", locked: "bool | None") -> str:
    if locked:
        return "locked"
    if idle_s is None:
        return "unknown"
    p = limits()["presence"]
    if idle_s < p["active_below_idle_s"]:
        return "active"
    return "idle" if idle_s < p["idle_below_idle_s"] else "away"


# Tests swap these.
read_idle = _idle_seconds
read_locked = _locked
_presence = {"state": "", "since_ms": None}


def presence_now(now_ms: "int | None" = None) -> dict:
    now_ms = _now_ms() if now_ms is None else now_ms
    locked = read_locked()
    idle = None if locked else read_idle()
    state = classify(idle, locked)
    if state != _presence["state"]:
        if state in ("idle", "away") and idle is not None:
            # When the state began: idle/away begin with the last input, plus the threshold.
            p = limits()["presence"]
            started = idle - (p["active_below_idle_s"] if state == "idle" else p["idle_below_idle_s"])
            _presence["since_ms"] = now_ms - max(0, started) * 1000
        elif state == "active" and idle is not None:
            _presence["since_ms"] = now_ms - idle * 1000
        else:
            _presence["since_ms"] = None if state == "unknown" else now_ms
        _presence["state"] = state
    return {"state": state, "idle_s": idle if state != "locked" else None,
            "since_ms": _presence["since_ms"]}


# ── The node ──────────────────────────────────────────────────────────────────

_host_id = ""


def pc_name() -> str:
    name = os.environ.get("COMPUTERNAME") or socket.gethostname() or ""
    return _clean(name, 64) or "PC"


def capabilities() -> "list[str]":
    s = settings()
    caps = ["tools.read"]
    if s["open_handoffs"]:
        caps += ["handoff.url", "handoff.text"]
    if s["accept_files"]:
        caps.append("files.receive")
    caps.append("files.send")
    try:
        if readable_folders():
            caps.append("files.recent")
    except Exception:  # noqa: BLE001
        pass
    if presence_supported():
        caps.append("presence")
    return caps


def node(now_ms: "int | None" = None) -> dict:
    now_ms = _now_ms() if now_ms is None else now_ms
    return {"node_id": _host_id or "pc", "kind": "pc", "name": pc_name(),
            "capabilities": capabilities(), "presence": presence_now(now_ms),
            "issued_at_ms": now_ms}


# ── The link ──────────────────────────────────────────────────────────────────

_loop: "asyncio.AbstractEventLoop | None" = None
_send = None            # async (device_id, event, data) -> sockets sent to
_connected = None       # () -> set of device ids with a live socket
_hello: "set[str]" = set()


def _default_open_url(url: str) -> bool:
    import webbrowser
    return bool(webbrowser.open(url, new=2))


def _default_clipboard(text: str) -> bool:
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception:  # noqa: BLE001 — pyperclip missing: the HUD still shows it
        return False


async def _default_hud(text: str) -> None:
    from server.websocket_server import emit_local
    await emit_local("response", text)


open_url = _default_open_url
set_clipboard = _default_clipboard
hud_line = _default_hud


def configure(loop, send, connected, host_id: str) -> None:
    global _loop, _send, _connected, _host_id
    _loop, _send, _connected, _host_id = loop, send, connected, str(host_id or "")


async def _to(device_id: str, event: str, data: dict) -> bool:
    if _send is None:
        return False
    try:
        return bool(await _send(device_id, event, {"contract_version": CONTRACT, **data}))
    except Exception as exc:  # noqa: BLE001
        print(f"[Devices] couldn't send {event}: {exc}", flush=True)
        return False


def _valid(schema: str, data) -> bool:
    return contract_schema.valid(contract_schema.DEVICES, schema, data)


async def _blocking(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


# ── Nodes ─────────────────────────────────────────────────────────────────────

_last_pushed: "tuple | None" = None


async def on_hello(device_id: str, data) -> None:
    if not _valid("node_hello", data):
        return
    _hello.add(device_id)
    status = await _blocking(node)
    await _to(device_id, "node.status", {"request_id": data["request_id"], "node": status})


async def push_status_if_changed(force: bool = False) -> int:
    """An unsolicited node.status to every connected phone that said hello, when this
    PC's presence state or capabilities changed. Returns how many it went to."""
    global _last_pushed
    status = await _blocking(node)
    key = (status["presence"]["state"], tuple(status["capabilities"]))
    if key == _last_pushed and not force:
        return 0
    _last_pushed = key
    live = set(_connected() if _connected else ()) & _hello
    sent = 0
    for device in sorted(live):
        sent += await _to(device, "node.status", {"request_id": "", "node": status})
    return sent


async def presence_loop(every_s: float = PRESENCE_EVERY_S) -> None:
    while True:
        try:
            await push_status_if_changed()
        except Exception as exc:  # noqa: BLE001 — never kill the loop
            print(f"[Devices] presence check failed: {exc}", flush=True)
        await asyncio.sleep(max(15.0, every_s))


# ── Hand-offs ─────────────────────────────────────────────────────────────────

def clean_url(raw) -> "str | None":
    """An http(s) link with a host and no spaces or control characters, ≤ 2,048."""
    url = str(raw or "").strip()
    if not url or len(url) > limits()["url_chars"] or re.search(r"[\s\x00-\x1f\x7f]", url):
        return None
    if not re.match(r"(?i)^[a-z][a-z0-9+.-]*://", url) and re.match(
            r"(?i)^(localhost|[a-z0-9-]+(\.[a-z0-9-]+)+)(:\d+)?(/|$)", url):
        url = "https://" + url               # an address bar often hides the scheme
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return url if len(url) <= limits()["url_chars"] else None


def _handoff_result(handoff_id: str, status: str, code: str = "", message: str = "") -> dict:
    out = {"handoff_id": handoff_id, "status": status, "completed_at_ms": _now_ms()}
    if code:
        out["error"] = {"code": code, "message": _clean(message, 300)}
    return out


async def on_handoff_offer(device_id: str, data) -> None:
    hid = data.get("handoff_id") if isinstance(data, dict) else None
    if not (isinstance(hid, str) and _ID_RE.fullmatch(hid)):
        return
    if not _valid("handoff_offer", data) or data.get("from") != "phone":
        await _to(device_id, "handoff.result",
                  _handoff_result(hid, "refused", "bad_request", "That hand-off isn't valid."))
        return
    if not settings()["open_handoffs"]:
        await _to(device_id, "handoff.result", _handoff_result(
            hid, "refused", "not_accepted",
            "This PC is set not to open what the phone hands over."))
        return
    title = _clean(data.get("title"), 200)
    if data["kind"] == "url":
        url = clean_url(data.get("url"))
        if url is None:
            result = _handoff_result(hid, "refused", "bad_request", "Only http(s) links open.")
        else:
            try:
                ok = await _blocking(open_url, url)
            except Exception:  # noqa: BLE001
                ok = False
            result = _handoff_result(hid, "opened") if ok else \
                _handoff_result(hid, "failed", "failed", "The PC couldn't open its browser.")
            if ok:
                await hud_line(f"📱 Opened from your phone: {title or url}")
    else:
        text = str(data.get("text") or "")[:limits()["handoff_text_chars"]]
        copied = await _blocking(set_clipboard, text)
        head = f"📱 From your phone{': ' + title if title else ''}"
        await hud_line(f"{head}{' (copied to the clipboard)' if copied else ''}\n\n{text}")
        result = _handoff_result(hid, "shown")
    print(f"[Devices] hand-off from the phone: {result['status']}", flush=True)
    await _to(device_id, "handoff.result", result)


_handoffs: "dict[str, tuple[str, asyncio.Future]]" = {}


async def on_handoff_result(device_id: str, data) -> None:
    if not _valid("handoff_result", data):
        return
    entry = _handoffs.get(data["handoff_id"])
    if entry and entry[0] == device_id and not entry[1].done():
        entry[1].set_result(data)


# ── Files from the phone ──────────────────────────────────────────────────────

_incoming: "dict[str, str]" = {}                         # device → artifact id in progress
_chunks: "dict[tuple[str, str], tuple[int, asyncio.Future]]" = {}


def safe_filename(name) -> "str | None":
    """The name a received file is saved under, or None when it can't be one: no path,
    no control characters, not a reserved Windows name, no trailing dots or spaces
    (Windows would drop them and turn "a.exe." into an .exe)."""
    if not isinstance(name, str) or "/" in name or "\\" in name or ":" in name:
        return None
    clean = re.sub(r'[\x00-\x1f\x7f<>"|?*]', "_", name).strip().rstrip(". ")
    if not clean or clean in (".", "..") or clean.startswith(".") or _RESERVED.match(clean):
        return None
    return clean[:200]


def destination() -> Path:
    return downloads_folder() / "JARVIS"


def unique_place(tmp: Path, folder: Path, name: str) -> Path:
    """Move ``tmp`` into ``folder`` as ``name`` (or "name (2).ext"…), never over a file."""
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    for n in range(1, 1000):
        candidate = folder / (name if n == 1 else f"{stem} ({n}){'.' + ext if ext else ''}")
        try:
            os.link(tmp, candidate)                  # fails if it exists: no overwrite
        except FileExistsError:
            continue
        except OSError:
            if candidate.exists():
                continue
            os.rename(tmp, candidate)                # a link-less volume
            return candidate
        os.unlink(tmp)
        return candidate
    raise OSError("no free name")


def _done(artifact_id: str, status: str, code: str = "", message: str = "",
          saved_as: str = "") -> dict:
    out = {"artifact_id": artifact_id, "status": status}
    if saved_as:
        out["saved_as"] = saved_as[:200]
    if code:
        out["error"] = {"code": code, "message": _clean(message, 300)}
    return out


def check_incoming(offer) -> "tuple[str, str] | None":
    """(code, message) when an offer from the phone is refused before any byte moves."""
    size = ((offer.get("manifest") or {}) if isinstance(offer, dict) else {}).get("size")
    if isinstance(size, int) and size > limits()["max_file_bytes"]:
        return "too_large", "Files over 50 MiB aren't sent between devices."   # say why
    if not _valid("artifact_offer", offer):
        return "bad_request", "That file offer isn't valid."
    m = offer["manifest"]
    if m["owning_device"] != "phone" or offer["purpose"] not in ("send", "handoff"):
        return "bad_request", "This PC only takes files the phone sends."
    if not settings()["accept_files"]:
        return "not_accepted", "This PC is set not to accept files from the phone."
    if offer["expires_at_ms"] <= _now_ms():
        return "expired", "That offer has expired."
    name = safe_filename(m["filename"])
    if name is None:
        return "bad_request", "That file name can't be saved."
    lim = limits()
    if m["size"] > lim["max_file_bytes"]:
        return "too_large", "Files over 50 MiB aren't sent between devices."
    if device_artifacts.file_ok_to_send(name, 0, lim) == "blocked_type" \
            or m["media_type"] in lim["blocked_media_types"]:
        return "blocked_type", "This PC doesn't take that kind of file from the phone."
    return None


async def on_artifact_offer(device_id: str, data) -> None:
    aid = (data.get("manifest") or {}).get("artifact_id") if isinstance(data, dict) else None
    if not (isinstance(aid, str) and _ID_RE.fullmatch(aid)):
        return
    why = check_incoming(data)
    if why is None and device_id in _incoming:
        why = ("busy", "The PC is already receiving a file from the phone.")
    if why is not None:
        print(f"[Devices] refused a file from the phone: {why[0]}", flush=True)
        await _to(device_id, "artifact.done", _done(aid, "refused", *why))
        return
    _incoming[device_id] = aid
    try:
        done = await _receive(device_id, data)
    finally:
        _incoming.pop(device_id, None)
        _chunks.pop((device_id, aid), None)
    print(f"[Devices] file from the phone: {done['status']}", flush=True)
    await _to(device_id, "artifact.done", done)
    if done["status"] == "saved":
        await hud_line(f"📱 Saved {done['saved_as']} from your phone to Downloads\\JARVIS.")


async def _receive(device_id: str, offer: dict) -> dict:
    m = offer["manifest"]
    aid, size, name = m["artifact_id"], m["size"], safe_filename(m["filename"])
    folder = destination()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".incoming-", suffix=".part", dir=folder)
    except OSError:
        return _done(aid, "failed", "failed", "The PC couldn't write to Downloads\\JARVIS.")
    tmp = Path(tmp_name)
    keep = False
    try:
        h, offset = hashlib.sha256(), 0
        with os.fdopen(fd, "wb") as out:
            while True:
                if _now_ms() > offer["expires_at_ms"]:
                    return _done(aid, "failed", "expired", "The offer expired mid-transfer.")
                want = min(limits()["chunk_bytes"], max(size - offset, 1))
                fut = asyncio.get_running_loop().create_future()
                _chunks[(device_id, aid)] = (offset, fut)
                if not await _to(device_id, "artifact.fetch",
                                 {"artifact_id": aid, "offset": offset, "length": want}):
                    return _done(aid, "failed", "offline", "The phone went offline.")
                try:
                    chunk = await asyncio.wait_for(fut, CHUNK_WAIT_S)
                except asyncio.TimeoutError:
                    return _done(aid, "failed", "timeout", "The phone stopped sending the file.")
                if chunk.get("error"):
                    code = chunk["error"]["code"]
                    return _done(aid, "failed", code, "The phone stopped offering the file.")
                try:
                    raw = base64.b64decode(chunk["data"], validate=True)
                except (binascii.Error, ValueError):
                    return _done(aid, "failed", "bad_request", "A part of the file was garbled.")
                if len(raw) > want or offset + len(raw) > size or (not raw and not chunk["eof"]):
                    return _done(aid, "failed", "bad_request", "The file didn't match its offer.")
                out.write(raw)
                h.update(raw)
                offset += len(raw)
                if chunk["eof"]:
                    break
        if offset != size:
            return _done(aid, "failed", "checksum_mismatch", "The file arrived incomplete.")
        if h.hexdigest() != m["sha256"]:
            return _done(aid, "failed", "checksum_mismatch", "The file arrived damaged.")
        try:
            final = unique_place(tmp, folder, name)
        except OSError:
            return _done(aid, "failed", "failed", "The PC couldn't save the file.")
        keep = True
        return _done(aid, "saved", saved_as=final.name)
    finally:
        if not keep:
            try:
                tmp.unlink()
            except OSError:
                pass


async def on_artifact_chunk(device_id: str, data) -> None:
    if not _valid("artifact_chunk", data):
        return
    pending = _chunks.get((device_id, data["artifact_id"]))
    if pending and pending[0] == data["offset"] and not pending[1].done():
        pending[1].set_result(data)


# ── Files to the phone ────────────────────────────────────────────────────────

_fetched: "dict[tuple[str, str], asyncio.Event]" = {}
_sends: "dict[tuple[str, str], asyncio.Future]" = {}


async def on_artifact_fetch(device_id: str, data) -> None:
    aid = data.get("artifact_id") if isinstance(data, dict) else None
    if not (isinstance(aid, str) and _ID_RE.fullmatch(aid)):
        return                                  # never a path; nothing to answer to
    if not _valid("artifact_fetch", data):
        reply = {"artifact_id": aid, "offset": 0, "data": "", "eof": True,
                 "error": {"code": "bad_request", "message": "Chunks are at most 256 KiB."}}
    else:
        reply = await _blocking(device_artifacts.chunk, device_id, aid, data["offset"],
                                data["length"])
    ev = _fetched.get((device_id, aid))
    if ev is not None:
        ev.set()
    await _to(device_id, "artifact.chunk", reply)


def _manifest(entry: device_artifacts.Entry) -> dict:
    return {"contract_version": CONTRACT, "artifact_id": entry.artifact_id,
            "filename": device_artifacts.safe_display_name(entry.filename) or "file",
            "media_type": entry.media_type, "size": entry.size, "sha256": entry.sha256,
            "task_id": "pc-handoff", "owning_device": "windows"}


def _offer(entry: device_artifacts.Entry, purpose: str, request_id: str = "",
           note: str = "") -> dict:
    entry.expires_at = time.time() + device_artifacts.TTL_S
    out = {"offer_id": "off_" + secrets.token_urlsafe(12), "request_id": request_id,
           "purpose": purpose, "manifest": _manifest(entry),
           "expires_at_ms": int(entry.expires_at * 1000)}
    if note:
        out["note"] = note
    return out


async def on_artifact_pull(device_id: str, data) -> None:
    if not _valid("artifact_pull", data):
        return
    aid = data["artifact_id"]
    entry = device_artifacts.get(aid)
    if entry is None:
        await _to(device_id, "artifact.done", _done(
            aid, "refused", "unknown_artifact", "This PC isn't listing that file any more."))
        return
    try:
        await _blocking(device_artifacts.seal, entry)
    except OSError:
        await _to(device_id, "artifact.done",
                  _done(aid, "failed", "expired", "The file is no longer on the PC."))
        return
    why = device_artifacts.file_ok_to_send(entry.filename, entry.size, limits())
    if why:
        await _to(device_id, "artifact.done", _done(
            aid, "refused", why, "That file can't be sent to the phone."))
        return
    device_artifacts.offer_to(entry, device_id)
    await _to(device_id, "artifact.offer", _offer(entry, "pull", data["request_id"]))


async def on_artifact_done(device_id: str, data) -> None:
    if not _valid("artifact_done", data):
        return
    fut = _sends.get((device_id, data["artifact_id"]))
    if fut is not None and not fut.done():
        fut.set_result(data)
    elif data["status"] == "saved":
        entry = device_artifacts.get(data["artifact_id"])
        if entry is not None and device_id in entry.offered_to:
            await hud_line(f"📱 Your phone saved {entry.filename}.")


def _result(kind: str, ok: bool, message: str) -> dict:
    return {"type": kind, "ok": ok, "message": message, "speak": "",
            "feed_to_model": {"name": "phone", "content":
                              ("The phone confirmed it" if ok else "It did NOT happen")
                              + f" (from the phone's own answer): {message}"}}


def _transfer_timeout(size: int) -> float:
    return min(600.0, 30.0 + size / 200_000)


def resolve_file(raw: str) -> "tuple[Path | None, str]":
    """(file, '') or (None, why). ``raw`` is a path inside the folders JARVIS may read,
    or "latest download"."""
    raw = str(raw or "").strip().strip('"')
    if not raw:
        return None, "Which file should I send? Name it, or say your latest download."
    if _LATEST.fullmatch(raw):
        p = newest_download()
        return (p, "") if p else (None, "There's nothing in your Downloads folder to send.")
    from actions import fs_access
    try:
        p = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        return None, "I couldn't find that file."
    if not fs_access.is_allowed(p):
        return None, ("That file isn't in a folder you've let me read (Settings ▸ allowed "
                      "folders), so I won't send it.")
    if not p.is_file():
        return None, "I couldn't find that file."
    return p, ""


async def send_file(raw: str) -> dict:
    """``send_to_phone``: offer a file; ok only on the phone's own ``saved``."""
    path, why = await _blocking(resolve_file, raw)
    if path is None:
        return _result("send_to_phone", False, why)
    devices = sorted(_connected() if _connected else ())
    if not devices or _send is None:
        return _result("send_to_phone", False, NOT_CONNECTED)
    device = devices[0]
    entry = device_artifacts.register(path)
    try:
        await _blocking(device_artifacts.seal, entry)
    except OSError:
        device_artifacts.forget(entry.artifact_id)
        return _result("send_to_phone", False, f"I couldn't read {path.name}.")
    bad = device_artifacts.file_ok_to_send(entry.filename, entry.size, limits())
    if bad:
        device_artifacts.forget(entry.artifact_id)
        return _result("send_to_phone", False, f"{entry.filename} can't go to the phone: " + (
            "it's over 50 MB." if bad == "too_large" else "the phone doesn't take that kind of file."))
    device_artifacts.offer_to(entry, device)
    key = (device, entry.artifact_id)
    fut = asyncio.get_running_loop().create_future()
    _sends[key], _fetched[key] = fut, asyncio.Event()
    try:
        if not await _to(device, "artifact.offer", _offer(entry, "send", note="From your PC")):
            return _result("send_to_phone", False, NOT_CONNECTED)
        print("[Devices] offered a file to the phone", flush=True)
        first = asyncio.ensure_future(_fetched[key].wait())
        await asyncio.wait([fut, first], timeout=ANSWER_S, return_when=asyncio.FIRST_COMPLETED)
        first.cancel()
        if not fut.done() and not _fetched[key].is_set():
            return _result("send_to_phone", False, NO_ANSWER.format(s=int(ANSWER_S)))
        try:
            done = await asyncio.wait_for(fut, _transfer_timeout(entry.size))
        except asyncio.TimeoutError:
            return _result("send_to_phone", False, f"Your phone started fetching "
                           f"{entry.filename} but didn't say it was saved.")
    finally:
        _sends.pop(key, None)
        _fetched.pop(key, None)
    if done["status"] == "saved":
        where = done.get("saved_as") or entry.filename
        print("[Devices] the phone saved the file", flush=True)
        return _result("send_to_phone", True, f"Your phone saved {entry.filename}"
                       + (f" as {_clean(where, 200)}" if where != entry.filename else "")
                       + " in its JARVIS downloads.")
    err = (done.get("error") or {}).get("code", "")
    why = {"not_accepted": "it's set not to accept files from the PC",
           "blocked_type": "it doesn't take that kind of file",
           "too_large": "it's too large", "checksum_mismatch": "the file arrived damaged",
           "busy": "it's busy with another file"}.get(err, err.replace("_", " ") or "no reason given")
    device_artifacts.forget(entry.artifact_id)
    return _result("send_to_phone", False,
                   f"Your phone {'refused' if done['status'] == 'refused' else 'failed to save'} "
                   f"{entry.filename}: {why}.")


def current_page() -> "tuple[str, str] | None":
    """(url, title) of the browser's page in front (actions/now_playing.py reads the
    address bars; JARVIS's own browser page last)."""
    try:
        from actions import now_playing
        windows = now_playing.browser_windows()
    except Exception:  # noqa: BLE001
        return None
    try:
        from actions import browser
        own_open = bool(browser.state().get("open"))
    except Exception:  # noqa: BLE001
        own_open = False
    # browser_windows lists JARVIS's own page first (when it's open), then the user's
    # browsers front to back: the user's page in front wins.
    ordered = windows[1:] + windows[:1] if own_open and windows else windows
    for w in ordered:
        url = clean_url(w.get("url"))
        if url:
            return url, _clean(w.get("title"), 200)
    return None


async def handoff(url: str = "", text: str = "", title: str = "") -> dict:
    """``continue_on_phone``: a link (or the browser's page) or text to the phone, which
    shows a notification. ok only on the phone's own ``shown`` / ``opened``."""
    title = _clean(title, 200)
    text = str(text or "").strip()
    data = {"handoff_id": "hof_" + secrets.token_urlsafe(12), "title": title,
            "created_at_ms": _now_ms(), "from": "pc"}
    if text and not url:
        if len(text) > limits()["handoff_text_chars"]:
            return _result("continue_on_phone", False, "That text is too long to hand over.")
        data.update(kind="text", text=text)
    else:
        if url:
            clean = clean_url(url)
            if clean is None:
                return _result("continue_on_phone", False, "Only http(s) links can go to the phone.")
        else:
            page = await _blocking(current_page)
            if page is None:
                return _result("continue_on_phone", False,
                               "I can't see a web page open in your browser to hand over.")
            clean, data["title"] = page[0], title or page[1]
        data.update(kind="url", url=clean)
    devices = sorted(_connected() if _connected else ())
    if not devices or _send is None:
        return _result("continue_on_phone", False, NOT_CONNECTED)
    device = devices[0]
    fut = asyncio.get_running_loop().create_future()
    _handoffs[data["handoff_id"]] = (device, fut)
    try:
        if not await _to(device, "handoff.offer", data):
            return _result("continue_on_phone", False, NOT_CONNECTED)
        try:
            answer = await asyncio.wait_for(fut, ANSWER_S)
        except asyncio.TimeoutError:
            return _result("continue_on_phone", False, NO_ANSWER.format(s=int(ANSWER_S)))
    finally:
        _handoffs.pop(data["handoff_id"], None)
    what = data.get("title") or ("the link" if data["kind"] == "url" else "the text")
    if answer["status"] in ("shown", "opened"):
        return _result("continue_on_phone", True,
                       f"It's on your phone as a notification — tap it to open {what}.")
    code = (answer.get("error") or {}).get("code", "")
    why = "it's set not to take hand-offs from the PC" if code == "not_accepted" else \
        (code.replace("_", " ") or "no reason given")
    return _result("continue_on_phone", False, f"Your phone didn't take it: {why}.")


def run(spec: dict) -> dict:
    """actions._run_one entry for ``send_to_phone`` / ``continue_on_phone``. Runs on an
    executor thread; the round trip on the main loop."""
    kind = str(spec.get("type") or "")
    if _loop is None or not _loop.is_running():
        return _result(kind, False, NOT_CONNECTED)
    if kind == "send_to_phone":
        coro, wait = send_file(spec.get("file") or spec.get("path") or ""), 660.0
    else:
        coro, wait = handoff(spec.get("url") or "", spec.get("text") or "",
                             spec.get("title") or ""), ANSWER_S + 15
    fut = asyncio.run_coroutine_threadsafe(coro, _loop)
    try:
        return fut.result(timeout=wait)
    except Exception as exc:  # noqa: BLE001
        fut.cancel()
        return _result(kind, False, f"Couldn't reach your phone ({type(exc).__name__}).")


def describe(spec: dict) -> str:
    """The PC's consent prompt for a send (actions.needs_permission)."""
    raw = str(spec.get("file") or spec.get("path") or "")
    if raw.strip() and _LATEST.fullmatch(raw.strip()):
        p = newest_download()
        return f"send “{p.name}” (your newest download) to your phone" if p else \
            "send your newest download to your phone"
    return f"send “{Path(raw).name or raw}” to your phone"


def reset_for_tests() -> None:
    global _last_pushed
    _hello.clear()
    _handoffs.clear()
    _incoming.clear()
    _chunks.clear()
    _fetched.clear()
    _sends.clear()
    _last_pushed = None
    _presence.update(state="", since_ms=None)
