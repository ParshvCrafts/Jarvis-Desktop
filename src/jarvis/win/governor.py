"""GPU governor. Speech recognition and Kokoro hold about 1.7 GB of video memory. When a game or a training run needs it,
the voice models step aside; when the GPU is free again they come back (about 4 s). The wake word runs on the CPU and
stays loaded, muted while paused; typing always works.

Decisions run on a 5 s tick from NVML readings and whether a fullscreen app is up."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger("desk.governor")
TICK_S = 5.0
FULLSCREEN_S = 60.0          # a fullscreen app this long ...
FULLSCREEN_FREE_MB = 900     # ... with this little VRAM free: unload
PRESSURE_FREE_MB = 400       # anything (a windowed game, a training run) leaving this little free ...
PRESSURE_S = 30.0            # ... this long: unload
MODELS_MB = 1750
RELOAD_FREE_MB = 2700        # back when this much is free: the models must leave clearly more than PRESSURE_FREE_MB,
                             # or the next tick unloads them again
RELOAD_S = 20.0              # ... this long, with no fullscreen app
HOLD_S = 120.0               # paused at least this long, and this long between reload tries


class Governor:
    def __init__(self, voice, gpu: Callable[[], dict | None], fullscreen: Callable[[], bool],
                 clock: Callable[[], float] = time.time):
        self.voice, self.gpu, self.fullscreen, self.clock = voice, gpu, fullscreen, clock
        self.fs_since = self.low_since = self.free_since = None
        self.paused_at = self.tried_at = None
        self.stopping = threading.Event()

    @staticmethod
    def _since(flag: bool, since: float | None, now: float) -> float | None:
        return (now if since is None else since) if flag else None

    def tick(self) -> str | None:
        """One decision: "unload", "reload" or None."""
        g = self.gpu()
        if g is None:                                     # no NVML: never act on a guess
            return None
        now, free, fs = self.clock(), g["free_mb"], bool(self.fullscreen())
        self.fs_since = self._since(fs and free < FULLSCREEN_FREE_MB, self.fs_since, now)
        self.low_since = self._since(free < PRESSURE_FREE_MB, self.low_since, now)
        self.free_since = self._since(free >= RELOAD_FREE_MB and not fs, self.free_since, now)
        phase = self.voice.phase
        self.paused_at = (now if self.paused_at is None else self.paused_at) if phase == "paused" else None
        if phase == "ready" and ((self.fs_since is not None and now - self.fs_since >= FULLSCREEN_S) or
                                 (self.low_since is not None and now - self.low_since >= PRESSURE_S)):
            log.info("GPU busy (%d MB free, fullscreen %s): voice models step aside", free, fs)
            self.voice.unload()
            return "unload"
        if (phase == "paused" and self.free_since is not None and now - self.free_since >= RELOAD_S
                and now - self.paused_at >= HOLD_S and (self.tried_at is None or now - self.tried_at >= HOLD_S)):
            self.tried_at = now                                   # a failed reload waits HOLD_S for the next try
            log.info("GPU free again (%d MB): voice models come back", free)
            self.voice.reload()
            return "reload"
        return None

    def room_now(self) -> bool:
        """Push-to-talk while paused: enough VRAM free to reload at once?"""
        g = self.gpu()
        return g is not None and g["free_mb"] >= MODELS_MB + PRESSURE_FREE_MB

    def start(self) -> None:
        def loop():
            while not self.stopping.wait(TICK_S):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001  the governor must never take the app down
                    log.exception("governor tick failed")
        threading.Thread(target=loop, daemon=True, name="gpu-governor").start()
