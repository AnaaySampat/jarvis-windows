"""The read-only tools this PC lends the paired phone (contract pc-tools-v1).

The phone asks ``tools.list`` and gets ``tools.listing``: every tool this PC can run that
only reads, in a listing signed with the PC's host key (the key the phone pinned at
pairing). It asks ``tools.call`` and gets ``tools.result``, always labelled
``trust: "untrusted"``. The contract is ``contracts/pc-tools-v1`` (vendored byte for byte
from the phone repo) and the phone repo's ``docs/PC-TOOLS.md``.

What goes in the listing — only tools that read, never one that sends, changes or
deletes:

* ``gmail.search`` / ``gmail.read`` (or ``email.*`` for another IMAP provider) over the
  mailbox connector (``actions/email_box.py``), only while one is connected;
* each connected MCP server's tools whose own annotations say they only read
  (``readOnlyHint`` true and not ``destructiveHint``), when their argument schema fits the
  contract's subset — a server the user *trusts* doesn't make its other tools readable;
* ``files.recent`` (``device_link.recent_files``): the newest files in the folders of
  Downloads, Desktop and Documents the user allowed JARVIS to read.

Each tool also has to pass the phone's own effect-word filter (``effect_word``, a port of
``VERBS`` / ``ALWAYS`` / ``CONNECTIVES`` in the phone's ``core/src/remote/pc_tools.rs``):
a tool whose name or description reads like an effect is left out here rather than
refused there.

The signature reuses the host envelope (``DeviceIdentityRegistry.sign_host_envelope``)
with the listing id in the connection-nonce slot, its revision in the counter slot and
``pc_tools.listing.v1`` as the message type, over the listing without its signature —
exactly the material ``docs/PC-TOOLS.md`` names. The revision goes up whenever the set of
tools changes (kept in ``pc_tools.json`` in app data, so it survives a restart).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass
from typing import Awaitable, Callable

import contract_schema
import jarvis_paths

CONTRACT = "1.0.0"
SIGNED_TYPE = "pc_tools.listing.v1"
MAX_TOOLS = 32
TEXT_CAP = 4_000          # what the phone uses; counted in UTF-16 units as it does
DEDUPE_S = 10 * 60
MAX_IN_FLIGHT = 4
_ERROR_MAX = 300
_STATE_FILE = "pc_tools.json"

_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,47}")
_IDENT_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .&+-]{0,31}")
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")

Reply = Callable[[str, dict], Awaitable[object]]


# ── The phone's effect-word filter, ported (pc_tools.rs) ──────────────────────

VERBS = (
    "add", "append", "apply", "approve", "archive", "assign", "block", "book", "buy", "call",
    "cancel", "change", "clear", "close", "comment", "commit", "compose", "create", "delete",
    "deploy", "disable", "dismiss", "edit", "enable", "erase", "execute", "forward", "install",
    "invite", "label", "launch", "lock", "make", "mark", "merge", "modify", "move", "mute",
    "order", "overwrite", "pay", "play", "post", "publish", "purchase", "purge", "push", "put",
    "reboot", "record", "remove", "rename", "reply", "reschedule", "reset", "restart",
    "restore", "run", "save", "schedule", "send", "set", "share", "shutdown", "sign", "snooze",
    "star", "start", "stop", "submit", "subscribe", "switch", "toggle", "transfer", "trash",
    "trigger", "turn", "unarchive", "uninstall", "unlock", "unmute", "unstar", "unsubscribe",
    "update", "upload", "upsert", "write",
)
ALWAYS = (
    "send", "delete", "remove", "trash", "erase", "purge", "pay", "payment", "purchase", "buy",
    "transfer", "post", "publish", "create", "insert", "update", "upsert", "edit", "modify",
    "write", "overwrite", "upload", "execute", "install", "uninstall", "forward", "reply",
    "unsubscribe", "submit",
)
CONNECTIVES = ("and", "then", "also", "or", "to", "will", "can", "could", "may", "might",
               "would", "should")


def _verb_form(word: str, words) -> "str | None":
    w = word.lower()
    for v in words:
        if (w == v or (w.endswith("ing") and w[:-3] == v) or (w.endswith("es") and w[:-2] == v)
                or (w.endswith("s") and w[:-1] == v)
                or (w.endswith("ing") and v.endswith("e") and w[:-3] == v[:-1])
                or (w.endswith("ies") and v.endswith("y") and w[:-3] == v[:-1])):
            return v
    return None


def _words(s: str) -> "list[str]":
    return [w for w in re.split(r"[^A-Za-z0-9']+", s) if w]


def effect_word(name: str, description: str) -> "str | None":
    """The word that makes the phone refuse a tool as an effect, if there is one."""
    action = name.split(".", 1)[1] if "." in name else name
    tokens = [t for t in action.split("_") if t]
    if tokens and tokens[0] in VERBS:
        return tokens[0]
    for t in tokens:
        if t in ALWAYS:
            return t
    for sentence in re.split(r"[.!?;:\n—()]", description):
        ws = _words(sentence)
        if ws:
            hit = _verb_form(ws[0], VERBS)
            if hit:
                return hit
        for a, b in zip(ws, ws[1:]):
            if a.lower() in CONNECTIVES:
                hit = _verb_form(b, ALWAYS)
                if hit:
                    return hit
    return None


# ── Canonical JSON, digest, signing ───────────────────────────────────────────

def canonical(value) -> bytes:
    """The envelope digest's canonical JSON (docs/PC-TOOLS.md): keys sorted, no spaces,
    non-ASCII as is. Integers only — a float is refused rather than digested
    differently from the phone."""
    def check(v):
        if isinstance(v, float):
            raise ValueError("floats aren't allowed in a signed listing")
        if isinstance(v, dict):
            for item in v.values():
                check(item)
        elif isinstance(v, list):
            for item in v:
                check(item)
    check(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def digest(listing: dict) -> str:
    unsigned = {k: v for k, v in listing.items() if k != "signature"}
    return _b64u(hashlib.sha256(canonical(unsigned)).digest())


def material(host_id: str, listing_id: str, revision: int, dig: str) -> bytes:
    return (f"aura-envelope-v1\nhost\n{host_id}\n{listing_id}\n{int(revision)}\n"
            f"{SIGNED_TYPE}\n\n{dig}").encode("utf-8")


# signer(listing_id, revision, unsigned_listing) -> base64url DER signature, by the host
# key. main.py wires it to the device registry; tests to a throwaway key.
_signer: "Callable[[str, int, dict], str] | None" = None
_host_id = ""


def configure(host_id: str, signer) -> None:
    global _host_id, _signer
    _host_id, _signer = str(host_id or ""), signer


def registry_signer(registry) -> "Callable[[str, int, dict], str]":
    """Sign with the pinned host key through the host envelope's own material."""
    def sign(listing_id: str, revision: int, unsigned: dict) -> str:
        return registry.sign_host_envelope(connection_nonce=listing_id, counter=int(revision),
                                           message_type=SIGNED_TYPE, task_id="",
                                           data=unsigned)["signature"]
    return sign


# ── Tools ─────────────────────────────────────────────────────────────────────

class ToolFailure(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Tool:
    entry: dict                                  # the listing entry
    run: Callable[[dict], Awaitable[str]]        # the arguments → text; ToolFailure


def _string(description: str, lo: int = 0, hi: int = 2000, enum=None) -> dict:
    out = {"type": "string", "description": description}
    if lo:
        out["minLength"] = lo
    out["maxLength"] = hi
    if enum:
        out["enum"] = list(enum)
    return out


def _integer(description: str, lo: int, hi: int) -> dict:
    return {"type": "integer", "description": description, "minimum": lo, "maximum": hi}


def _entry(name: str, label: str, description: str, props: dict, required=(),
           version: int = 1) -> dict:
    return {"name": name, "connector": name.split(".", 1)[0], "connector_label": label,
            "description": description, "read_only": True, "version": version,
            "input_schema": {"type": "object", "properties": props,
                             "required": list(required), "additionalProperties": False}}


async def _blocking(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(None, fn, *args)


def _email_tools() -> "list[Tool]":
    try:
        from actions import email_box
        if not email_box.configured():
            return []
        gmail = email_box.settings()["host"] == email_box.PROVIDERS["gmail"][0]
    except Exception:  # noqa: BLE001 — no mailbox: no tools
        return []
    conn, label = ("gmail", "Gmail") if gmail else ("email", "Email")
    words = "Gmail search words work (from: subject: newer_than:2d)" if gmail \
        else "Plain words are matched against the whole message"

    async def search(args: dict) -> str:
        res = await _blocking(email_box.search, args["query"], bool(args.get("unread_only")),
                              int(args.get("max_results") or 8))
        if not res.get("ok"):
            raise ToolFailure("connector_unavailable", str(res.get("message") or ""))
        return "\n".join(f"{i}. [id {r['id']}] {'(unread) ' if r.get('unread') else ''}"
                         f"From: {r['from']} · {r['date']} · {r['subject']}"
                         for i, r in enumerate(res.get("emails") or [], 1))

    async def read(args: dict) -> str:
        if not args["id"].isdigit():
            raise ToolFailure("bad_arguments", "The id is the number gmail.search gave.")
        res = await _blocking(email_box.read, args["id"])
        if not res.get("ok"):
            msg = str(res.get("message") or "")
            raise ToolFailure("refused" if "no email" in msg.lower() else "connector_unavailable",
                              msg)
        return str((res.get("feed_to_model") or {}).get("content") or "")

    return [
        Tool(_entry(f"{conn}.search", label,
                    f"Finds messages in the PC's signed-in {label} inbox: id, sender, date and "
                    f"subject of each match, newest first. {words}.",
                    {"query": _string("What to look for, e.g. from:rohan invoice", 1, 200),
                     "unread_only": {"type": "boolean", "description": "Only unread messages."},
                     "max_results": _integer("How many messages, 1 to 10.", 1, 10)},
                    ["query"]), search),
        Tool(_entry(f"{conn}.read", label,
                    f"The full text of one message in the PC's {label} inbox, by the id that "
                    f"{conn}.search gave; it stays unread.",
                    {"id": _string("The message id from the search.", 1, 20)}, ["id"]),
             read),
    ]


# MCP: the server's JSON Schema → the contract's subset, or None to leave the tool out.
_IGNORABLE = {"title", "default", "examples", "$schema", "format", "nullable", "$comment",
              "readOnly", "deprecated"}


def _snake(name: str) -> str:
    s = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", str(name))
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _clean_text(s, cap: int) -> str:
    s = " ".join(str(s or "").split())
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", "", s)[:cap].strip()


def _non_null(schema: dict) -> "dict | None":
    for key in ("anyOf", "oneOf"):
        if key in schema:
            branches = [b for b in schema[key] if isinstance(b, dict) and b.get("type") != "null"]
            if len(branches) != 1:
                return None
            rest = {k: v for k, v in schema.items() if k != key}
            return {**branches[0], **rest}
    t = schema.get("type")
    if isinstance(t, list):
        real = [x for x in t if x != "null"]
        if len(real) != 1:
            return None
        return {**schema, "type": real[0]}
    return schema


def _choices(enum) -> "list[str] | None":
    if not isinstance(enum, list) or not 1 <= len(enum) <= 50 \
            or not all(isinstance(e, str) and 1 <= len(e) <= 100 for e in enum) \
            or len(set(enum)) != len(enum):
        raise ValueError("enum")
    return list(enum)


def _int_bound(v) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v):
        raise ValueError("bound")
    return int(v)


def _param(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("param")
    raw = _non_null(raw)
    if raw is None:
        raise ValueError("union")
    t = raw.get("type")
    keys = set(raw) - _IGNORABLE - {"type", "description"}
    out = {"type": t}
    desc = _clean_text(raw.get("description"), 200)
    if t == "string":
        if keys - {"minLength", "maxLength", "enum"}:
            raise ValueError("string keyword")
        if "minLength" in raw:
            out["minLength"] = min(max(_int_bound(raw["minLength"]), 0), 2000)
        out["maxLength"] = min(max(_int_bound(raw.get("maxLength", 2000)), 1), 2000)
        if out.get("minLength", 0) > out["maxLength"]:
            raise ValueError("lengths")
        if "enum" in raw:
            out["enum"] = _choices(raw["enum"])
    elif t == "integer":
        if keys - {"minimum", "maximum"}:
            raise ValueError("integer keyword")
        for k in ("minimum", "maximum"):
            if k in raw:
                out[k] = _int_bound(raw[k])
        if out.get("minimum", 0) > out.get("maximum", out.get("minimum", 0)):
            raise ValueError("bounds")
    elif t == "boolean":
        if keys:
            raise ValueError("boolean keyword")
    elif t == "array":
        if keys - {"items", "maxItems", "minItems"} or raw.get("minItems", 0) not in (0, None):
            raise ValueError("array keyword")
        items = raw.get("items")
        if not isinstance(items, dict) or items.get("type") != "string" \
                or set(items) - _IGNORABLE - {"type", "maxLength", "enum", "description"}:
            raise ValueError("array items")
        item = {"type": "string",
                "maxLength": min(max(_int_bound(items.get("maxLength", 500)), 1), 500)}
        if "enum" in items:
            item["enum"] = _choices(items["enum"])
        out["items"] = item
        out["maxItems"] = min(max(_int_bound(raw.get("maxItems", 20)), 1), 50)
    else:
        raise ValueError(f"type {t}")
    if desc:
        out["description"] = desc
    return out


def mcp_schema(raw) -> "tuple[dict, dict] | None":
    """(input_schema in the subset, {our name: the server's name}) or None."""
    if not isinstance(raw, dict):
        return None
    if set(raw) - _IGNORABLE - {"type", "properties", "required", "additionalProperties",
                                "description"}:
        return None
    if raw.get("type", "object") != "object":
        return None
    props = raw.get("properties") or {}
    if not isinstance(props, dict) or len(props) > 12:
        return None
    out, names = {}, {}
    try:
        for original, spec in props.items():
            ours = _snake(original)
            if not _IDENT_RE.fullmatch(ours) or ours in out:
                return None
            out[ours] = _param(spec)
            names[ours] = str(original)
    except ValueError:
        return None
    back = {v: k for k, v in names.items()}
    required = raw.get("required") or []
    if not isinstance(required, list) or any(r not in back for r in required):
        return None
    return ({"type": "object", "properties": out, "required": [back[r] for r in required],
             "additionalProperties": False}, names)


def _label_for(server: str) -> str:
    try:
        import connectors
        name = connectors._BY_ID.get(server, {}).get("name") or ""
    except Exception:  # noqa: BLE001
        name = ""
    name = name or server.replace("-", " ").replace("_", " ").strip().capitalize()
    name = re.sub(r"[^A-Za-z0-9 .&+-]", "", name).strip()[:32]
    return name if _LABEL_RE.fullmatch(name) else "MCP"


def _mcp_tools() -> "list[Tool]":
    try:
        import mcp_client
        pairs = mcp_client.read_only_tools()
    except Exception:  # noqa: BLE001
        return []
    out = []
    for server, tool in pairs:
        conn = _snake(server)[:32].strip("_")
        action = _snake(tool.get("name"))[:48].strip("_")
        name = f"{conn}.{action}"
        if not _NAME_RE.fullmatch(name):
            continue
        mapped = mcp_schema(tool.get("input_schema"))
        if mapped is None:
            continue
        schema, names = mapped
        label = _label_for(server)
        desc = _clean_text(tool.get("description"), 400) or \
            f"Results of {tool.get('name')} on the PC's {label} MCP server."
        entry = {"name": name, "connector": conn, "connector_label": label,
                 "description": desc, "read_only": True, "version": 1,
                 "input_schema": schema}

        async def run(args: dict, _srv=server, _tool=str(tool.get("name")), _names=names,
                      _label=label) -> str:
            import mcp_client
            try:
                ok, text = await mcp_client.call_read_only(
                    _srv, _tool, {_names[k]: v for k, v in args.items()})
            except LookupError:
                raise ToolFailure("connector_unavailable",
                                  f"{_label} isn't connected on the PC right now.") from None
            if not ok:
                raise ToolFailure("internal", text or f"{_label} reported an error.")
            return text
        out.append(Tool(entry, run))
    return out


def _files_tools() -> "list[Tool]":
    try:
        import device_link
        if not device_link.readable_folders():
            return []
    except Exception:  # noqa: BLE001
        return []

    async def run(args: dict) -> str:
        import device_link
        return await _blocking(device_link.recent_files_text, args.get("query") or "",
                               int(args.get("since_hours") or 24),
                               int(args.get("max_results") or 10))
    return [Tool(_entry(
        "files.recent", "Files",
        "Lists the newest files in the PC's Downloads, Desktop and Documents folders that "
        "JARVIS is allowed to read, one per line: name, kind, size, folder, when it was last "
        "modified, and a file id the phone can fetch it by.",
        {"query": _string("Words the file name must contain.", 1, 100),
         "since_hours": _integer("Only files from the last this many hours, 1 to 168 "
                                 "(default 24).", 1, 168),
         "max_results": _integer("How many files, 1 to 20 (default 10).", 1, 20)}), run)]


# Tests swap these.
PROVIDERS = [_email_tools, _mcp_tools, _files_tools]


def _usable(entry: dict) -> bool:
    return (contract_schema.valid(contract_schema.PC_TOOLS, "tools_listing", entry,
                                  "#/definitions/tool")
            and effect_word(entry["name"], entry["description"]) is None
            and entry["name"].startswith(entry["connector"] + "."))


def current_tools() -> "list[Tool]":
    tools, seen = [], set()
    for provider in PROVIDERS:
        try:
            batch = provider()
        except Exception as exc:  # noqa: BLE001 — one broken source never costs the rest
            print(f"[PC tools] a tool source failed: {exc}", flush=True)
            continue
        for tool in batch:
            name = tool.entry.get("name")
            if name in seen or not _usable(tool.entry):
                continue
            seen.add(name)
            tools.append(tool)
            if len(tools) >= MAX_TOOLS:
                return tools
    return tools


# ── The listing ───────────────────────────────────────────────────────────────

def _state_path():
    return jarvis_paths.app_data_dir() / _STATE_FILE


_state: "dict | None" = None


def _load_state() -> dict:
    global _state
    if _state is None:
        try:
            raw = json.loads(_state_path().read_text(encoding="utf-8"))
            ok = (isinstance(raw, dict) and isinstance(raw.get("revision"), int)
                  and raw["revision"] >= 1 and _ID_RE.fullmatch(str(raw.get("listing_id")))
                  and isinstance(raw.get("fingerprint"), str))
            _state = raw if ok else {}
        except Exception:  # noqa: BLE001 — none yet
            _state = {}
    return _state


def _identity(entries: "list[dict]") -> "tuple[str, int]":
    """(listing_id, revision) for this set of tools: a new revision when it changed."""
    global _state
    fp = hashlib.sha256(canonical(entries)).hexdigest()
    st = _load_state()
    if st.get("fingerprint") == fp:
        return st["listing_id"], st["revision"]
    _state = {"fingerprint": fp, "revision": int(st.get("revision") or 0) + 1,
              "listing_id": "lst_" + secrets.token_urlsafe(12)}
    try:
        p = _state_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(_state), encoding="utf-8")
    except OSError as exc:
        print(f"[PC tools] couldn't save the listing revision: {exc}", flush=True)
    return _state["listing_id"], _state["revision"]


def _now_ms() -> int:
    return int(time.time() * 1000)


def build_listing(tools: "list[Tool] | None" = None, now_ms: "int | None" = None) -> dict:
    """A freshly signed listing. Raises RuntimeError when this PC can't sign."""
    if _signer is None or not _host_id:
        raise RuntimeError("this PC has no host identity to sign with")
    tools = current_tools() if tools is None else tools
    entries = [t.entry for t in tools]
    listing_id, revision = _identity(entries)
    listing = {"contract_version": CONTRACT, "host_id": _host_id, "listing_id": listing_id,
               "revision": revision, "issued_at_ms": int(_now_ms() if now_ms is None else now_ms),
               "tools": entries}
    canonical(listing)                       # integers only, before it's signed
    listing["signature"] = {"alg": "aura-envelope-v1",
                            "value": _signer(listing_id, revision, dict(listing))}
    return listing


async def handle_list(data, reply: Reply) -> None:
    """``tools.list`` → one ``tools.listing`` with the same request_id."""
    if not contract_schema.valid(contract_schema.PC_TOOLS, "tools_list", data):
        return
    try:
        listing = await _blocking(build_listing)
    except Exception as exc:  # noqa: BLE001 — no answer; the phone says so in 10 s
        print(f"[PC tools] no listing: {exc}", flush=True)
        return
    await reply("tools.listing", {"contract_version": CONTRACT,
                                  "request_id": data["request_id"], "listing": listing})


# ── Calls ─────────────────────────────────────────────────────────────────────

def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def cap_text(text: str, cap: int = TEXT_CAP) -> "tuple[str, bool]":
    """At most ``cap`` UTF-16 units, cut by whole lines (an item each)."""
    text = str(text or "")
    if utf16_len(text) <= cap:
        return text, False
    kept, used = [], 0
    for line in text.split("\n"):
        n = utf16_len(line) + (1 if kept else 0)
        if used + n > cap:
            break
        kept.append(line)
        used += n
    if not kept:                             # one item longer than the cap: cut it
        out = text.encode("utf-16-le")[:cap * 2].decode("utf-16-le", "ignore")
        return out, True
    return "\n".join(kept), True


_seen: "dict[tuple[str, str], tuple[float, asyncio.Future]]" = {}
_in_flight = 0


def _source(tool_name: str, tools: "list[Tool]") -> dict:
    for t in tools:
        if t.entry["name"] == tool_name:
            return {"connector": t.entry["connector"], "connector_label": t.entry["connector_label"]}
    conn = tool_name.split(".", 1)[0]
    return {"connector": conn, "connector_label": conn[:32].capitalize() or "PC"}


def _failed(code: str, message: str) -> dict:
    return {"status": "failed", "error": {"code": code, "message": _clean_text(message, _ERROR_MAX)}}


async def _run(data: dict, tools: "list[Tool]") -> dict:
    """The status and content/error part of the result."""
    global _in_flight
    listing_id, revision = _identity([t.entry for t in tools])
    if data["listing_id"] != listing_id or data["revision"] != revision:
        return _failed("stale_listing", "The PC's tools changed; fetch the listing again.")
    tool = next((t for t in tools if t.entry["name"] == data["tool"]), None)
    if tool is None:
        return _failed("refused", "The PC doesn't lend that tool.")
    if data["tool_version"] != tool.entry["version"]:
        return _failed("stale_listing", "That tool changed on the PC; fetch the listing again.")
    if not contract_schema.check_value(tool.entry["input_schema"], data["arguments"]):
        return _failed("bad_arguments", "Those arguments don't fit the tool's schema.")
    if _in_flight >= MAX_IN_FLIGHT:
        return _failed("rate_limited", "The PC is busy with other calls; try again shortly.")
    _in_flight += 1
    try:
        text = await asyncio.wait_for(tool.run(dict(data["arguments"])),
                                      data["timeout_ms"] / 1000)
    except asyncio.TimeoutError:
        return _failed("timeout", f"{tool.entry['connector_label']} didn't answer within "
                                  f"{data['timeout_ms'] // 1000} s.")
    except ToolFailure as exc:
        return _failed(exc.code, exc.message)
    except Exception as exc:  # noqa: BLE001
        print(f"[PC tools] {data['tool']} failed: {type(exc).__name__}", flush=True)
        return _failed("internal", "The tool failed on the PC.")
    finally:
        _in_flight -= 1
    text, cut = cap_text(text)
    return {"status": "ok", "content": {"text": text, "truncated": cut}}


def _prune(now: float) -> None:
    for key in [k for k, (t, _f) in _seen.items() if now - t > DEDUPE_S]:
        _seen.pop(key, None)


async def handle_call(device_id: str, data, reply: Reply) -> None:
    """``tools.call`` → one ``tools.result``, deduplicated by idempotency_key."""
    if not isinstance(data, dict):
        return
    call_id, key, name = data.get("call_id"), data.get("idempotency_key"), data.get("tool")
    if not (isinstance(call_id, str) and _ID_RE.fullmatch(call_id) and isinstance(key, str)
            and _ID_RE.fullmatch(key) and isinstance(name, str) and _NAME_RE.fullmatch(name)):
        return                                 # nothing to answer to
    tools = await _blocking(current_tools)

    def answer(part: dict) -> dict:
        return {"contract_version": CONTRACT, "call_id": call_id, "idempotency_key": key,
                "tool": name, "trust": "untrusted", "source": _source(name, tools),
                "completed_at_ms": _now_ms(), **part}

    if not contract_schema.valid(contract_schema.PC_TOOLS, "tool_call", data):
        await reply("tools.result", answer(_failed("bad_arguments",
                                                   "That call doesn't fit the contract.")))
        return
    now = time.monotonic()
    _prune(now)
    slot = (device_id, key)
    if slot in _seen:                          # a repeat: the first call's answer
        fut = _seen[slot][1]
        await asyncio.wait([fut])
        part = fut.result() if not fut.cancelled() else \
            _failed("internal", "The first attempt of this call was stopped on the PC.")
    else:
        fut = asyncio.get_running_loop().create_future()
        _seen[slot] = (now, fut)
        try:
            part = await _run(data, tools)
        except asyncio.CancelledError:
            _seen.pop(slot, None)
            fut.cancel()
            raise
        except Exception:  # noqa: BLE001
            part = _failed("internal", "The call failed on the PC.")
        fut.set_result(part)
    print(f"[PC tools] {name}: {part['status']}", flush=True)
    await reply("tools.result", answer(part))


def reset_for_tests() -> None:
    global _state, _in_flight
    _state = None
    _in_flight = 0
    _seen.clear()
