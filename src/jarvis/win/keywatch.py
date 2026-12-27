"""Watches the keyboard in a process of its own. Windows makes every key press wait for whoever watches the keyboard, so the
watcher must not share a process with slow work: while the voice models load, typing would lag everywhere, and a key can
stay down.

The small process (`python -m jarvis.win.keywatch CODES`) reports only the keys it was asked for, over a pipe to the app that
started it. It never learns to do anything else: no other key is passed on, nothing is stored or logged, and no key is
changed or kept from Windows. It ends when the app does."""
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


# --- the small process ---------------------------------------------------------------------------------
def watch(wanted: frozenset[int]) -> None:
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

    @proc
    def hook(code, msg, at):
        if code == 0:
            k = ctypes.cast(at, ctypes.POINTER(Key)).contents
            if k.vk in wanted:
                events.put((k.vk, msg in (0x0100, 0x0104), k.time))       # WM_KEYDOWN, WM_SYSKEYDOWN
        return u32.CallNextHookEx(None, code, msg, at)

    def tell() -> None:
        out = sys.stdout.buffer
        try:
            out.write(READY + b"\n")
            out.flush()
            while True:
                vk, down, at = events.get()
                out.write(b"%c %d %d\n" % (b"d" if down else b"u", vk, at))
                out.flush()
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
def spawn(wanted: Iterable[int]) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-m", "jarvis.win.keywatch", ",".join(map(str, sorted(wanted)))],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def ticks() -> int:
    """Windows' own clock for key events: milliseconds since it started, in 32 bits."""
    import ctypes
    return ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF


class Watcher:
    """start() / stop(). on_key(code, down, age in seconds) and on_lost() run on one thread, in order. A watcher that ends is
    started again; after TRIES failures in a row on_gone() says the shortcuts are dead."""
    TRIES = 5
    HEALTHY_S = 600.0                  # one that ran this long starts the count again

    def __init__(self, wanted: Iterable[int], on_key: Callable[[int, bool, float], None],
                 on_lost: Callable[[], None] = lambda: None, on_gone: Callable[[], None] = lambda: None,
                 spawn: Callable = spawn, sleep=time.sleep, clock=time.monotonic, ticks: Callable[[], int] = ticks):
        self.wanted, self.on_key, self.on_lost, self.on_gone = frozenset(wanted), on_key, on_lost, on_gone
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
                    self.child = child = self.spawn(self.wanted)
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
            self.on_key(int(vk), kind == b"d", 0.0 if age > 1e6 else age)     # a clock tick apart: not in the future
        except Exception:  # noqa: BLE001  the next key must still arrive
            log.exception("key callback failed")

    def stop(self) -> None:
        with self.lock:
            self.stopped = True
            if self.child is not None:
                self.child.stdin.close()


if __name__ == "__main__":
    watch(frozenset(int(c) for c in sys.argv[1].split(",")))
