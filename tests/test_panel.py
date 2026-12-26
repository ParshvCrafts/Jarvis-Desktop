"""The redesigned panel: the bugs it replaced, its states, and its theme switch."""
import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from desk_assistant.ui import theme as th
from desk_assistant.ui.panel import Card, Panel, Reply

app = QApplication.instance() or QApplication([])


class Prefs(dict):
    def set(self, k, v):
        self[k] = v


def panel(**kw):
    kw.setdefault("status_text", lambda: ("online", "up"))
    return Panel(kw.pop("on_send", lambda t: None), kw.pop("on_stop", lambda: None), **kw)


def contrast(a: str, b: str) -> float:
    def lum(c):
        ch = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b_ = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in ch]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("t", [th.DARK, th.LIGHT], ids=lambda t: t.name)
def test_every_text_colour_is_readable(t):
    for fg, bg in ((t.text, t.surface), (t.text, t.raised), (t.muted, t.surface), (t.muted, t.raised),
                   (t.on_accent, t.accent)):
        assert contrast(fg, bg) >= 4.5, (t.name, fg, bg)
    assert contrast(t.accent, t.raised) >= 1.8                                # never the only cue: the text says it


def test_a_card_after_a_bullet_list_is_its_own_block():
    """The old panel drew the card inside the previous reply's last bullet."""
    p = panel()
    p.add("You", "hi")
    p.add("Assistant", "- one\n- two")
    p.add_card({"card_id": "a" * 12, "text": "Send it"})
    assert [type(r).__name__ for r in p.rows] == ["Said", "Reply", "Card"]
    assert "Send it" not in p.rows[1].toPlainText()
    assert not p.rows[0].label.font().bold()                                  # what you typed is never turned bold


def test_untrusted_text_is_never_html():
    p = panel()
    p.add("You", "<b>x</b>")
    p.add_card({"card_id": "b" * 12, "text": "<img src=http://evil/x.png> <a href='jarvis:approve'>ok</a>"})
    assert "<b>x</b>" in p.transcript() and "<img" in p.transcript()
    assert all(lab.textFormat() == Qt.TextFormat.PlainText for lab in (p.rows[0].label, p.rows[1].body))


def test_enter_sends_shift_enter_does_not_and_stop_gives_way_to_send():
    sent = []
    p = panel(on_send=sent.append)
    QTest.keyClicks(p.input, "one")
    QTest.keyClick(p.input, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClicks(p.input, "two")
    assert sent == [] and p.send_btn.isEnabled()
    p.busy(True)
    assert p.stop_btn.isHidden() and not p.send_btn.isHidden()                # typing over a running turn: send wins
    QTest.keyClick(p.input, Qt.Key.Key_Return)
    assert sent == ["one\ntwo"] and p.input.toPlainText() == ""
    assert not p.stop_btn.isHidden() and p.send_btn.isHidden()                # still busy, nothing typed: Stop


def test_a_reply_that_grows_while_a_card_lands_under_it_keeps_its_text():
    p = panel()
    p.stream("First ")
    p.stream("part")
    p.add_card({"card_id": "c" * 12, "text": "ok?"})
    p.busy(False)
    assert isinstance(p.rows[0], Reply) and p.rows[0].toPlainText() == "First part"
    assert isinstance(p.rows[1], Card)


def test_switching_theme_keeps_the_conversation_the_draft_and_the_card():
    prefs = Prefs()
    p = panel(prefs=prefs)
    p.add("You", "hi", True)
    p.add("Assistant", "**hello**")
    p.add_card({"card_id": "d" * 12, "text": "ok?"})
    p.input.setPlainText("draft")
    before = p.transcript()
    p.set_theme("light")
    app.processEvents()
    assert p.theme is th.LIGHT and prefs["theme"] == "light"
    assert p.transcript() == before and p.input.toPlainText() == "draft" and p.rows[0].spoken
    decided = []
    p.on_card = lambda *a: decided.append(a)
    p.rows[2].approve.click()
    assert decided == [("d" * 12, "approve")]


def test_the_state_word_and_a_lost_link():
    now = {"link": ("reconnecting…", "reconnecting"), "s": "listening"}
    p = panel(status_text=lambda: now["link"], state_fn=lambda: now["s"])
    assert p.status.text() == "Reconnecting…"
    now["link"] = ("online · voice off", "up")
    p._refresh_status()
    assert (p.status.text(), p.detail.text()) == ("Listening", "voice off")


def test_a_hidden_panel_does_not_animate_and_levels_reset():
    p = panel(state_fn=lambda: "listening", level_fn=lambda: 0.5)
    assert not p.frame_timer.isActive()
    p.show()
    assert p.frame_timer.isActive()
    end = time.time() + 2
    while not p.levels and time.time() < end:
        app.processEvents()
    assert p.levels and max(p.levels) == 0.5
    p.hide()
    assert not p.frame_timer.isActive()


def test_signal_line_is_flat_at_rest_and_follows_the_sound():
    assert set(th.signal_points("idle", 1.0, [0.9], 300)) == {0.0}
    quiet = max(abs(y) for y in th.signal_points("listening", 1.0, [0.1] * 24, 300))
    loud = max(abs(y) for y in th.signal_points("listening", 1.0, [0.9] * 24, 300))
    assert 0 < quiet < loud <= 1


def test_loudness_maps_a_quiet_room_to_zero_and_speech_to_the_top():
    from desk_assistant.voice.audio import loudness
    assert loudness(0.0) == 0.0 and loudness(10 ** (-60 / 20)) == 0.0
    assert 0.4 < loudness(10 ** (-34 / 20)) < 0.6 and loudness(0.5) == 1.0
