"""Global hotkeys by virtual-key code: with Ctrl+Alt held, a key often has no character to match. The keys arrive from
a small process of their own (keywatch.py)."""
from __future__ import annotations

import logging
from collections.abc import Callable

from .keywatch import Watcher

log = logging.getLogger("desk.hotkeys")

CTRL, ALT, SHIFT = "ctrl", "alt", "shift"
MODIFIER_VKS = {CTRL: {0x11, 0xA2, 0xA3}, ALT: {0x12, 0xA4, 0xA5}, SHIFT: {0x10, 0xA0, 0xA1}}
LATE_S = 1.0          # an older press is dropped: the app was stuck, and you have moved on


KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "insert": 0x2D, "home": 0x24, "end": 0x23, "pause": 0x13}


def parse(combo: str) -> tuple[frozenset, int]:
    """"ctrl+alt+j" -> (modifiers, key code). ValueError in plain words."""
    *mods, key = [p.strip().lower() for p in combo.split("+")]
    if not mods or any(m not in MODIFIER_VKS for m in mods):
        raise ValueError(f"hotkey {combo!r}: start with ctrl, alt or shift, like ctrl+alt+j")
    if key in KEYS:
        return frozenset(mods), KEYS[key]
    if len(key) == 1 and key.isascii() and key.isalnum():
        return frozenset(mods), ord(key.upper())
    if key[:1] == "f" and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return frozenset(mods), 0x6F + int(key[1:])
    raise ValueError(f"hotkey {combo!r}: I don't know the key {key!r}")


class Hotkeys:
    """combos: {(frozenset of modifiers, vk): callback}. Pure state machine; `watcher()` feeds it."""

    def __init__(self, combos: dict[tuple[frozenset, int], Callable[[], None]]):
        self.combos = combos
        self.down: set[int] = set()
        self.fired: set[tuple[frozenset, int]] = set()

    def mods(self) -> frozenset:
        return frozenset(m for m, vks in MODIFIER_VKS.items() if self.down & vks)

    def press(self, vk: int) -> None:
        self.down.add(vk)
        combo = (self.mods(), vk)
        if combo in self.combos and combo not in self.fired:     # key auto-repeat fires only once
            self.fired.add(combo)
            try:
                self.combos[combo]()
            except Exception:  # noqa: BLE001  a callback must never end the shortcuts
                log.exception("hotkey callback failed")

    def release(self, vk: int) -> None:
        self.down.discard(vk)
        self.fired = {c for c in self.fired if c[1] != vk}

    def key(self, vk: int, down: bool, age: float = 0.0) -> None:
        if not down:
            self.release(vk)
        elif age <= LATE_S:
            self.press(vk)

    def lost(self) -> None:
        """The watcher ended: whatever was down may be up by now."""
        self.down.clear()
        self.fired.clear()

    def watcher(self, on_gone: Callable[[], None] = lambda: None, make=Watcher) -> Watcher:
        wanted = {vk for _, vk in self.combos} | {vk for vks in MODIFIER_VKS.values() for vk in vks}
        return make(wanted, self.key, self.lost, on_gone)
