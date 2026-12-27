"""Voice control as one part that is on or off. Off means off: no command key, no stop key, no other keys noticed, nothing
on the screen. Everything it does goes through Turns, so the stop key ends it."""
from __future__ import annotations

import logging
import threading
import urllib.parse
from collections.abc import Callable

from ..config import Config
from ..core.gate import Gate
from ..core.llm import Client
from ..ui.overlay import Screen
from ..win import hotkeys
from .commands import Control
from .guide import Guide, planner
from .turns import Turns
from .uia import Uia
from .windows import Windows

log = logging.getLogger("desk.control")
GUIDE = "You give exact directions for Windows apps."
LABELS_TOOL = "window_labels"             # its name in never_ask and disabled


class Service:
    def __init__(self, cfg: Config, turns: Turns, hands, voice, client: Client, gate: Gate, theme_fn: Callable):
        self.turns, self.gate, self.cfg = turns, gate, cfg
        self.on = False
        windows = Windows(turns)
        api, uia = windows.api, Uia(turns, windows.api.foreground)
        self.screen = Screen(api.foreground, theme_fn=theme_fn, level_fn=voice.level, ours=api.ours, same_app=api.same_app,
                             name=cfg.assistant.name)
        guide = Guide(windows, uia, self.screen, planner(lambda text, cancel: client.complete(GUIDE, text, cancel=cancel)),
                      self._may_send)
        c = self.control = Control(turns, windows, uia, hands, self.screen, voice, guide=guide, record=self._record)
        self.screen.on_gone = c.forget
        name = cfg.control.key
        c.key, c.tap_talks = hotkeys.KEY_NAMES.get(name, name), name not in hotkeys.TAP_ONLY_ANSWERS
        c.stop_name = "+".join(p.strip().capitalize() for p in cfg.control.stop_key.split("+"))
        c.hands_free = cfg.control.hands_free
        self.stop_key: hotkeys.StopKey | None = None
        # without voice there is nothing to hold a key for; "> command" in the panel still works
        self.hold = hotkeys.Hold(hotkeys.HOLD_KEYS[name], c.key_down, c.key_up, c.key_abort, c.key_tap) \
            if cfg.voice.enabled else None
        turns.on_stop.append(self._stopped)

    def start(self) -> str:
        """"" or why it stays off: it never runs without its stop key."""
        if self.on:
            return ""
        key = hotkeys.StopKey(self.cfg.control.stop_key, self.turns.stop)
        if not key.start():
            return (f"Voice control is off: another program uses {self.control.stop_name}, its stop key. Choose another "
                    "stop_key in the settings.")
        self.stop_key, self.on = key, True
        log.info("voice control on: %s", self.cfg.control.key)
        return ""

    def stop(self) -> None:
        """Off, now: what is still running ends too."""
        if not self.on:
            return
        self.on = False
        self.turns.stop()
        self.stop_key.close()
        self.stop_key = None
        log.info("voice control off")

    def watcher(self, keys: hotkeys.Hotkeys, on_gone: Callable[[], None]):
        """The key watcher for the shortcuts. Only while voice control is on it also knows the command key and hears that
        you type."""
        return keys.watcher(on_gone, self.hold, self.control.other_key) if self.on else keys.watcher(on_gone)

    def asked(self, text: str, stops: int) -> str | None:
        return self.control.asked(text, stops) if self.on else None

    def _stopped(self) -> None:
        self.control.forget()
        if self.on:
            self.screen.say("no", "Stopped")

    def _record(self, verbs: list[str], by: str, ok: bool, started: float, why: str) -> None:
        self.gate.record("voice_control", {"did": verbs}, by, ok, started, why)

    def _may_send(self, app: str, labels: list[str], cancel: threading.Event) -> bool:
        """You see where the labels would go and every one of them."""
        to = " or ".join(dict.fromkeys(f"{p.name} ({urllib.parse.urlsplit(p.base_url).hostname})"
                                       for p in self.cfg.providers))
        if LABELS_TOOL not in self.gate.never_ask | self.gate.disabled:
            self.screen.say("ask", "May your model see the names of the buttons here? The card in the panel asks.")
        return self.gate.consent(LABELS_TOOL, f"Send the names of these buttons and menus in {app} to {to}?\n\n"
                                 + ", ".join(labels), f"they are names from your screen and would go to {to}", cancel)
