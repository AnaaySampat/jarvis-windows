"""Windows side of taught tasks (taught_tasks.py): record clicks with a low-level mouse
hook and UI Automation, and replay them through UI Automation.

The hook callback only queues the point and returns: Windows silently drops a
low-level hook that is slow, and a UIA call inside it can deadlock. A worker thread
resolves each click to its control. Injected clicks (JARVIS's own replays and the
autopilot) and clicks outside the recorded app are ignored. No keyboard hook: a field
the user typed into is noticed by its value changing (compared as a hash, never kept)
and becomes a parameter. Windows-only; imported lazily.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import queue
import subprocess
import threading
import time
from ctypes import wintypes

# Controls a click is aimed at. A click on a label inside a button walks up to it.
ACTIONABLE = {
    "ButtonControl", "MenuItemControl", "EditControl", "ListItemControl", "TabItemControl",
    "HyperlinkControl", "CheckBoxControl", "TreeItemControl", "ComboBoxControl",
    "SplitButtonControl", "RadioButtonControl", "DocumentControl", "DataItemControl",
}
_TEXT = {"EditControl", "DocumentControl", "ComboBoxControl"}
MAX_EVENTS = 40
MAX_S = 300           # a forgotten recording stops listening by itself
MAX_NODES = 600
SETTLE_S = 1.0

_PER_MONITOR_V2 = -4
WH_MOUSE_LL, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_QUIT, LLMHF_INJECTED = 14, 0x0200, 0x0201, 0x0012, 0x1


class _MSLL(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


def _uia():
    import uiautomation as auto   # sets per-monitor DPI awareness for the process
    try:
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_V2))
    except (AttributeError, OSError):
        pass
    return auto


def _anchor(c) -> dict:
    return {"automation_id": c.AutomationId or "", "name": (c.Name or "").strip()[:200],
            "control_type": c.ControlTypeName or ""}


def _exe_of(pid: int) -> str:
    import psutil
    try:
        return psutil.Process(pid).exe()
    except Exception:  # noqa: BLE001 — gone, or not ours to read
        return ""


def _windows(auto, pids: "set[int]") -> list:
    return [w for w in auto.GetRootControl().GetChildren() if w.ProcessId in pids]


def _walk(auto, pids: "set[int]"):
    n = 0
    for w in _windows(auto, pids):
        for c, _depth in auto.WalkControl(w, includeTop=True, maxDepth=30):
            n += 1
            if n > MAX_NODES:
                return
            yield c


def _anchors(auto, pids: "set[int]") -> list:
    return [_anchor(c) for c in _walk(auto, pids)
            if c.AutomationId or (c.Name or "").strip()]


def app_windows() -> list:
    """Visible top-level windows the user can record in: [{hwnd, title, exe, pid}]."""
    auto = _uia()
    me = {os.getpid(), os.getppid()}
    out = []
    with auto.UIAutomationInitializerInThread():
        for w in auto.GetRootControl().GetChildren():
            if w.ProcessId in me or not w.Name or w.IsOffscreen:
                continue
            exe = _exe_of(w.ProcessId)
            if exe and "jarvis" not in os.path.basename(exe).lower():
                out.append({"hwnd": w.NativeWindowHandle, "title": w.Name[:80],
                            "exe": os.path.basename(exe), "pid": w.ProcessId})
    return out


class Recorder:
    """One recording of one app's windows, started from the HUD."""

    def __init__(self, hwnd: int, accept_injected: bool = False):
        # accept_injected: only for a scripted smoke test; real recordings ignore
        # synthetic clicks so a replay or the autopilot never records itself.
        self._injected_ok = accept_injected
        self.auto = _uia()
        with self.auto.UIAutomationInitializerInThread():
            win = self.auto.ControlFromHandle(hwnd)
            if not win:
                raise ValueError("That window has closed.")
            self.pid = win.ProcessId
            win.SetActive()
        self.exe_path = _exe_of(self.pid)
        self.exe = os.path.basename(self.exe_path)
        self.label = os.path.splitext(self.exe)[0].capitalize()
        self.events: list = []
        self.start: list = []
        self.truncated = False
        self._q: "queue.Queue" = queue.Queue()
        self._done = threading.Event()
        self._hook_tid = 0
        self._edit = None          # (control, value hash) of the field last clicked
        # The control under the resting cursor, resolved BEFORE the click: a menu that
        # opens on mouse-down covers the point with its overlay before UIA can look.
        self._hover_pt: "tuple | None" = None
        self._hover: "tuple | None" = None   # (point, control)
        self._hook_thread = threading.Thread(target=self._hook_loop, daemon=True)
        self._worker = threading.Thread(target=self._work, daemon=True)
        self._worker.start()
        self._hook_thread.start()

    # ── hook thread: queue the point, nothing else ────────────────────────────
    def _hook_loop(self) -> None:
        user32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.windll.kernel32
        proto = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = ctypes.c_ssize_t
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proto, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK

        def on_mouse(code, wparam, lparam):
            if code == 0 and wparam in (WM_LBUTTONDOWN, WM_MOUSEMOVE):
                info = ctypes.cast(lparam, ctypes.POINTER(_MSLL)).contents
                if self._injected_ok or not info.flags & LLMHF_INJECTED:
                    if wparam == WM_MOUSEMOVE:
                        self._hover_pt = (info.pt.x, info.pt.y)
                    else:
                        self._q.put((info.pt.x, info.pt.y))
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._proc = proto(on_mouse)   # keep a reference: a collected callback crashes
        self._hook_tid = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, None, 0)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(hook)

    # ── worker: resolve clicks, note typed fields, snapshot settled screens ────
    def _work(self) -> None:
        auto = _uia()
        with auto.UIAutomationInitializerInThread():
            self.start = _anchors(auto, {self.pid})
            began = time.monotonic()
            while not self._done.is_set():
                if time.monotonic() - began > MAX_S:
                    self.truncated = True
                    ctypes.windll.user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
                    break
                try:
                    x, y = self._q.get(timeout=0.08)
                except queue.Empty:
                    self._hover_tick(auto)
                    continue
                self._click(auto, x, y)

    def _hover_tick(self, auto) -> None:
        pt = self._hover_pt
        if not pt or (self._hover and self._hover[0] == pt) or self._q.qsize():
            return
        c = auto.ControlFromPoint(*pt)
        # A click that landed while looking may already have changed the screen.
        self._hover = None if self._q.qsize() else (pt, c)

    def _click(self, auto, x: int, y: int) -> None:
        h = self._hover
        if h and abs(h[0][0] - x) <= 3 and abs(h[0][1] - y) <= 3:
            c = h[1]
        else:   # clicked without resting first: look now, and hope it hasn't changed
            c = auto.ControlFromPoint(x, y)
        self._hover = None
        if not c or c.ProcessId != self.pid:
            return
        self._typed(auto)
        target = c
        for _ in range(4):                   # a label inside a button → the button
            if target.ControlTypeName in ACTIONABLE and (target.AutomationId or target.Name):
                break
            parent = target.GetParentControl()
            if not parent or parent.ProcessId != self.pid:
                target = c
                break
            target = parent
        a = _anchor(target)
        a["password"] = bool(getattr(target, "IsPassword", False))
        prev = self.events[-1]["after"] if self.events else self.start
        if prev is not None:
            from taught_tasks import key
            n = sum(1 for p in prev if key(p) == key(a))
            if n > 1:
                a["count"] = n
        self._add({"kind": "click", "target": a, "after": None})
        if target.ControlTypeName in _TEXT and not a["password"]:
            self._edit = (target, self._value_hash(target))
        self._settle(auto)

    def _value_hash(self, c) -> "str | None":
        try:
            return hashlib.sha256(c.GetValuePattern().Value.encode()).hexdigest()
        except Exception:  # noqa: BLE001 — no ValuePattern
            return None

    def _typed(self, auto) -> None:
        """The field clicked last: typed into since? Then it's a set_text step."""
        if not self._edit:
            return
        c, was = self._edit
        self._edit = None
        if was is None or self._value_hash(c) in (None, was):
            return
        a = _anchor(c)
        a["password"] = False
        # Typing doesn't change which controls exist, and a fresh snapshot now would
        # race the click that ended it: the screen is the one before it.
        prev = self.events[-1]["after"] if self.events else self.start
        self._add({"kind": "set_text", "target": a, "after": prev})

    def _add(self, ev: dict) -> None:
        if len(self.events) >= MAX_EVENTS:
            self.truncated = True
            return
        self.events.append(ev)

    def _settle(self, auto) -> None:
        """Snapshot the screen once the step's effect has landed, unless the user's
        next click comes first (that snapshot would mix two steps)."""
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end and not self._q.qsize() and not self._done.is_set():
            time.sleep(0.05)
            self._hover_tick(auto)
        if self._q.qsize() or self._done.is_set() or not self.events:
            return
        snap = _anchors(auto, {self.pid})
        if not self._q.qsize():
            self.events[-1]["after"] = snap

    def finish(self) -> dict:
        """Stop and hand over the recording (anchors only)."""
        self._stop()
        auto = _uia()
        with auto.UIAutomationInitializerInThread():
            while not self._q.empty():
                x, y = self._q.get_nowait()
                self._click(auto, x, y)
            self._typed(auto)
            if self.events:
                self.events[-1]["after"] = _anchors(auto, {self.pid})
        return {"exe": self.exe, "exe_path": self.exe_path, "app_label": self.label,
                "start": self.start, "events": self.events, "truncated": self.truncated}

    def cancel(self) -> None:
        self._stop()

    def _stop(self) -> None:
        self._done.set()
        if self._hook_tid:
            ctypes.windll.user32.PostThreadMessageW(self._hook_tid, WM_QUIT, 0, 0)
        self._hook_thread.join(2)
        self._worker.join(5)


class UiaScreen:
    """taught_tasks.replay's `ui`: one app's windows, found by its exe name."""

    def __init__(self):
        self.auto = _uia()
        self.exe = ""
        self._com = None

    # Elements found here are COM objects: use them only inside this block.
    def __enter__(self):
        self._com = self.auto.UIAutomationInitializerInThread()
        self._com.__enter__()
        return self

    def __exit__(self, *exc):
        self._com.__exit__(*exc)

    def _pids(self) -> "set[int]":
        import psutil
        return {p.pid for p in psutil.process_iter(["name"])
                if (p.info["name"] or "").lower() == self.exe.lower()}

    def open_app(self, app: dict) -> bool:
        self.exe = app.get("exe") or ""
        wins = _windows(self.auto, self._pids())
        if not wins and app.get("exe_path") and os.path.isfile(app["exe_path"]):
            subprocess.Popen([app["exe_path"]], close_fds=True)
            end = time.monotonic() + 10
            while not wins and time.monotonic() < end:
                time.sleep(0.4)
                wins = _windows(self.auto, self._pids())
        if wins:
            wins[0].SetActive()
        return bool(wins)

    def find(self, a: dict) -> list:
        from taught_tasks import key
        want = key(a)
        return [c for c in _walk(self.auto, self._pids()) if key(_anchor(c)) == want]

    def click(self, c) -> None:
        c.Click(simulateMove=False, waitTime=0.1)

    def set_value(self, c, text: str) -> None:
        c.GetValuePattern().SetValue(text)

    def value(self, c) -> "str | None":
        try:
            return c.GetValuePattern().Value
        except Exception:  # noqa: BLE001
            return None

    def anchors(self) -> list:
        return _anchors(self.auto, self._pids())
