"""The conversation on the UI side: one turn at a time on a worker thread, approval cards, and speech for the turns you
spoke. What it looks like lives in panel.py and theme.py."""
from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, Signal, Slot

from ..core.gate import Card
from ..skills.fastpath import Quiet
from .panel import Panel

log = logging.getLogger("desk.ui")
VOICE_CARD = 300          # a card longer than this is only read in part, so "approve" by voice is refused
CARD_YES = re.compile(r"^\s*(?:yes[\s,]*)?approve(?: it| that)?[\s.!]*$", re.I)      # only these words: a "yes" or
CARD_NO = re.compile(r"^\s*(?:no[\s,]*)?deny(?: it| that)?[\s.!]*$", re.I)           # "ok" may answer something else
OUTCOME = {"approve": "approved", "deny": "denied: nothing was done", "expired": "no answer in time: nothing was done",
           "withdrawn": "withdrawn: nothing was done"}


def card_reply(text: str) -> str:
    """A bare "approve" or "deny" while a card is waiting decides that card, without a model turn."""
    return "approve" if CARD_YES.match(text) else "deny" if CARD_NO.match(text) else ""


class Bus(QObject):
    """Hand-off from worker threads to the UI thread. Turn signals carry the turn's number, so a cancelled turn's late
    pieces are dropped instead of landing in the next reply."""
    delta = Signal(int, str)
    done = Signal(int, str)
    failed = Signal(int, str)
    card = Signal(object)
    closed = Signal(object)
    alarm = Signal(str)
    notice = Signal(str)                                   # something you should know, shown but not spoken
    stopped = Signal()                                     # the stop key
    voice = Signal(str)                                    # voice phase
    heard = Signal(str)                                    # a transcript to send as a spoken turn
    summon = Signal(str)


class Conversation(QObject):
    """Lives on the UI thread; ask(text, on_text, cancel, spoken) runs on a worker."""

    def __init__(self, panel: Panel, ask: Callable[..., str], speak=None,
                 fast: Callable[[str], str | None] = lambda t: None, bus: Bus | None = None):
        super().__init__()
        self.panel, self.ask, self.speak, self.fast = panel, ask, speak, fast
        self.bus = bus or Bus()
        for signal, slot in ((self.bus.delta, self._delta), (self.bus.done, self._done), (self.bus.failed, self._failed),
                             (self.bus.card, self._card), (self.bus.closed, self._closed), (self.bus.alarm, self._alarm),
                             (self.bus.heard, self.send_spoken), (self.bus.notice, self._notice),
                             (self.bus.stopped, self.stop)):
            signal.connect(slot, Qt.ConnectionType.QueuedConnection)
        panel.on_card = self.decide
        self.waiting: dict[str, Card] = {}
        self.turn = 0
        self.cancel = threading.Event()
        self.spoken = self.spoke = False                   # this turn was spoken; some of its reply was already said
        self.voice_out = None                              # the speech stream of the reply in progress
        self.spoken_at = 0.0
        self.reading = ("", 0)                             # the card being read to you, and the number of that speech
        self.trouble = ""                                  # why the last turn failed, until one works

    # --- turns ---------------------------------------------------------------------------------------------
    @Slot(str)
    def send_spoken(self, text: str) -> None:
        self.send(text, spoken=True)

    def send(self, text: str, spoken: bool = False) -> None:
        self.panel.last_used = time.time()
        if spoken:
            self.spoken_at = time.time()
        if (decision := card_reply(text)) and (card := self.pending_card()):
            self.panel.add("You", text, spoken)
            if decision == "approve" and spoken and len(card.text) > VOICE_CARD:
                self._tell("That one is too long to approve by voice, because you only heard part of it. Read it on "
                           "the panel and press Approve, or say deny.")
                return
            self.decide(card.id, decision)
            return
        self.cancel.set()                                  # a new message replaces any running turn
        self.turn += 1
        turn, cancel = self.turn, threading.Event()
        self._end_speech()
        self.cancel, self.spoken, self.spoke = cancel, spoken, False
        self.panel.add("You", text, spoken)
        self.panel.busy(True)

        def on_text(piece: str) -> None:
            if not cancel.is_set():
                self.bus.delta.emit(turn, piece)

        def run() -> None:
            try:
                if cancel.is_set():                        # Stop came before the words were looked at
                    return
                quick = self.fast(text)
                if quick is not None:
                    if isinstance(quick, Quiet) and turn == self.turn:       # not over a newer question
                        self.spoken = False
                        if self.speak:
                            self.speak.settle()
                        if quick.then:
                            quick.then()
                    on_text(quick)
                    self.bus.done.emit(turn, quick)
                    return
                self.bus.done.emit(turn, self.ask(text, on_text, cancel, spoken))
            except Exception as e:  # noqa: BLE001  shown in plain words
                log.warning("turn failed: %s", e, exc_info=not isinstance(e, RuntimeError))
                self.bus.failed.emit(turn, str(e) or type(e).__name__)
        threading.Thread(target=run, daemon=True, name=f"turn-{turn}").start()

    @Slot()
    def stop(self) -> None:
        self.cancel.set()
        self._end_speech()
        self.panel.busy(False)

    def recently_spoken(self) -> bool:
        return time.time() - self.spoken_at < 600

    def _tell(self, text: str) -> None:
        self.panel.add("Assistant", text)
        if self.speak and self.recently_spoken():
            self.speak.say(text)

    def _end_speech(self) -> None:
        """Close the reply's speech stream whatever happened to the turn: an open one keeps its player waiting."""
        out, self.voice_out = self.voice_out, None
        if out is not None:
            out.close()

    @Slot(int, str)
    def _delta(self, turn: int, piece: str) -> None:
        if turn != self.turn or self.cancel.is_set():
            return
        self.panel.stream(piece)
        if self.spoken and self.speak:
            if self.voice_out is None and piece.strip():   # speech starts with the first complete sentence
                self.voice_out = self.speak.reply_stream()
            if self.voice_out is not None:
                self.voice_out.feed(piece)
                self.spoke = True

    @Slot(int, str)
    def _done(self, turn: int, reply: str) -> None:
        if turn != self.turn:
            return
        stopped = self.cancel.is_set()
        self.trouble = "" if reply else self.trouble
        if not reply:
            self.panel.add("Notice", "Stopped" if stopped else "No reply came back. Try asking again.")
        self.panel.busy(False)
        self._end_speech()
        if self.spoken and self.speak and not stopped and not self.spoke:
            self.speak.say(reply or "No reply came back.")

    @Slot(int, str)
    def _failed(self, turn: int, why: str) -> None:
        if turn != self.turn:
            return
        self.trouble = why
        self.panel.add("Notice", f"Couldn't answer: {why}")
        self.panel.busy(False)
        self._end_speech()
        if self.spoken and self.speak:
            self.speak.say("I couldn't answer. The reason is on the panel.")

    # --- approval cards --------------------------------------------------------------------------------------
    def pending_card(self) -> Card | None:
        """The newest card still waiting."""
        return next((c for c in reversed(self.waiting.values()) if not c.decision), None)

    @Slot(object)
    def _card(self, card: Card) -> None:
        if card.decision:                                  # withdrawn before it reached the screen
            return
        self.waiting[card.id] = card
        self.panel.add_card({"card_id": card.id, "text": card.text})
        self.panel.pop(focus=False)
        if self.speak and self.recently_spoken():
            self._end_speech()                             # the reply so far is done; what follows opens a new stream
            self.reading = card.id, self.speak.say(
                f"Approval needed. {card.text}. Say approve or deny." if len(card.text) <= VOICE_CARD else
                f"Approval needed. {card.text[:200]} ... and it goes on. Read it on the panel and press Approve there, "
                "or say deny.")

    def _read_enough(self, card_id: str) -> None:
        if self.speak and self.reading[0] == card_id:
            self.speak.hush(self.reading[1])

    def decide(self, card_id: str, decision: str) -> None:
        card = self.waiting.pop(card_id, None)
        if card is not None:
            card.settle(decision)
            self._read_enough(card_id)
            self.panel.card_state(card_id, OUTCOME[card.decision])

    @Slot(object)
    def _closed(self, card: Card) -> None:
        self.waiting.pop(card.id, None)
        self._read_enough(card.id)
        self.panel.card_state(card.id, OUTCOME[card.decision])

    @Slot(str)
    def _notice(self, text: str) -> None:
        self.panel.add("Notice", text)
        self.panel.pop(focus=False)

    @Slot(str)
    def _alarm(self, text: str) -> None:
        self.panel.add("Assistant", text)
        self.panel.pop(focus=False)
        if self.speak:
            self.speak.alarm(text)
