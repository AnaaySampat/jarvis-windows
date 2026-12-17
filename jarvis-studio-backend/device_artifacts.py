"""Files this PC lends the paired phone, by opaque id (contract devices-v1).

A file is never named to the phone by its path. Whatever lists or offers one
(``files.recent``, an ``artifact.pull``, ``send_to_phone``) registers it here and gets an
id like ``art_3q2…`` (``^[A-Za-z0-9_-]{1,128}$``) that lives 30 minutes. The phone can
only ever name an id; an id this PC didn't make, or one that expired, is unknown.

Chunks are served only for an id that was *offered* (its size and SHA-256 fixed in an
``artifact.offer``) to the device that asks, and only while the file is still the one
that was offered: a file that changed since is ``expired``, so the phone never gets a
mix of two versions.
"""

from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

TTL_S = 30 * 60
CHUNK_MAX = 262_144
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_MEDIA_RE = re.compile(r"[a-z0-9.+-]+/[a-z0-9.+-]+")
_MAX_ENTRIES = 500


@dataclass
class Entry:
    artifact_id: str
    path: Path
    expires_at: float
    filename: str
    size: int = 0
    mtime_ns: int = 0
    sha256: str = ""
    media_type: str = "application/octet-stream"
    offered_to: "set[str]" = field(default_factory=set)


_lock = threading.Lock()
_entries: "dict[str, Entry]" = {}
_clock = time.time


def _now() -> float:
    return _clock()


def _prune(now: float) -> None:
    for aid in [a for a, e in _entries.items() if e.expires_at <= now]:
        _entries.pop(aid, None)
    while len(_entries) > _MAX_ENTRIES:       # oldest first
        _entries.pop(min(_entries, key=lambda a: _entries[a].expires_at), None)


def media_type(name: str) -> str:
    guess = (mimetypes.guess_type(name)[0] or "").lower()
    return guess if _MEDIA_RE.fullmatch(guess) else "application/octet-stream"


def register(path, ttl_s: float = TTL_S) -> Entry:
    """A new id for ``path`` (a file), valid for ``ttl_s`` seconds (at most 30 min)."""
    p = Path(path)
    now = _now()
    with _lock:
        _prune(now)
        aid = "art_" + secrets.token_urlsafe(18)
        entry = Entry(aid, p, now + min(float(ttl_s), TTL_S), p.name)
        _entries[aid] = entry
    return entry


def get(artifact_id) -> "Entry | None":
    if not isinstance(artifact_id, str) or not ID_RE.fullmatch(artifact_id):
        return None
    with _lock:
        _prune(_now())
        return _entries.get(artifact_id)


def seal(entry: Entry) -> Entry:
    """Fix the file's size, time and SHA-256 for an offer (reads the whole file: run
    it off the event loop). Raises OSError when the file is gone."""
    st = entry.path.stat()
    if not entry.path.is_file():
        raise OSError("not a file")
    h = hashlib.sha256()
    with open(entry.path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    st2 = entry.path.stat()
    if (st.st_size, st.st_mtime_ns) != (st2.st_size, st2.st_mtime_ns):
        raise OSError("the file changed while it was read")
    entry.size, entry.mtime_ns, entry.sha256 = st.st_size, st.st_mtime_ns, h.hexdigest()
    entry.media_type = media_type(entry.filename)
    return entry


def offer_to(entry: Entry, device_id: str) -> None:
    with _lock:
        entry.offered_to.add(device_id)


def forget(artifact_id: str) -> None:
    with _lock:
        _entries.pop(artifact_id, None)


def chunk(device_id: str, artifact_id, offset, length) -> dict:
    """The answer to an ``artifact.fetch``: ``artifact.chunk`` data (without
    contract_version). Reads the file: run it off the event loop."""
    out = {"artifact_id": artifact_id if isinstance(artifact_id, str) else "", "offset":
           offset if isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0
           else 0, "data": "", "eof": True}

    def fail(code: str, message: str) -> dict:
        return {**out, "error": {"code": code, "message": message}}

    entry = get(artifact_id)
    if entry is None or device_id not in entry.offered_to or not entry.sha256:
        return fail("unknown_artifact", "This PC isn't offering that file.")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 \
            or not isinstance(length, int) or isinstance(length, bool) \
            or not 1 <= length <= CHUNK_MAX or offset > entry.size:
        return fail("bad_request", "That part of the file can't be sent.")
    try:
        st = entry.path.stat()
        if (st.st_size, st.st_mtime_ns) != (entry.size, entry.mtime_ns):
            return fail("expired", "The file changed on the PC since it was offered.")
        with open(entry.path, "rb") as f:
            f.seek(offset)
            data = f.read(min(length, entry.size - offset))
    except OSError:
        return fail("expired", "The file is no longer on the PC.")
    return {**out, "data": base64.b64encode(data).decode("ascii"),
            "eof": offset + len(data) >= entry.size}


def clear() -> None:
    """Tests."""
    with _lock:
        _entries.clear()


def file_ok_to_send(name: str, size: int, limits: dict) -> "str | None":
    """Why a file can't go to the phone (an error code), or None: what the receiver
    would refuse anyway (devices-v1 ``limits``)."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in set(limits.get("blocked_extensions") or ()) or \
            media_type(name) in set(limits.get("blocked_media_types") or ()):
        return "blocked_type"
    if size > int(limits.get("max_file_bytes") or 0):
        return "too_large"
    return None


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def safe_display_name(name: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "", os.path.basename(name or ""))[:200]
