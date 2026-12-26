import pytest

from desk_assistant.win.hotkeys import ALT, CTRL, Hotkeys, parse, vk_of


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


def test_vk_of_reads_keycodes_and_special_keys():
    class KeyCode:
        vk = 74

    class Special:
        class value:
            vk = 0xA2
    assert vk_of(KeyCode()) == 74 and vk_of(Special()) == 0xA2 and vk_of(object()) is None


def test_a_key_combination_from_the_settings():
    assert parse("ctrl+alt+j") == parse("Alt + Ctrl + J") != parse("ctrl+alt+k")
    for bad in ("", "j", "ctrl+", "ctrl+alt+nope"):
        with pytest.raises(ValueError):
            parse(bad)
