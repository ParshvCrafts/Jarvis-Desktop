"""Global hotkeys by virtual-key code: with Ctrl+Alt held, a key often has no character to match. The keys arrive from
a small process of their own (keywatch.py)."""
from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable

from .keywatch import OTHER, Watcher

log = logging.getLogger("desk.hotkeys")

CTRL, ALT, SHIFT = "ctrl", "alt", "shift"
MODIFIER_VKS = {CTRL: {0x11, 0xA2, 0xA3}, ALT: {0x12, 0xA4, 0xA5}, SHIFT: {0x10, 0xA0, 0xA1}}
LATE_S = 1.0          # an older press is dropped: the app was stuck, and you have moved on


KEYS = {"space": 0x20, "enter": 0x0D, "tab": 0x09, "insert": 0x2D, "home": 0x24, "end": 0x23, "pause": 0x13,
        "backspace": 0x08}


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

    def key(self, vk: int, down: bool, injected: bool = False, age: float = 0.0) -> None:
        if vk == OTHER:
            return
        if not down:
            self.release(vk)
        elif age <= LATE_S:
            self.press(vk)

    def lost(self) -> None:
        """The watcher ended: whatever was down may be up by now."""
        self.down.clear()
        self.fired.clear()

    def watcher(self, on_gone: Callable[[], None] = lambda: None, hold: Hold | None = None,
                on_key: Callable[[int], None] | None = None, make=Watcher) -> Watcher:
        """hold: the command key. on_key hears each press by your hand beside it: Esc and Enter by their code, every other
        key you did not ask about as OTHER."""
        wanted = {vk for _, vk in self.combos} | {vk for vks in MODIFIER_VKS.values() for vk in vks}
        if hold is None and on_key is None:
            return make(wanted, self.key, self.lost, on_gone)
        own, alongside = (hold.vk, hold.alongside) if hold else (None, frozenset())

        def key(vk: int, down: bool, injected: bool = False, age: float = 0.0) -> None:
            self.key(vk, down, injected, age)
            if injected or down and age > LATE_S:
                return
            if hold is not None:
                (hold.press if down else hold.release)(vk)
            if down and on_key is not None and vk != own and vk not in alongside:
                on_key(vk)

        def lost() -> None:
            self.lost()
            if hold is not None:
                hold.lost()
        return make((wanted | {own, ESC, ENTER} | alongside) - {None}, key, lost, on_gone, others=True,
                    take=COPILOT if own == COPILOT else 0)


# --- the command key of voice control ------------------------------------------------------------------------
ESC, ENTER = 0x1B, 0x0D
COPILOT = 0x86                      # F23: the key sends Left Win + Left Shift + F23
HOLD_KEYS = {"RightCtrl": 0xA3, "RightShift": 0xA1, "Copilot": COPILOT, "F13": 0x7C, "F14": 0x7D, "F15": 0x7E, "Pause": 0x13,
             "Insert": 0x2D}
KEY_NAMES = {"Copilot": "the Copilot key", "RightCtrl": "Right Ctrl", "RightShift": "Right Shift"}
TAP_ONLY_ANSWERS = {"RightCtrl", "RightShift"}      # pressed by accident all day: a tap of these only answers a question


def clicked() -> bool:
    """A mouse button is down, or went down since the last call."""
    import ctypes
    return any([ctypes.windll.user32.GetAsyncKeyState(b) & 0x8001 for b in (1, 2, 4)])


class Hold:
    """One key held on its own: start() once it is clearly held, end() on release, tap() for a quick press. Any other key
    or a click with it means a normal shortcut (Right Ctrl+C, Ctrl+click): abort(), and nothing more until it is let go.
    The callbacks run in order on a thread of their own, so a slow one cannot make the next key late."""

    def __init__(self, vk: int, start: Callable[[], None], end: Callable[[], None], abort: Callable[[], None],
                 tap: Callable[[], None], after_s: float = 0.15, timer=threading.Timer, inline: bool = False,
                 clicked: Callable[[], bool] = clicked):
        self.vk, self.start, self.end, self.abort, self.tap = vk, start, end, abort, tap
        self.after_s, self.timer, self.clicked = after_s, timer, clicked
        self.alongside = {0x5B, 0xA0} if vk == COPILOT else set()      # what the key itself presses
        self.named: set[int] = set()                       # the other keys down: those with a code ...
        self.nameless = 0                                  # ... and how many of the rest
        self.state = "up"                                  # up, waiting, held, spoiled
        self.pending = None
        self.lock = threading.Lock()                       # held for the state change only
        self.calls: queue.Queue = queue.Queue()
        self._do = self._call if inline else self.calls.put        # inline: tests
        if not inline:
            threading.Thread(target=self._run, daemon=True, name="hold-key").start()

    def _run(self) -> None:
        while True:
            self._call(self.calls.get())

    def _call(self, fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001  the key must work the next time too
            log.exception("hold key callback failed")

    def _forget(self) -> None:
        """A key-up lost to another program must not block you for ever."""
        self.named.clear()
        self.nameless = 0

    def press(self, vk: int) -> None:
        with self.lock:
            if vk in self.alongside:
                return
            if vk != self.vk:
                if vk == OTHER:
                    self.nameless += 1
                else:
                    self.named.add(vk)
                was, self.state = self.state, "spoiled" if self.state != "up" else "up"
                if was == "held":
                    self._do(self.abort)
            elif self.state != "up":                       # auto-repeat
                return
            elif self.named or self.nameless:              # Ctrl added to a key already down
                self.state = "spoiled"
            else:
                self.state = "waiting"
                self.clicked()                             # forget the clicks before it
                self.pending = self.timer(self.after_s, self._held)
                self.pending.daemon = True
                self.pending.start()

    def _held(self) -> None:
        with self.lock:
            if self.state != "waiting":
                return
            self.state = "held"
            self._do(self.start)

    def lost(self) -> None:
        """The key watcher ended: whatever was down may be up by now."""
        with self.lock:
            was, self.state = self.state, "up"
            self._forget()
            if self.pending is not None:
                self.pending.cancel()
            if was == "held":
                self._do(self.abort)

    def release(self, vk: int) -> None:
        with self.lock:
            if vk != self.vk:
                self.named.discard(vk)
                if vk == OTHER:
                    self.nameless = max(0, self.nameless - 1)
                return
            was, self.state = self.state, "up"
            self._forget()
            if self.pending is not None:
                self.pending.cancel()
            if was in ("waiting", "held"):
                click = self.clicked()
                if was == "held":
                    self._do(self.abort if click else self.end)
                elif not click:
                    self._do(self.tap)


class StopKey:
    """One combination through the hotkey service of Windows, on a thread of its own: it works without the key watcher."""
    WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
    FLAGS = {ALT: 0x0001, CTRL: 0x0002, SHIFT: 0x0004}

    def __init__(self, combo: str, on_stop: Callable[[], None]):
        mods, self.vk = parse(combo)
        self.flags = sum(self.FLAGS[m] for m in mods) | 0x4000         # NOREPEAT
        self.on_stop = on_stop
        self.works = False
        self.thread_id = 0
        self.thread: threading.Thread | None = None

    def start(self) -> bool:
        """False: another program has this combination."""
        ready = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(ready,), daemon=True, name="stop-key")
        self.thread.start()
        ready.wait(5)
        return self.works

    def _run(self, ready: threading.Event) -> None:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        self.thread_id = ctypes.WinDLL("kernel32").GetCurrentThreadId()
        self.works = bool(u32.RegisterHotKey(None, 1, self.flags, self.vk))
        if not self.works:
            log.warning("the stop key is taken by another program (error %d)", ctypes.get_last_error())
        ready.set()
        msg = wintypes.MSG()
        while self.works and u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == self.WM_HOTKEY:
                try:
                    self.on_stop()
                except Exception:  # noqa: BLE001  it must work the next time too
                    log.exception("stop failed")
        self.thread_id = 0                                 # Windows gives the number to another thread later
        if self.works:
            u32.UnregisterHotKey(None, 1)

    def close(self) -> None:
        """The combination is free again when this returns."""
        import ctypes
        if self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, self.WM_QUIT, 0, 0)
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(2)
