"""Find, switch to and move your windows. Every change goes through the turn (turns.py) and is then checked
against what Windows reports; the receipt says only that. Pixels here are physical (the app is per-monitor DPI
aware)."""
from __future__ import annotations

import ctypes
import functools
import os
import re
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass

from ..skills.hands import ALIASES, BROWSERS, BUILTIN, norm
from .turns import Turns


@dataclass(frozen=True)
class Receipt:
    """state: done (seen to be so), unconfirmed (sent, not seen), no (nothing was done), ask (needs you)."""
    state: str
    text: str


GENERIC = re.compile(r"(?: (?:host|application|app|desktop|client))+$")
FRAME = "applicationframehost.exe"                         # Windows' own frame around Store apps: says nothing about them


@functools.lru_cache(maxsize=256)
def described(path: str) -> str:
    """What a program calls itself ("Google Chrome"): the description in its own file. Empty when it has none."""
    if not path:
        return ""
    ver = ctypes.WinDLL("version")
    if not (size := ver.GetFileVersionInfoSizeW(path, None)):
        return ""
    data, at, n = ctypes.create_string_buffer(size), ctypes.c_void_p(), wintypes.UINT()
    ask = ver.VerQueryValueW
    ask.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
    if not ver.GetFileVersionInfoW(path, 0, size, data) or \
            not ask(data, "\\VarFileInfo\\Translation", ctypes.byref(at), ctypes.byref(n)) or n.value < 4:
        return ""
    lang, page = ctypes.cast(at, ctypes.POINTER(wintypes.WORD * 2)).contents
    key = f"\\StringFileInfo\\{lang:04x}{page:04x}\\FileDescription"
    if not ask(data, key, ctypes.byref(at), ctypes.byref(n)) or not n.value:
        return ""
    return " ".join(ctypes.wstring_at(at, n.value).rstrip("\0").split())[:60]


def app_name(w: dict) -> str:
    """The app's own name, never a word from the title: that can name a page, a file or a person."""
    exe = w["exe"].lower()
    return "" if exe == FRAME else w.get("app") or exe.removesuffix(".exe").replace("-", " ").replace("_", " ").capitalize()


def names_of(w: dict) -> set[str]:
    """What you may call this window's app: its own name or the last words of it ("google chrome", "chrome"), the name of
    its program, or what the title ends with ("notes.txt - Notepad")."""
    exe = w["exe"].lower()
    own = GENERIC.sub("", norm(app_name(w))).split()
    tail = norm(re.split(r" [-\u2013\u2014] ", w["title"])[-1])
    return {*(" ".join(own[i:]) for i in range(len(own))), norm(exe.removesuffix(".exe")), tail,
            *(name for name, program in BUILTIN.items() if program == exe), "browser" if exe in BROWSERS else ""} - {""}


def match_windows(said: str, wins: list[dict]) -> list[dict]:
    """The windows you may mean, in front-to-back order. The app's name wins over a word in some title; an app plus
    title words ("code report") narrows it down."""
    want = norm(said).removeprefix("the ")
    if not want:
        return []
    alias = norm(ALIASES.get(want, ""))
    if hits := [w for w in wins if names_of(w) & {want, alias} - {""}]:
        return hits
    words = set(want.split())
    for w in wins:                                         # "code report": the app's words, then the title's
        for name in sorted(names_of(w), key=len, reverse=True):
            rest = words - set(name.split())
            if rest and set(name.split()) <= words:
                hits = [x for x in wins if name in names_of(x) and rest <= set(norm(x["title"]).split())]
                if hits:
                    return hits
    return [w for w in wins if words <= set(norm(w["title"]).split())]


def place(rect: tuple, src: tuple, dst: tuple) -> tuple[int, int, int, int]:
    """rect moved from work area src to dst: same relative position, shrunk only if it would not fit."""
    w, h = min(rect[2] - rect[0], dst[2] - dst[0]), min(rect[3] - rect[1], dst[3] - dst[1])

    def along(lo, size, s0, s1, d0, d1):
        room = max(1, (s1 - s0) - size)
        at = d0 + round(min(1.0, max(0.0, (lo - s0) / room)) * ((d1 - d0) - size))
        return min(max(at, d0), d1 - size)
    x = along(rect[0], w, src[0], src[2], dst[0], dst[2])
    y = along(rect[1], h, src[1], src[3], dst[1], dst[3])
    return x, y, x + w, y + h


def half(area: tuple, side: str) -> tuple[int, int, int, int]:
    mid = (area[0] + area[2]) // 2
    return (area[0], area[1], mid, area[3]) if side == "left" else (mid, area[1], area[2], area[3])


class Win32:
    """The Windows calls, one line each, so the logic above them is tested with a fake."""

    def __init__(self):
        self.u = ctypes.WinDLL("user32", use_last_error=True)
        self.dwm = ctypes.WinDLL("dwmapi")
        self.u.MonitorFromWindow.restype = wintypes.HMONITOR
        self.u.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self.u.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.c_void_p]
        self.u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
        self.u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.u.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        for fn in ("IsHungAppWindow", "IsZoomed", "IsIconic", "IsWindow"):
            getattr(self.u, fn).argtypes = [wintypes.HWND]
        self.u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        self.dwm.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

    def windows(self) -> list[dict]:
        """Your app windows, front to back: no tool windows, no suspended Store apps, not this app's own."""
        from ..skills import hands
        out, kind = [], ctypes.create_unicode_buffer(64)
        for w in hands.windows():
            cloaked, pid = wintypes.DWORD(), wintypes.DWORD()
            self.dwm.DwmGetWindowAttribute(w["hwnd"], 14, ctypes.byref(cloaked), 4)
            self.u.GetWindowThreadProcessId(wintypes.HWND(w["hwnd"]), ctypes.byref(pid))
            tool = self.u.GetWindowLongW(w["hwnd"], -20) & 0x80             # WS_EX_TOOLWINDOW
            if not cloaked.value and not tool and pid.value != os.getpid() and w["title"] != "Program Manager":
                self.u.GetClassNameW(w["hwnd"], kind, 64)
                out.append({**w, "app": described(hands.exe_path(pid.value)), "console": kind.value == "ConsoleWindowClass"})
        return out

    def foreground(self) -> int:
        return int(self.u.GetForegroundWindow() or 0)

    def ours(self, hwnd: int) -> bool:
        """This app's own panel, orb or strip."""
        return self._pid(hwnd) == os.getpid()

    def same_app(self, a: int, b: int) -> bool:
        """Two windows of one program: an open menu can be a window of its own, and in front (Excel)."""
        return bool(self._pid(a)) and self._pid(a) == self._pid(b)

    def _pid(self, hwnd: int) -> int:
        pid = wintypes.DWORD()
        self.u.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        return pid.value

    def bring_forward(self, hwnd: int) -> bool:
        from ..win.winutil import bring_forward
        return bring_forward(hwnd)

    def hung(self, hwnd: int) -> bool:
        return bool(self.u.IsHungAppWindow(hwnd))

    def state(self, hwnd: int) -> str:
        return "min" if self.u.IsIconic(hwnd) else "max" if self.u.IsZoomed(hwnd) else "normal"

    def show(self, hwnd: int, how: str) -> None:
        self.u.ShowWindowAsync(hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[how])

    def frame(self, hwnd: int) -> tuple:
        """The window as you see it (without the invisible resize border)."""
        r = wintypes.RECT()
        self.dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r))
        return r.left, r.top, r.right, r.bottom

    def move(self, hwnd: int, to: tuple) -> None:
        """Puts the visible frame at `to`. Asynchronous: a stuck app must not hold this one."""
        r = wintypes.RECT()
        self.u.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r))
        f = self.frame(hwnd)
        x, y = to[0] - (f[0] - r.left), to[1] - (f[1] - r.top)
        w, h = to[2] - to[0] + (r.right - r.left) - (f[2] - f[0]), to[3] - to[1] + (r.bottom - r.top) - (f[3] - f[1])
        self.u.SetWindowPos(hwnd, None, x, y, w, h, 0x4000 | 0x0010 | 0x0004)   # ASYNC | NOACTIVATE | NOZORDER

    def displays(self) -> list[tuple]:
        """Work areas (without the taskbar), left to right."""
        out = []
        PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.c_void_p, wintypes.LPARAM)
        cb = PROC(lambda m, *_: out.append(self._work(m)) or True)
        self.u.EnumDisplayMonitors(None, None, cb, 0)
        return sorted(out)

    def display_of(self, hwnd: int) -> tuple:
        return self._work(self.u.MonitorFromWindow(hwnd, 2))

    def _work(self, monitor) -> tuple:
        class Info(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("all", wintypes.RECT), ("work", wintypes.RECT), ("flags", wintypes.DWORD)]
        i = Info(size=ctypes.sizeof(Info))
        self.u.GetMonitorInfoW(monitor, ctypes.byref(i))
        return i.work.left, i.work.top, i.work.right, i.work.bottom


class Windows:
    def __init__(self, turns: Turns, api=None, sleep=time.sleep, clock: Callable[[], float] = time.monotonic):
        self.turns, self.api, self.sleep, self.clock = turns, api or Win32(), sleep, clock

    def list(self) -> list[dict]:
        return self.api.windows()

    def target(self) -> dict | None:
        """The window you are working in: the one in front, or the next one down while the assistant's panel is in front. A
        menu can be a window of its own: then its app's window. None when you are in none of them, as on the desktop."""
        wins = [w for w in self.list() if not w["min"]]
        fg = self.api.foreground()
        if here := next((w for w in wins if w["hwnd"] == fg), None):
            return here
        if self.api.ours(fg):
            return wins[0] if wins else None
        # the desktop and the taskbar belong to the same program as folder windows
        return next((w for w in wins if w["exe"].lower() != "explorer.exe" and self.api.same_app(w["hwnd"], fg)), None)

    def label(self, w: dict) -> str:
        from ..skills.hands import clean
        return clean(w["title"], 60)

    def _until(self, test: Callable[[], bool], secs: float) -> bool:
        end = self.clock() + secs
        while not test():
            if self.clock() >= end:
                return False
            self.sleep(0.02)
        return True

    def switch(self, w: dict) -> Receipt:
        if self.api.hung(w["hwnd"]):
            return Receipt("no", f"{self.label(w)} is not responding, so I left it alone.")
        self.turns.issue(self.api.bring_forward, w["hwnd"])
        if self._until(lambda: self.api.foreground() == w["hwnd"], 0.6):
            return Receipt("done", self.label(w))
        return Receipt("unconfirmed", f"I asked Windows for {self.label(w)}, but it did not come to the front.")

    def previous(self) -> dict | None:
        """The window behind the one you are in."""
        here = self.target()
        return next((w for w in self.list() if not w["min"] and here and w["hwnd"] != here["hwnd"]), None)

    def size(self, w: dict, how: str) -> Receipt:
        want = {"minimize": "min", "maximize": "max", "restore": "normal"}[how]
        self.turns.issue(self.api.show, w["hwnd"], how)
        if self._until(lambda: self.api.state(w["hwnd"]) == want, 0.8):
            return Receipt("done", {"min": "Minimized", "max": "Maximized", "normal": "Restored"}[want])
        return Receipt("unconfirmed", "The window did not change.")

    def move(self, w: dict, how: str, n: int = 1) -> Receipt:
        hwnd, here = w["hwnd"], self.api.display_of(w["hwnd"])
        if self.api.hung(hwnd):
            return Receipt("no", f"{self.label(w)} is not responding, so I left it alone.")
        back_to_max = False
        if how == "display":
            all_ = self.api.displays()
            if len(all_) < 2:
                return Receipt("no", "There is only one display.")
            if n == 0 and len(all_) > 2:
                return Receipt("no", f"There are {len(all_)} displays. Say \u201cmove this to display 2\u201d "
                                     "(1 is the leftmost).")
            if n > len(all_):
                return Receipt("no", f"There are only {len(all_)} displays.")
            dst = all_[n - 1] if n else next(d for d in all_ if d != here)
            if dst == here:
                return Receipt("done", "It is already on that display.")
            back_to_max = self.api.state(hwnd) == "max"
        if self.api.state(hwnd) != "normal":                  # a maximized window ignores a move
            self.turns.issue(self.api.show, hwnd, "restore")
            self._until(lambda: self.api.state(hwnd) == "normal", 0.8)
        to = place(self.api.frame(hwnd), here, dst) if how == "display" else half(here, how)
        self.turns.issue(self.api.move, hwnd, to)

        def there(slack=4):
            return all(abs(a - b) <= slack for a, b in zip(self.api.frame(hwnd), to, strict=True))
        if not self._until(there, 0.8):
            f = self.api.frame(hwnd)
            inside = f[0] < to[2] and f[2] > to[0] and self.api.display_of(hwnd) == (dst if how == "display" else here)
            return Receipt("unconfirmed", "It moved, but the app keeps its own size." if inside
                           else "The window did not move.")
        if back_to_max:
            self.turns.issue(self.api.show, hwnd, "maximize")
        return Receipt("done", "Moved to the other display" if how == "display" else f"Moved {how}")
