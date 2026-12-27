"""Watches the keyboard in a process of its own. Windows makes every key press wait for whoever watches the keyboard, so the
watcher must not share a process with slow work: while the voice models load, typing would lag everywhere, and a key can
stay down.

The small process (`python -m jarvis.win.keywatch CODES ...`) reports only the keys it was asked for, over a pipe to the app
that started it. Nothing is stored or logged. It ends when the app does. Two extras, both only for voice control:
- others: that some other key went down or up, never which one. Holding Ctrl to copy is not a command, and typing stops one;
- take: the Copilot key, when you chose it as the command key, is kept from Windows, which would open Copilot."""
from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable

log = logging.getLogger("desk.keywatch")
READY = b"ready"
OTHER = 0                          # "some key you did not ask about"
INJECTED = 0x10                    # pressed by a program, not by a hand


# --- the small process ---------------------------------------------------------------------------------
def watch(wanted: frozenset[int], others: bool = False, take: int = 0) -> None:
    import ctypes
    from ctypes import wintypes
    u32, k32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("kernel32")

    class Key(ctypes.Structure):
        _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]
    proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    u32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc, wintypes.HINSTANCE, wintypes.DWORD]
    u32.SetWindowsHookExW.restype = ctypes.c_void_p
    u32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    u32.CallNextHookEx.restype = ctypes.c_ssize_t
    k32.GetCurrentThread.restype = ctypes.c_void_p
    k32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
    events: queue.SimpleQueue = queue.SimpleQueue()
    held: set[int] = set()                                 # other keys down right now, so a repeat is not a new press
    took = [False]                                         # this press of `take` was kept from Windows

    @proc
    def hook(code, msg, at):
        if code == 0:
            k = ctypes.cast(at, ctypes.POINTER(Key)).contents
            down, injected = msg in (0x0100, 0x0104), bool(k.flags & INJECTED)      # WM_KEYDOWN, WM_SYSKEYDOWN
            if k.vk in wanted:
                events.put((k.vk, down, injected, k.time, took[0]))
                if k.vk == take and not injected and (down or took[0]):   # a press Windows did see must end there too
                    took[0] = down
                    return 1
            elif others and not injected and down != (k.vk in held):
                (held.add if down else held.discard)(k.vk)
                events.put((OTHER, down, False, k.time, False))
        return u32.CallNextHookEx(None, code, msg, at)

    def tell() -> None:
        out = sys.stdout.buffer
        try:
            out.write(READY + b"\n")
            out.flush()
            while True:
                vk, down, injected, at, again = events.get()
                out.write(b"%c%c %d %d\n" % (b"d" if down else b"u", b"i" if injected else b"h", vk, at))
                out.flush()
                if vk == take and down and not injected and not again:
                    # the Copilot key also presses the Windows key, and without the rest Windows would open Start. A key that
                    # means nothing (0xFF, as PowerToys does it) prevents that
                    u32.keybd_event(0xFF, 0, 0, 0)
                    u32.keybd_event(0xFF, 0, 2, 0)
        finally:
            os._exit(0)                                    # nobody listens any more

    def with_the_app() -> None:
        """The app holds the other end of stdin: when it is gone, however it went, so are we."""
        try:
            while sys.stdin.buffer.read(1):
                pass
        finally:
            os._exit(0)
    threading.Thread(target=with_the_app, daemon=True).start()
    k32.SetThreadPriority(k32.GetCurrentThread(), 15)      # time critical: it does next to nothing
    if not u32.SetWindowsHookExW(13, hook, None, 0):       # WH_KEYBOARD_LL
        os._exit(3)
    threading.Thread(target=tell, daemon=True).start()
    msg = wintypes.MSG()
    while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:      # Windows calls the hook while this waits
        pass


# --- the app's side ------------------------------------------------------------------------------------
def spawn(wanted: Iterable[int], others: bool = False, take: int = 0) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "jarvis.win.keywatch", ",".join(map(str, sorted(wanted))),
                             str(int(others)), str(take)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def ticks() -> int:
    """Windows' own clock for key events: milliseconds since it started, in 32 bits."""
    import ctypes
    return ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF


class Watcher:
    """start() / stop(). on_key(code, down, injected, age in seconds) and on_lost() run on one thread, in order. A
    watcher that ends is started again; after TRIES failures in a row on_gone() says the shortcuts are dead."""
    TRIES = 5
    HEALTHY_S = 600.0                  # one that ran this long starts the count again

    def __init__(self, wanted: Iterable[int], on_key: Callable[[int, bool, bool, float], None],
                 on_lost: Callable[[], None] = lambda: None, on_gone: Callable[[], None] = lambda: None,
                 others: bool = False, take: int = 0, spawn: Callable = spawn, sleep=time.sleep, clock=time.monotonic,
                 ticks: Callable[[], int] = ticks):
        self.wanted, self.on_key, self.on_lost, self.on_gone = frozenset(wanted), on_key, on_lost, on_gone
        self.others, self.take = others, take
        self.spawn, self.sleep, self.clock, self.ticks = spawn, sleep, clock, ticks
        self.ready = threading.Event()
        self.child = None
        self.stopped = False
        self.lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="keys").start()

    def _run(self) -> None:
        tries = 0
        while tries < self.TRIES:
            began = self.clock()
            try:
                with self.lock:
                    if self.stopped:
                        return
                    self.child = child = self.spawn(self.wanted, self.others, self.take)
                for line in child.stdout:
                    self._event(line)
                why = child.wait()
            except OSError as e:
                why = type(e).__name__
            self.ready.clear()
            if self.stopped:
                return
            self.on_lost()                                 # a key-up may be among what was missed
            log.warning("the key watcher ended (%s)", why)
            tries = 1 if self.clock() - began >= self.HEALTHY_S else tries + 1
            if tries < self.TRIES:
                self.sleep(2 ** (tries - 1))
        log.error("the key watcher keeps ending: the shortcuts are off until the next start")
        self.on_gone()

    def _event(self, line: bytes) -> None:
        if line.strip() == READY:
            self.ready.set()
            return
        kind, vk, at = line.split()
        age = ((self.ticks() - int(at)) & 0xFFFFFFFF) / 1000
        try:
            # over 1e6: the two clocks are a tick apart, so it is new and not from the future
            self.on_key(int(vk), kind[:1] == b"d", kind[1:] == b"i", 0.0 if age > 1e6 else age)
        except Exception:  # noqa: BLE001  the next key must still arrive
            log.exception("key callback failed")

    def stop(self) -> None:
        with self.lock:
            self.stopped = True
            if self.child is not None:
                self.child.stdin.close()


if __name__ == "__main__":
    watch(frozenset(int(c) for c in sys.argv[1].split(",")), sys.argv[2:3] == ["1"], int(sys.argv[3]) if sys.argv[3:] else 0)
