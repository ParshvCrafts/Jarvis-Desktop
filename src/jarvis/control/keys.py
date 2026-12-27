"""Typing into the window in front. Used only where Windows offers no better way, always right after
the target was checked. Enter is never typed: in a chat it would send."""
from __future__ import annotations

import ctypes
import re
import time
from ctypes import wintypes

CTRL, SHIFT, ALT = 0x11, 0x10, 0x12
BACK, DELETE, ESC, TAB = 0x08, 0x2E, 0x1B, 0x09
NAMED = {"escape": ESC, "tab": TAB, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23,
         "page up": 0x21, "page down": 0x22, "space": 0x20, "plus": 0xBB, "minus": 0xBD, "slash": 0xBF, "zero": 0x30}
MODIFIERS = (0x10, 0x11, 0x12, 0x5B, 0x5C)
PRINTABLE = re.compile(r"^[^\x00-\x1f\x7f\u2028\u2029]+$")
SENT = 0x4A56                  # our mark on every key we send


class _Key(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("extra", ctypes.c_size_t)]


class _Body(ctypes.Union):
    _fields_ = [("key", _Key), ("size", ctypes.c_byte * 32)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("body", _Body)]


def _event(vk: int = 0, char: int = 0, up: bool = False) -> _Input:
    far = 0x0001 if vk in (0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, DELETE) else 0      # the keys next to the numpad
    return _Input(1, _Body(key=_Key(vk, char, far | (0x0004 if char else 0) | (0x0002 if up else 0), 0, SENT)))


def _send(events: list[_Input]) -> bool:
    """All in one call, so a key you press at the same time cannot land in the middle."""
    send = ctypes.windll.user32.SendInput
    return send(len(events), (_Input * len(events))(*events), ctypes.sizeof(_Input)) == len(events)


def hands_off(secs: float = 0.8) -> bool:
    """No Ctrl, Shift, Alt or Win is down (your hand, or the Copilot key coming up): they would change what we type."""
    end = time.monotonic() + secs
    while any(ctypes.windll.user32.GetAsyncKeyState(k) & 0x8000 for k in MODIFIERS):
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def clipboard_count() -> int:
    """Goes up each time something is put on the clipboard; what it is stays unread."""
    return ctypes.windll.user32.GetClipboardSequenceNumber()


def chord(vk: int, *mods: int) -> bool:
    return _send([_event(m) for m in mods] + [_event(vk), _event(vk, up=True)]
                 + [_event(m, up=True) for m in reversed(mods)])


def write(text: str) -> bool:
    if not PRINTABLE.match(text):
        raise ValueError("only plain text on one line can be typed")
    raw = text.encode("utf-16-le")
    units = [raw[i] | raw[i + 1] << 8 for i in range(0, len(raw), 2)]
    return _send([_event(char=u, up=up) for u in units for up in (False, True)])
