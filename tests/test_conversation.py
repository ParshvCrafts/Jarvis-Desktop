"""The conversation: turns, approval cards and speech, with a real panel (offscreen) and fake model and voice."""
import threading
import time

import pytest

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication

from jarvis.core.gate import Card
from jarvis.ui.conversation import Conversation, card_reply
from jarvis.ui.panel import Panel

app = QApplication.instance() or QApplication([])


class Stream:
    def __init__(self):
        self.text, self.closed = "", False

    def feed(self, piece):
        self.text += piece

    def close(self):
        self.closed = True


class Speak:
    def __init__(self):
        self.said, self.streams, self.alarms, self.hushed = [], [], [], []

    def say(self, text):
        self.said.append(text)
        return len(self.said)

    def alarm(self, text):
        self.alarms.append(text)

    def hush(self, rid):
        self.hushed.append(rid)

    def reply_stream(self):
        self.streams.append(Stream())
        return self.streams[-1]


def pump(until, secs=3.0):
    end = time.time() + secs
    while not until() and time.time() < end:
        app.processEvents()
        time.sleep(0.005)
    assert until()


def make(ask=lambda text, on_text, cancel, spoken: "", **kw):
    panel = Panel(lambda t: None, lambda: None, lambda: ("ready", "up"))
    speak = Speak()
    return Conversation(panel, ask, speak=speak, **kw), speak


def card(text="Send it", id="c1"):
    return Card(id, text, threading.Event())


def streaming(*pieces):
    def ask(text, on_text, cancel, spoken):
        for p in pieces:
            on_text(p)
        return "".join(pieces)
    return ask


@pytest.mark.parametrize("text,want", [
    ("approve", "approve"), ("Approve it.", "approve"), ("yes, approve", "approve"), ("deny", "deny"),
    ("No, deny that!", "deny"), ("yes", ""), ("ok", ""), ("don't approve", ""), ("approve the budget email", "")])
def test_only_a_bare_approve_or_deny_decides_a_card(text, want):
    assert card_reply(text) == want


def test_a_typed_turn_streams_to_the_panel_and_is_not_spoken():
    convo, speak = make(streaming("Hello ", "there."))
    convo.send("hi")
    pump(lambda: not convo.panel.stop_btn.isEnabled())
    assert "Hello there." in convo.panel.transcript()
    assert speak.streams == [] and speak.said == []


def test_a_spoken_turn_is_spoken_while_it_arrives():
    convo, speak = make(streaming("Hello ", "there."))
    convo.send_spoken("hi")
    pump(lambda: speak.streams and speak.streams[0].closed)
    assert speak.streams[0].text == "Hello there." and speak.said == []


def test_a_local_answer_never_reaches_the_model():
    asked = []
    convo, _ = make(lambda *a: asked.append(a) or "", fast=lambda t: "Paused." if t == "pause" else None)
    convo.send("pause")
    pump(lambda: "Paused." in convo.panel.transcript())
    assert asked == []


def test_a_replaced_turn_cannot_write_into_the_next_reply():
    gate, first = threading.Event(), {}

    def ask(text, on_text, cancel, spoken):
        if text == "one":
            first["cancel"] = cancel
            gate.wait(3)
            on_text("LATE")
            return "LATE"
        on_text("second answer")
        return "second answer"
    convo, _ = make(ask)
    convo.send("one")
    convo.send("two")
    assert first["cancel"].is_set()
    gate.set()
    pump(lambda: not convo.panel.stop_btn.isEnabled())
    for _ in range(20):
        app.processEvents()
        time.sleep(0.005)
    assert "second answer" in convo.panel.transcript() and "LATE" not in convo.panel.transcript()


def test_a_failure_is_shown_and_cleared_by_the_next_good_turn():
    fail = {"on": True}

    def ask(text, on_text, cancel, spoken):
        if fail["on"]:
            raise RuntimeError("groq: the key was refused")
        on_text("fine")
        return "fine"
    convo, _ = make(ask)
    convo.send("hi")
    pump(lambda: convo.trouble)
    assert "the key was refused" in convo.panel.transcript() and not convo.panel.stop_btn.isEnabled()
    fail["on"] = False
    convo.send("hi")
    pump(lambda: convo.trouble == "")


def test_approve_by_button_by_text_and_deny_by_voice():
    for how, want in (("button", "approve"), ("text", "approve"), ("voice", "deny")):
        convo, _ = make()
        c = card()
        convo._card(c)
        if how == "button":
            convo.decide(c.id, "approve")
        elif how == "text":
            convo.send("approve")
        else:
            convo.send_spoken("no, deny")
        assert c.decision == want and c.decided.is_set() and convo.pending_card() is None, how


def test_a_long_card_cannot_be_approved_by_voice_but_can_be_denied():
    convo, _ = make()
    c = card("x" * 301)
    convo._card(c)
    convo.send_spoken("approve")
    assert not c.decision and "too long to approve by voice" in convo.panel.transcript()
    convo.send_spoken("deny")
    assert c.decision == "deny"


def test_an_answered_card_is_not_read_to_the_end_but_other_speech_goes_on():
    convo, speak = make()
    convo.spoken_at = time.time()
    first, second = card(), card(id="c2")
    convo._card(first)
    convo._card(second)
    convo.decide(first.id, "approve")                      # the second one is being read now
    assert speak.hushed == []
    convo.decide(second.id, "approve")
    assert speak.hushed == [2]


def test_a_card_that_ran_out_is_closed_and_a_late_approve_changes_nothing():
    convo, _ = make()
    c = card()
    convo._card(c)
    c.settle("expired")
    convo._closed(c)
    convo.decide(c.id, "approve")
    assert c.decision == "expired" and "nothing was done" in convo.panel.transcript()


def test_a_withdrawn_card_never_appears():
    convo, _ = make()
    c = card()
    c.settle("withdrawn")
    convo._card(c)
    assert convo.waiting == {}


def test_approve_with_no_card_waiting_is_an_ordinary_message():
    asked = []
    convo, _ = make(lambda text, *a: asked.append(text) or "ok")
    convo.send("approve")
    pump(lambda: asked == ["approve"])


def test_a_timer_shows_and_sounds():
    convo, speak = make()
    convo._alarm("Your timer is done.")
    assert speak.alarms == ["Your timer is done."] and "Your timer is done." in convo.panel.transcript()
