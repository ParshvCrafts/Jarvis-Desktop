import pytest

from jarvis.win.hotkeys import ALT, CTRL, LATE_S, Hotkeys, parse


def test_ctrl_alt_j_by_key_code_fires_once_per_press():
    hits = []
    k = Hotkeys({(frozenset({CTRL, ALT}), 0x4A): lambda: hits.append(1)})
    for vk in (0xA2, 0xA4, 0x4A, 0x4A, 0x4A):          # left ctrl, left alt, J + auto-repeat
        k.press(vk)
    assert hits == [1]
    k.release(0x4A)
    k.press(0x4A)
    assert hits == [1, 1]


def test_j_alone_or_with_other_modifiers_does_not_fire_and_callbacks_cannot_kill_the_hook():
    k = Hotkeys({(frozenset({CTRL, ALT}), 0x4A): lambda: 1 / 0})
    k.press(0x4A)
    k.release(0x4A)
    k.press(0xA0)                                      # shift
    k.press(0x4A)
    k.release(0xA0)
    k.release(0x4A)
    k.press(0x11)
    k.press(0x12)
    k.press(0x4A)                                      # ZeroDivisionError is logged, not raised


def test_an_old_press_is_dropped_and_a_lost_watcher_leaves_nothing_held():
    hits = []
    k = Hotkeys({(frozenset({CTRL}), 0x4A): lambda: hits.append(1)})
    k.key(0xA2, True)
    k.key(0x4A, True, age=LATE_S + 0.1)
    assert hits == []
    k.lost()
    k.key(0x4A, True)                                  # without this, J alone would count as Ctrl+J
    assert hits == []


def test_only_the_keys_of_the_shortcuts_are_asked_for():
    asked = []
    Hotkeys({parse("ctrl+alt+j"): print}).watcher(make=lambda wanted, *a, **kw: asked.append((wanted, kw)))
    asked, kw = asked[0]
    assert kw == {}                                    # without voice control nothing is said about other keys
    assert 0x4A in asked and 0xA2 in asked and not asked & (set(range(0x30, 0x5B)) - {0x4A})


def test_a_key_combination_from_the_settings():
    assert parse("ctrl+alt+j") == parse("Alt + Ctrl + J") != parse("ctrl+alt+k")
    for bad in ("", "j", "ctrl+", "ctrl+alt+nope"):
        with pytest.raises(ValueError):
            parse(bad)
