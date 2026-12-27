import pytest

from jarvis.control import keys


@pytest.fixture
def sent(monkeypatch):
    got = []
    monkeypatch.setattr(keys, "_send", lambda events: got.append([(e.body.key.vk, e.body.key.scan, bool(e.body.key.flags & 2)) for e in events]) or True)
    return got


def test_a_chord_goes_down_and_up_in_one_piece(sent):
    keys.chord(ord("P"), keys.CTRL, keys.SHIFT)
    assert sent == [[(0x11, 0, False), (0x10, 0, False), (0x50, 0, False), (0x50, 0, True), (0x10, 0, True), (0x11, 0, True)]]


def test_text_is_sent_as_characters_and_an_emoji_as_its_two_halves(sent):
    keys.write("a\U0001F600")
    assert [s for _, s, up in sent[0] if not up] == [0x61, 0xD83D, 0xDE00]


@pytest.mark.parametrize("text", ["a\nb", "a\rb", "\t", "", "a\u2028b", "\x1b"])
def test_nothing_that_could_send_or_leave_the_field_is_typed(sent, text):
    with pytest.raises(ValueError):
        keys.write(text)
    assert sent == []
