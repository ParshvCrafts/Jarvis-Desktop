"""Focus sessions: "start a focus session", "pomodoro for 50 minutes". A timer plus chat apps and game launchers
minimized, never closed: closing could lose work, minimizing is undone with one click. Change the list in focus.json
({"minimize": ["discord.exe", ...]}); music players are left alone."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger("desk.focus")
DEFAULT_S = 25 * 60
DISTRACTING = ("discord.exe", "whatsapp.exe", "telegram.exe", "slack.exe", "signal.exe", "messenger.exe",
               "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe", "battle.net.exe", "riotclientux.exe")
NAMES = {"discord.exe": "Discord", "whatsapp.exe": "WhatsApp", "telegram.exe": "Telegram", "slack.exe": "Slack",
         "signal.exe": "Signal", "messenger.exe": "Messenger", "steam.exe": "Steam", "steamwebhelper.exe": "Steam",
         "epicgameslauncher.exe": "Epic Games", "battle.net.exe": "Battle.net", "riotclientux.exe": "Riot Client"}
SW_MINIMIZE = 6


def apps(data: Path) -> tuple[str, ...]:
    try:
        cfg = json.loads((data / "focus.json").read_text(encoding="utf-8-sig"))
        got = cfg.get("minimize") if isinstance(cfg, dict) else None
        if isinstance(got, list):
            return tuple(a.lower() for a in got if isinstance(a, str) and re.fullmatch(r"[\w .-]{1,60}\.exe", a, re.I))
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001  a broken file: the default list, said in the log
        log.warning("focus.json unreadable; using the default list", exc_info=True)
    return DISTRACTING


def minimize(wins: list[dict], targets: tuple[str, ...], show: Callable[[int, int], object],
             is_min: Callable[[int], bool] = lambda h: True, settle: Callable[[], None] = lambda: None) -> list[str]:
    """Minimize the open (not already minimized) windows of those apps; the friendly names of the ones that really
    minimized, once each. show must not block on a hung app: ShowWindowAsync."""
    asked = []
    for w in wins:
        exe = w.get("exe", "").lower()
        if exe in targets and not w.get("min"):
            try:
                show(w["hwnd"], SW_MINIMIZE)
                asked.append((w["hwnd"], exe))
            except Exception:  # noqa: BLE001  one window refusing leaves the others
                log.debug("minimize failed for %s", exe, exc_info=True)
    if asked:
        settle()
    done = []
    for hwnd, exe in asked:
        name = NAMES.get(exe, exe.removesuffix(".exe"))
        if is_min(hwnd) and name not in done:                 # an elevated app can refuse: not claimed
            done.append(name)
    return done


def start_text(seconds: float, minimized: list[str]) -> str:
    from .timers import say_duration
    head = f"Focus session started: {say_duration(seconds)}."
    if not minimized:
        return head + " Nothing distracting was open."
    names = minimized[0] if len(minimized) == 1 else ", ".join(minimized[:-1]) + " and " + minimized[-1]
    return head + f" I minimized {names}."


def stop_text(gone: list[dict]) -> str:
    return "Focus session ended." if gone else "There was no focus session running."
