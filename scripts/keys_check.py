"""Do shortcuts arrive, and do keys stay quick, while this program is busy? Presses F24, which means nothing, for real, so run
it when you are not typing; it stops if you touch the laptop. Takes about 10 seconds.

    python scripts/keys_check.py"""
from __future__ import annotations

import ctypes
import subprocess
import sys
import threading
import time

from jarvis.win.hotkeys import Hotkeys

F24, SLOW_MS, PRESSES = 0x87, 50, 100


class Last(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint), ("at", ctypes.c_uint)]


def idle_s() -> float:
    last = Last(ctypes.sizeof(Last), 0)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last))
    return ((ctypes.windll.kernel32.GetTickCount() - last.at) & 0xFFFFFFFF) / 1000


def presser() -> int:
    """In a process of its own: the busy one could not keep time. Prints count, median and slowest in ms, stuck."""
    u32, took, stuck, last = ctypes.windll.user32, [], 0, time.perf_counter()
    ctypes.windll.winmm.timeBeginPeriod(1)
    try:
        for _ in range(PRESSES):
            if took and idle_s() < time.perf_counter() - last - 0.3:
                print("stopped")
                return 3
            for up in (0, 2):
                t = time.perf_counter()
                u32.keybd_event(F24, 0, up, 0)
                while bool(u32.GetAsyncKeyState(F24) & 0x8000) != (up == 0) and time.perf_counter() - t < 1:
                    time.sleep(0.0005)
                last = time.perf_counter()
                took.append((last - t) * 1000)
            stuck += bool(u32.GetAsyncKeyState(F24) & 0x8000)
            time.sleep(0.05)
    finally:
        u32.keybd_event(F24, 0, 2, 0)
    took.sort()
    print(len(took), f"{took[len(took) // 2]:.1f} {took[-1]:.1f}", stuck)
    return 0


def main() -> int:
    if "--press" in sys.argv:
        return presser()
    if idle_s() < 60:
        print("someone is using the laptop: not started")
        return 3
    seen, done = [], threading.Event()
    watcher = Hotkeys({(frozenset(), F24): lambda: seen.append(1)}).watcher()
    watcher.start()
    if not watcher.ready.wait(15):
        print("BAD the key watcher did not start")
        return 1
    press = subprocess.Popen([sys.executable, __file__, "--press"], stdout=subprocess.PIPE, text=True)
    for _ in range(4):                                     # keep Python's lock busy, as loading a model does
        threading.Thread(target=lambda: [sum(range(200_000)) for _ in iter(done.is_set, True)], daemon=True).start()
    out = press.communicate()[0].split()
    done.set()
    time.sleep(1)
    watcher.stop()
    if len(out) != 4:
        print("stopped: someone is back")
        return 3
    n, mid, worst, stuck = (float(x) for x in out)
    good = worst < SLOW_MS and not stuck and len(seen) == n / 2
    print(f"{'ok ' if good else 'BAD'} {n:.0f} key events: median {mid} ms, slowest {worst} ms, stuck {stuck:.0f}, "
          f"shortcut seen {len(seen)} of {n / 2:.0f}")
    return int(not good)


if __name__ == "__main__":
    sys.exit(main())
