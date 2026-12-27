import ctypes
import threading
import time

import pytest

from jarvis.win.hotkeys import COPILOT, ESC, Hold, Hotkeys, StopKey
from jarvis.win.keywatch import OTHER

RCTRL, C = 0xA3, OTHER              # C: some other key, whichever


class Timer:
    """Fires when the test says so."""
    last, click = None, False

    def __init__(self, _s, fn):
        self.fn, self.cancelled, Timer.last = fn, False, self

    def start(self): pass
    def cancel(self): self.cancelled = True
    def fire(self): self.cancelled or self.fn()


def make():
    did = []
    return did, Hold(RCTRL, *(lambda w=w: did.append(w) for w in ("start", "end", "abort", "tap")), timer=Timer, inline=True,
                     clicked=lambda: Timer.click)


def test_hold_and_release_with_auto_repeat():
    did, h = make()
    h.press(RCTRL)
    Timer.last.fire()
    for _ in range(5):
        h.press(RCTRL)
    h.release(RCTRL)
    assert did == ["start", "end"]


def test_a_quick_press_is_a_tap_and_never_listens():
    did, h = make()
    h.press(RCTRL)
    timer = Timer.last
    h.release(RCTRL)
    timer.cancelled = False                                # it was already firing when the key came up
    timer.fire()
    assert did == ["tap"]


def test_a_shortcut_is_left_alone_before_and_after_listening_began():
    did, h = make()
    h.press(RCTRL)
    h.press(C)                                             # Right Ctrl+C, fast
    Timer.last.fire()
    h.release(C)
    h.release(RCTRL)
    assert did == []
    h.press(RCTRL)
    Timer.last.fire()
    h.press(C)                                             # and slow
    h.press(C)
    h.release(RCTRL)
    assert did == ["start", "abort"]


def test_a_key_already_down_spoils_it_and_a_lost_key_up_does_not_block_it_forever():
    did, h = make()
    h.press(C)                                             # its key-up goes missing
    h.press(RCTRL)
    h.release(RCTRL)
    assert did == []
    h.press(RCTRL)
    Timer.last.fire()
    h.release(RCTRL)
    assert did == ["start", "end"]


def test_callbacks_run_off_the_keyboard_thread_in_order():
    gate, did, done = threading.Event(), [], threading.Event()

    def start():
        gate.wait(5)                                       # a slow audio driver
        did.append("start")
    h = Hold(RCTRL, start, lambda: (did.append("end"), done.set()), lambda: None, lambda: None, after_s=0.0,
             clicked=lambda: False)                        # not the real mouse
    h.press(RCTRL)
    for _ in range(200):
        if h.state == "held":
            break
        time.sleep(0.01)
    t = time.perf_counter()
    h.release(RCTRL)
    assert time.perf_counter() - t < 2 and did == []       # the hook did not wait (start is held for 5 s)
    gate.set()
    assert done.wait(5) and did == ["start", "end"]


COMBO = "ctrl+alt+shift+f23"        # not the real one: a running Jarvis may hold that


def test_the_stop_key_works_through_windows_and_says_when_it_is_taken():
    hits = threading.Event()
    a = StopKey(COMBO, hits.set)
    if not a.start():
        pytest.skip("the test combination is taken on this machine")
    b = StopKey(COMBO, lambda: None)
    assert b.start() is False                              # taken: the caller must be told
    end = time.time() + 3
    while b.thread_id and time.time() < end:
        time.sleep(0.01)
    assert b.thread_id == 0                                # closing it later must not post to a stranger's thread
    ctypes.windll.user32.PostThreadMessageW(a.thread_id, StopKey.WM_HOTKEY, 1, 0)
    assert hits.wait(5)
    a.close()


def test_ctrl_click_is_neither_an_answer_nor_a_command():
    did, h = make()
    h.press(RCTRL)
    Timer.click = True
    h.release(RCTRL)
    assert did == []
    Timer.click = False
    h.press(RCTRL)
    Timer.last.fire()
    Timer.click = True
    h.release(RCTRL)
    Timer.click = False
    assert did == ["start", "abort"]


def watched(h, on_key=lambda vk: None):
    """The key watcher without its process: (its key and lost callbacks, what it was asked for)."""
    k = Hotkeys({})
    asked = {}

    def make(wanted, key, lost, gone, **kw):
        asked.update(kw, wanted=wanted)
        return key, lost
    key, lost = k.watcher(hold=h, on_key=on_key, make=make)
    return k, key, lost, asked


def test_the_copilot_key_is_its_own_shift_and_win_and_never_reaches_windows():
    did = []
    h = Hold(COPILOT, *(lambda w=w: did.append(w) for w in ("start", "end", "abort", "tap")), timer=Timer, inline=True,
             clicked=lambda: False)
    _, key, _, asked = watched(h)
    assert asked["take"] == COPILOT and 0x5B in asked["wanted"] and watched(make()[1])[3]["take"] == 0
    for held in (True, False):
        key(0x5B, True), key(0xA0, True)
        for _ in range(3):                                 # auto-repeat
            key(COPILOT, True)
        if held:
            Timer.last.fire()
        key(COPILOT, False)
    assert did == ["start", "end", "tap"]
    key(COPILOT, True, True)                               # sent by a program
    assert h.state == "up"


def test_keys_sent_by_a_program_are_not_yours_and_other_keys_have_no_name():
    did, h = make()
    seen = []
    _, key, _, asked = watched(h, seen.append)
    assert asked["others"] is True and not asked["wanted"] & set(range(0x30, 0x5B))
    key(RCTRL, True, True), key(RCTRL, False, True), key(ESC, True, True)
    assert did == [] and seen == []
    key(RCTRL, True), key(RCTRL, False), key(OTHER, True), key(ESC, True)
    assert did == ["tap"] and seen == [OTHER, ESC]


def test_two_unnamed_keys_are_counted():
    did, h = make()
    h.press(OTHER), h.press(OTHER), h.release(OTHER)       # one of them is still down
    h.press(RCTRL)
    assert h.state == "spoiled"
    h.release(RCTRL), h.release(OTHER), h.release(OTHER)
    h.press(RCTRL)
    assert h.state == "waiting"


def test_a_press_that_arrives_long_after_it_happened_starts_nothing():
    did, h = make()
    _, key, _, _ = watched(h)
    key(RCTRL, True, False, 3.0), key(RCTRL, False, False, 2.0)      # the app was stuck meanwhile
    assert did == [] and h.state == "up"


def test_losing_the_key_watcher_lets_go_of_everything():
    did, h = make()
    k, key, lost, _ = watched(h)
    key(RCTRL, True)
    Timer.last.fire()
    lost()
    assert did == ["start", "abort"] and h.state == "up" and not k.down
