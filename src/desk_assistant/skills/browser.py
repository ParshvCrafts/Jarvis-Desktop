"""The browser thread. Playwright's sync API must stay on the thread that started it, so everything that touches a page
runs there through BrowserThread.call(), which always gives the caller an answer, whatever happened."""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import threading
from collections.abc import Callable

from ..win import winutil

log = logging.getLogger("desk.browser")


class Cancelled(Exception):
    """The caller gave up waiting: do not start or continue the effect."""


class TakeOver(Exception):
    """You moved the mouse or typed in the window: you are driving now."""


class NeedsUser(Exception):
    """A page only you should handle (sign-in, CAPTCHA, password)."""


def last_input_tick() -> int:
    """Windows' tick of the last REAL keyboard or mouse input (Playwright's clicks happen inside Chrome, not here)."""
    class LII(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    li = LII(ctypes.sizeof(LII), 0)
    return li.dwTime if os.name == "nt" and ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)) else 0


class BrowserThread:
    def __init__(self, *, pointer=None, input_tick=last_input_tick, foreground=winutil.foreground):
        self.pointer, self.input_tick, self.foreground = pointer, input_tick, foreground
        self.cancel = threading.Event()                       # the running job's caller gave up
        self.jobs: queue.Queue = queue.Queue()
        threading.Thread(target=self._loop, daemon=True, name="browser").start()

    def call(self, fn: Callable[[], dict], timeout: float = 60.0) -> dict:
        done, box, cancel = threading.Event(), {}, threading.Event()

        def job():
            if cancel.is_set():                               # the caller already gave up: never start it late
                done.set()
                return
            self.cancel = cancel
            try:
                box["out"] = fn()
            except Cancelled:
                box["out"] = {"ok": True, "verified": False, "stopped": True, "message": "stopped"}
            except TakeOver:
                box["out"] = {"ok": True, "verified": False, "stopped": True,
                              "message": "stopped: you used the mouse or keyboard there, so I left it to you"}
            except NeedsUser as e:
                box["out"] = {"ok": True, "verified": False, "needs_you": True, "message": str(e)}
            except Exception as e:  # noqa: BLE001  the caller needs an answer, never silence
                log.exception("browser job failed")
                box["out"] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
            finally:
                done.set()
        self.jobs.put(job)
        if not done.wait(timeout):
            cancel.set()                                      # so a late click cannot follow a reported failure
            return {"ok": True, "verified": False, "message": "the browser took too long; it may have got partway, so "
                    "check before trying again"}
        return box["out"]

    def _loop(self) -> None:
        while True:
            self.jobs.get()()

    @staticmethod
    def screen_point(page, box: dict) -> tuple[int, int]:
        """A page box -> Qt logical screen coordinates (Chrome's screenX and innerWidth are in the same units)."""
        g = page.evaluate("() => ({x: window.screenX, y: window.screenY, ow: window.outerWidth, iw: window.innerWidth,"
                          " oh: window.outerHeight, ih: window.innerHeight})")
        side = max(0, (g["ow"] - g["iw"]) / 2)
        top = g["oh"] - g["ih"] - side
        return int(g["x"] + side + box["x"] + box["width"] / 2), int(g["y"] + top + box["y"] + box["height"] / 2)
