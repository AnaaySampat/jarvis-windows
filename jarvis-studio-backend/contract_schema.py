"""The vendored cross-device contracts (``contracts/pc-tools-v1``, ``contracts/devices-v1``)
at run time: their pinned bundles, and a small JSON Schema (draft-07) checker for the
messages the phone sends and the ones this PC answers with.

The ``jsonschema`` package is only a test dependency (CI installs it; the app doesn't
ship it), so the backend checks messages with this module instead. It knows exactly the
keywords the two bundles use and **refuses** a schema with any other keyword, so a
newer contract that adds one fails closed (every message invalid) rather than letting a
constraint it doesn't understand through. ``test_device_link`` checks it agrees with
``jsonschema`` on every golden fixture of all three contracts.

The bundles are read from the repo's ``contracts/`` folder, or from the PyInstaller
bundle (``jarvis-backend.spec`` adds both folders), and their SHA-256 pins are checked
once: a bundle that doesn't match its manifest is not used.
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import sys
from pathlib import Path

PC_TOOLS = "pc-tools-v1"
DEVICES = "devices-v1"


class ContractError(Exception):
    pass


def contract_dir(name: str) -> Path:
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "contracts" / name)
    candidates.append(Path(__file__).resolve().parent.parent / "contracts" / name)
    for c in candidates:
        if (c / "bundle.json").is_file():
            return c
    return candidates[-1]


@functools.lru_cache(maxsize=None)
def bundle(name: str) -> dict:
    """The contract's bundle.json, after checking every file against manifest.json."""
    base = contract_dir(name)
    try:
        manifest = json.loads((base / "manifest.json").read_text(encoding="utf-8"))
        loaded = json.loads((base / "bundle.json").read_text(encoding="utf-8"))
        for file, digest in manifest["sha256"].items():
            if hashlib.sha256((base / file).read_bytes()).hexdigest() != digest:
                raise ContractError(f"{name}/{file} differs from its pin")
    except (OSError, ValueError, KeyError) as exc:
        raise ContractError(f"{name} can't be read ({exc})") from exc
    if manifest.get("version") != loaded.get("version"):
        raise ContractError(f"{name}: the bundle's version differs from its pin")
    return loaded


def valid(name: str, schema: str, value, pointer: str = "") -> bool:
    """Is ``value`` valid against the bundle's schema ``schema`` (or, with ``pointer``
    such as ``#/definitions/tool``, against that part of it)?"""
    try:
        root = bundle(name)["schemas"][schema]
    except (ContractError, KeyError):
        return False
    node = _resolve(root, pointer) if pointer else root
    try:
        return _check(node, value, root)
    except ContractError:
        return False


def check_value(schema: dict, value) -> bool:
    """``value`` against a standalone schema (a listed tool's ``input_schema``)."""
    try:
        return _check(schema, value, schema)
    except ContractError:
        return False


# ── The checker ──────────────────────────────────────────────────────────────

_KNOWN = {
    "$schema", "$ref", "definitions", "type", "const", "enum", "pattern", "minLength",
    "maxLength", "minimum", "maximum", "required", "properties", "additionalProperties",
    "propertyNames", "maxProperties", "items", "maxItems", "minItems", "uniqueItems",
    "oneOf", "anyOf", "not", "description",
}


def _resolve(root: dict, ref: str) -> dict:
    if not ref.startswith("#"):
        raise ContractError(f"remote $ref {ref}")
    node = root
    for part in [p for p in ref[1:].split("/") if p]:
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            raise ContractError(f"bad $ref {ref}")
        node = node[part]
    return node


def _is_type(value, t: str) -> bool:
    if t == "null":
        return value is None
    if t == "boolean":
        return isinstance(value, bool)
    if t == "string":
        return isinstance(value, str)
    if t == "object":
        return isinstance(value, dict)
    if t == "array":
        return isinstance(value, list)
    if isinstance(value, bool):
        return False
    if t == "integer":
        return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)
                                          and value.is_integer())
    if t == "number":
        return isinstance(value, (int, float)) and not (isinstance(value, float)
                                                        and not math.isfinite(value))
    raise ContractError(f"unknown type {t}")


def _json_eq(a, b) -> bool:
    """JSON equality: 1 == 1.0, but true is not 1."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_json_eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_json_eq(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


@functools.lru_cache(maxsize=256)
def _regex(pattern: str) -> "re.Pattern":
    # ECMA-262 `$` (no m flag) is the very end; Python's also matches before a final
    # newline, which would let "id\n" through ^[A-Za-z0-9_-]+$.
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + r"\Z"
    return re.compile(pattern)


def _check(schema, value, root) -> bool:
    if schema is True:
        return True
    if schema is False:
        return False
    if not isinstance(schema, dict):
        raise ContractError("a schema isn't an object")
    unknown = set(schema) - _KNOWN
    if unknown:
        raise ContractError(f"unsupported keyword(s) {sorted(unknown)}")
    if "$ref" in schema:
        return _check(_resolve(root, schema["$ref"]), value, root)
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        if not any(_is_type(value, x) for x in types):
            return False
    if "const" in schema and not _json_eq(value, schema["const"]):
        return False
    if "enum" in schema and not any(_json_eq(value, e) for e in schema["enum"]):
        return False
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            return False
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            return False
        if "pattern" in schema and not _regex(schema["pattern"]).search(value):
            return False
    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            return False
        if "maximum" in schema and value > schema["maximum"]:
            return False
    if isinstance(value, dict):
        for key in schema.get("required", ()):
            if key not in value:
                return False
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            return False
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        names = schema.get("propertyNames")
        for key, item in value.items():
            if names is not None and not _check(names, key, root):
                return False
            if key in props:
                if not _check(props[key], item, root):
                    return False
            elif not _check(extra, item, root):
                return False
    if isinstance(value, list):
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            return False
        if "minItems" in schema and len(value) < schema["minItems"]:
            return False
        if schema.get("uniqueItems"):
            for i, a in enumerate(value):
                if any(_json_eq(a, b) for b in value[i + 1:]):
                    return False
        if "items" in schema and not all(_check(schema["items"], x, root) for x in value):
            return False
    if "anyOf" in schema and not any(_check(s, value, root) for s in schema["anyOf"]):
        return False
    if "oneOf" in schema and sum(1 for s in schema["oneOf"] if _check(s, value, root)) != 1:
        return False
    if "not" in schema and _check(schema["not"], value, root):
        return False
    return True
