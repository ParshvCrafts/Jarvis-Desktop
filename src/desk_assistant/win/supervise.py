"""Keeps the app up: runs it and restarts it after a native crash. GPU libraries can end the process with a fail-fast that
no Python handler can catch. Only crash codes restart it: Quit (0), a Python-level failure (1, shown in a dialog), a
kill (-1) and a logoff end the supervisor."""
from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import time
from collections.abc import Callable
from logging.handlers import RotatingFileHandler

from .. import brand, config

log = logging.getLogger("desk.supervise")
BACKOFF_S = (3.0, 10.0, 30.0, 60.0)
MAX_CRASHES = 4                    # within WINDOW_S: then stop (a crash loop must not spin the GPU all night)
WINDOW_S = 600.0


CONTROL_C_EXIT = 0xC000013A       # logoff, shutdown or Ctrl+C: leaving, not a crash


def is_crash(code: int) -> bool:
    """An NTSTATUS error (0xC0000000 and up) other than a plain kill (-1 = 0xFFFFFFFF) or a logoff."""
    code &= 0xFFFFFFFF
    return 0xC0000000 <= code < 0xFFFFFFFF and code != CONTROL_C_EXIT


def tell_user(text: str) -> None:
    """A crash loop must not die silently (pythonw has no console)."""
    try:
        ctypes.windll.user32.MessageBoxW(None, text, brand.APP, 0x40030)   # info, topmost, foreground
    except Exception:  # noqa: BLE001  the log line is already written
        pass


def log_path():
    return config.home_dir() / "supervisor.log"


def supervise(run: Callable[[], int], sleep=time.sleep, clock=time.monotonic, tell=tell_user) -> int:
    crashes: list[float] = []
    while True:
        try:
            code = run()
        except Exception:  # noqa: BLE001  could not even start it: say so, do not spin
            log.exception("could not start the app")
            tell(f"{brand.APP} could not start. Log: {log_path()}")
            return 1
        if not is_crash(code):
            log.info("app exited (%s): not restarting", code)
            return code
        now = clock()
        crashes = [c for c in crashes if now - c < WINDOW_S] + [now]
        if len(crashes) > MAX_CRASHES:
            log.error("app crashed %d times in %.0f min (last 0x%08X): giving up",
                      len(crashes), WINDOW_S / 60, code & 0xFFFFFFFF)
            tell(f"{brand.APP} crashed {len(crashes)} times in {WINDOW_S / 60:.0f} minutes, so it is off until "
                 f"you start it again. Log: {log_path()}")
            return code
        wait = BACKOFF_S[min(len(crashes), len(BACKOFF_S)) - 1]
        log.warning("app crashed (0x%08X); restarting in %.0f s", code & 0xFFFFFFFF, wait)
        sleep(wait)


def main() -> int:
    log_path().parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[RotatingFileHandler(log_path(), maxBytes=200_000, backupCount=1)])
    log.info("supervisor started")
    code = supervise(lambda: subprocess.call([sys.executable, "-m", "desk_assistant", "run"]))
    logging.shutdown()
    return code


if __name__ == "__main__":
    sys.exit(main())
