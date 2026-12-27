"""Who may act right now. A turn is one command you gave. Every effect calls issue() in the thread that acts, right before
the effect, so work that was already queued when you pressed Stop finds its turn dead. stop() never waits for anything: an
effect already inside Windows finishes, the next one does not happen."""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from contextlib import contextmanager

log = logging.getLogger("desk.turns")
SWITCH_S = 0.001              # how long a busy Python thread may keep the stop key waiting (default 5 ms)


class Stopped(Exception):
    """The turn this effect belonged to is over: stopped, replaced by a newer command, or you took over."""


def _tick(fine: bool) -> None:
    """Windows rounds Python's thread waits up to its 15.6 ms clock tick, so with busy threads Stop could wait 200 ms.
    A 1 ms tick while a command runs brings that down. Windows counts the calls."""
    if sys.platform == "win32":
        (ctypes.windll.winmm.timeBeginPeriod if fine else ctypes.windll.winmm.timeEndPeriod)(1)


class Turn:
    def __init__(self, turns: Turns, by_key: bool = True):
        self.turns, self.stops, self.why = turns, turns.stops, ""
        self.by_key = by_key                              # you held the key or typed it; not only the wake word

    @property
    def live(self) -> bool:
        return not self.why and self.stops == self.turns.stops and self.turns.current is self


class Turns:
    def __init__(self):
        sys.setswitchinterval(SWITCH_S)
        self.stops = 0                                    # counts Stops: a turn from before one is dead
        self.current: Turn | None = None                  # the running command (a newer one replaces it)
        self.on_stop: list[Callable[[], None]] = []
        self._here = threading.local()

    # --- turns ---------------------------------------------------------------------------------
    def begin(self, by_key: bool = True, stops: int | None = None) -> Turn:
        """You gave a command: it replaces the one before it. stops: the count when you gave it, if that was a while ago; a
        Stop since then counts."""
        turn = Turn(self, by_key)
        if stops is not None:
            turn.stops = stops
        self.current = turn
        return turn

    @contextmanager
    def running(self, turn: Turn):
        """Effects issued on this thread belong to this turn."""
        before = getattr(self._here, "turn", None)
        self._here.turn = turn
        _tick(True)
        try:
            yield turn
        finally:
            _tick(False)
            self._here.turn = before

    # --- effects -------------------------------------------------------------------------------
    def check(self) -> None:
        turn = getattr(self._here, "turn", None)
        if turn is not None and not turn.live:
            raise Stopped(turn.why or "stopped")

    def issue(self, fn: Callable, *args, **kw):
        """Do it now, unless this thread's turn is over."""
        self.check()
        return fn(*args, **kw)

    def guarded(self, fn: Callable) -> Callable:
        """fn with the check built in, for code that already takes its effects as functions (Hands)."""
        return lambda *a, **kw: self.issue(fn, *a, **kw)

    # --- interruption ----------------------------------------------------------------------------
    def stop(self) -> None:
        self.stops += 1                                   # first: from here on no turn that was running can act
        for fn in self.on_stop:
            try:
                fn()
            except Exception:  # noqa: BLE001  one failing listener must not keep the others running
                log.exception("a stop listener failed")

    def take_over(self) -> None:
        """You pressed a key while a command of yours was still working: your hands win."""
        if (turn := self.current) is not None and turn.live:
            turn.why = "you took over"
