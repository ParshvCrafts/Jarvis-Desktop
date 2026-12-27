"""Voice: ties ears, recognition and mouth to the conversation.

phase: loading, off, ready, listening, command (the command key is down), transcribing, waiting (the
assistant is thinking), speaking, paused (the GPU was needed elsewhere). on_phase runs on voice threads: the UI must queue
it onto its own thread."""
from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..config import Config
from . import models, stt, tts
from .audio import RATE
from .ears import COMMAND, Ears, Listening
from .text import clean_transcript, sounds_unfinished

log = logging.getLogger("desk.voice")
ACK_AFTER_S = 2.5             # a spoken turn with no reply by then gets a short acknowledgement
ACKS = ("One moment.", "Checking.", "Just a second.")
WARM_EVERY_S = 1.5
ACTIVE = ("loading", "listening", "command", "transcribing", "waiting", "speaking")


class Voice:
    def __init__(self, cfg: Config, models_dir: Path, send: Callable[[str], None], on_phase: Callable[[str], None],
                 wake_enabled: Callable[[], bool], strict: Callable[[], bool] = lambda: False,
                 yielding: Callable[[], bool] = lambda: False):
        self.cfg, self.models_dir, self.send, self.on_phase = cfg, models_dir, send, on_phase
        self.wake_enabled, self.strict = wake_enabled, strict     # strict: a fullscreen app is up
        self.yielding = yielding                                      # another app is recording: hear nothing
        self.on_command: Callable = lambda text, turn: None           # the words said with the command key
        self.command_vocab: Callable[[], str] = lambda: ""            # what those words may be, for their spelling
        self.void: Listening | None = None                            # a command that turned out to be a shortcut
        self.commanding = False
        self.warming = threading.Lock()                               # one warm-up loop at a time
        self.phase, self.why_off = "loading", ""
        self.stt = self.mouth = self.ears = None
        self.heard_at = 0.0
        self.resumed = False                                          # one "keep listening" per utterance
        self.by_wake = False                                          # this utterance opens with the wake phrase
        self.reply_id = 0
        self.acks = 0
        self.alarm_lock = threading.Lock()
        self.models_lock = threading.Lock()                           # unload and reload (GPU governor)
        self.room_now: Callable[[], bool] = lambda: True              # set by the governor: memory to reload now?
        self.uses_gpu = False
        self.stops = 0

    def _set(self, phase: str) -> None:
        self.phase = phase
        try:
            self.on_phase(phase)
        except Exception:  # noqa: BLE001
            log.exception("on_phase failed")

    # --- models --------------------------------------------------------------------------------------------
    def _speech_models(self) -> None:
        self.stt = stt.make(self.cfg, self.models_dir)
        log.info("speech recognition: %s", self.stt.where)
        self.mouth = tts.Mouth(tts.make(self.cfg, self.models_dir), self.cfg.voice.wake_name)
        log.info("speech: %s", self.mouth.engine.where)
        self.uses_gpu = self.stt.on_gpu or self.mouth.engine.on_gpu

    def _make_ears(self) -> Ears:
        v = self.cfg.voice
        return Ears(self._woke, self._heard, self._nothing,
                    lambda: self.phase not in ("paused", "loading") and self.wake_enabled(),
                    talking=lambda: (m := self.mouth) is not None and m.audible(),
                    naming=lambda: (m := self.mouth) is not None and m.names_wake(),
                    confirm=self._check_wake if v.stt == "whisper" else None, strict=lambda: self.strict(),
                    yielding=lambda: self.yielding(),
                    wake_model=v.wake_model, helper_dir=self.models_dir / "wake",
                    clips=self.models_dir.parent / "clips" if v.keep_clips else None)

    def load(self) -> None:
        """Load the models, then open the mic. Any failure leaves typing working and says why."""
        def run():
            t = time.time()
            box: dict = {}

            def ears():                                    # CPU work, alongside the speech models
                try:
                    box["ears"] = self._make_ears()
                except Exception as e:  # noqa: BLE001  raised below, on the loading thread
                    box["error"] = e
            side = threading.Thread(target=ears, daemon=True, name="voice-load-ears")
            try:
                models.use_cuda_wheels()                   # before anything loads onnxruntime
                side.start()
                self._speech_models()
                side.join()
                if "error" in box:
                    raise box["error"]
                self.ears = box["ears"]
                self.ears.start()                          # the mic opens once it can also be answered
            except Exception as e:  # noqa: BLE001
                log.exception("voice failed to load")
                self.why_off = ("voice is not installed (see docs/install.md)" if isinstance(e, ImportError)
                                else f"{type(e).__name__}: {e}"[:160])
                self._set("off")
                return
            log.info("voice ready in %.1fs", time.time() - t)
            self._set("ready")
        threading.Thread(target=run, daemon=True, name="voice-load").start()

    @property
    def ready(self) -> bool:
        return self.phase not in ("loading", "off", "paused")

    def level(self) -> float:
        """0..1: your voice while listening, the assistant's while speaking."""
        if self.phase in ("listening", "command") and self.ears is not None:
            return self.ears.level
        m = self.mouth
        return m.level() if self.phase == "speaking" and m is not None else 0.0

    def warm(self) -> None:
        """Get the GPU ready in the background, and keep it so while you talk."""
        def run():
            try:
                while (engine := self.stt) is not None:
                    engine.warm()
                    time.sleep(WARM_EVERY_S)
                    if self.phase not in ("listening", "command"):
                        return
            except Exception:  # noqa: BLE001  only speed is lost
                log.debug("warm-up failed", exc_info=True)
            finally:
                self.warming.release()
        if self.uses_gpu and self.warming.acquire(blocking=False):
            threading.Thread(target=run, daemon=True, name="warm").start()

    def unload(self) -> None:
        """GPU governor: give the video memory back (a game needs it). The ears stay, muted."""
        with self.models_lock:
            if self.phase != "ready" or self.mouth is None:
                return
            self._set("paused")
            self.ears.cancel()
            mouth, self.mouth, self.stt = self.mouth, None, None
        mouth.stop()
        mouth.pool.shutdown(wait=False, cancel_futures=True)
        del mouth
        gc.collect()
        log.info("voice models unloaded (the GPU is busy)")

    def reload(self) -> None:
        """GPU governor, or push-to-talk with room: load the models again. A failure stays paused, so the governor
        tries again later."""
        def run():
            with self.models_lock:
                if self.phase != "paused":
                    return
                self._set("loading")
                try:
                    self._speech_models()
                except Exception:  # noqa: BLE001  for example out of memory after all
                    log.exception("voice reload failed; staying paused")
                    self.stt = self.mouth = None
                    gc.collect()                                      # a half-loaded model holds memory
                    self._set("paused")
                    return
                self._set("ready")
        threading.Thread(target=run, daemon=True, name="voice-reload").start()

    # --- control ------------------------------------------------------------------------------------------
    def talk_key(self) -> None:
        """Push-to-talk: start listening; pressed while listening, done talking; while speaking, interrupt."""
        if self.phase == "paused":
            if self.room_now():
                self.reload()
            return
        if not self.ready:
            return
        if self.phase == "listening":
            self.ears.finish()
            return
        self.ears.listen("push-to-talk")

    def command_down(self, hold: bool = True, turn=None) -> str:
        """The command key: listen until command_up(), or (hold=False) until you stop talking. Returns why not, or "".
        turn comes back with the words: by then you may have pressed the key again."""
        if self.yielding():
            return "Another app is recording."
        if self.phase == "paused":
            if self.room_now():
                self.reload()
                return "The voice is loading. Try again in a few seconds."
            return "The voice is paused while the GPU is busy. Type > and the command in the panel."
        if not self.ready:
            return "The voice is still loading." if self.phase == "loading" else "The voice is off."
        self.ears.listen(COMMAND, hold=hold, turn=turn)
        return "" if self.phase == "command" else "The voice is busy. Try again."

    def follow(self, turn=None) -> None:
        """You asked for something that needs one more word (which number?): listen for it without the wake word."""
        if self.ready and self.phase in ("ready", "waiting") and not self.yielding():
            self.ears.listen(COMMAND, turn=turn)

    def command_up(self) -> None:
        if self.phase == "command":
            self.ears.finish()

    def command_cancel(self) -> None:
        if self.phase == "command":
            self.ears.cancel()
            self.void = self.ears.now                                 # a shortcut: a question before it still counts
            self.commanding = False
            self._set("ready")

    def settle(self) -> None:
        """The turn was answered on the screen: nothing will be spoken."""
        if self.phase == "waiting":
            self._set("ready")

    def stop(self) -> None:
        self.stops += 1                                               # words still being transcribed are dropped
        if self.ready and (m := self.mouth) is not None:
            m.stop()
            self.commanding = False
            self.ears.cancel()
            self.ears.deaf(0.3)
            self._set("ready")

    def hush(self, rid: int) -> None:
        """This speech is not needed any more. Unlike stop(), it ends nothing else: not a later speech either."""
        if rid and rid == self.reply_id and self.phase == "speaking" and (m := self.mouth) is not None:
            m.stop()

    def close(self) -> None:
        if self.ears is not None:
            self.ears.stop()

    def say(self, text: str) -> int:
        """Speak a whole text. Returns its number for hush(), 0 when it is not spoken."""
        out = self.reply_stream()
        if out is None:
            return 0
        rid = self.reply_id
        out.feed(text)
        out.close()
        return rid

    def alarm(self, text: str) -> None:
        """A timer rang: a chime and the words. One that came due while the app was off rings at start, before voice
        has loaded, so it waits up to 90 s; it also waits while you talk or a reply plays, and alarms take turns."""
        def run():
            with self.alarm_lock:
                deadline = time.time() + 90
                while self.phase in ACTIVE and time.time() < deadline:
                    time.sleep(0.5)
                if self.ready and (m := self.mouth) is not None:
                    m.chime("wake")
                    self.say(text)
                    while self.phase == "speaking" and time.time() < deadline + 60:   # the next one waits
                        time.sleep(0.25)
        threading.Thread(target=run, daemon=True, name="alarm").start()

    def reply_stream(self) -> tts.SpeechStream | None:
        """Speak a reply while it arrives: feed() pieces, close() at the end. None when voice is off."""
        if not self.models_lock.acquire(blocking=False):            # the governor is at work: not spoken
            return None
        try:
            m = self.mouth
            if not self.ready or m is None or self.phase == "command":      # your key is down: the reply stays text
                return None
            self.reply_id += 1
            rid = self.reply_id
            self._set("speaking")                                     # under the lock: unload now waits
        finally:
            self.models_lock.release()

        def done():
            self.ears.deaf(0.3)                                       # the room's echo
            if rid == self.reply_id and self.phase == "speaking":
                self._set("ready")
        return m.stream(done)

    # --- callbacks from the ears thread --------------------------------------------------------------------
    def _check_wake(self, audio: np.ndarray) -> tuple[bool, str] | None:
        """The second stage of the wake word; None when recognition is not free."""
        if self.phase not in ("ready", "waiting") or not self.models_lock.acquire(blocking=False):
            return None
        try:
            engine = self.stt
        finally:
            self.models_lock.release()
        return None if engine is None else engine.has_wake(audio)

    def _woke(self, why: str) -> None:
        """Claims the models under the lock (without waiting: the ears thread must not stall) so the governor cannot
        unload them between this check and "listening"."""
        if not self.models_lock.acquire(blocking=False):
            self.ears.cancel()
            return
        try:
            m = self.mouth
            if m is None or self.stt is None or not self.ready:
                self.ears.cancel()
                return
            self.resumed = False
            self.by_wake = why == "wake word"
            self.commanding = why == COMMAND
            self._set("command" if self.commanding else "listening")
        finally:
            self.models_lock.release()
        m.stop()                                                      # you interrupt: you win
        if not self.commanding:
            m.chime("wake")
        self.warm()

    def _nothing(self) -> None:
        about = self.ears.heard or self.ears.now
        if self._newer(about):
            return
        self.commanding = False
        self._set("ready")
        if about.why == COMMAND:
            self.on_command("", about.turn)

    def _newer(self, about: Listening) -> bool:
        """You pressed the command key since: that one counts, and what came before must not touch it."""
        now = self.ears.now
        return now is not about and now.why == COMMAND and now is not self.void

    def _heard(self, audio: np.ndarray, by_silence: bool = False) -> None:
        engine, mouth = self.stt, self.mouth                          # this turn keeps its own references
        if mouth is None or engine is None:                           # unloaded mid-utterance
            self.ears.cancel()
            self._set("paused" if self.phase in ("paused", "listening", "command") else self.phase)
            return
        about = self.ears.heard or self.ears.now
        if self._newer(about):
            return
        if about.why == COMMAND:
            self.commanding = False
            self._command(engine, audio, by_silence, about)
            return
        self.heard_at = time.time()
        self._set("transcribing")
        wake_head = self.by_wake                                      # this turn's, before a new wake changes it
        woke, self.ears.woke = self.ears.woke, None
        frames, stops = self.ears.last, self.stops

        def run():
            try:
                text = clean_transcript(engine.transcribe(audio, wake_head=wake_head), self.cfg.voice.wake_name)
            except Exception:  # noqa: BLE001
                log.exception("transcription failed")
                text = ""
            log.info("transcribed %.1fs of audio in %.2fs: %d characters", len(audio) / RATE,
                     time.time() - self.heard_at, len(text))
            if stops != self.stops or self._newer(about):
                return
            if not text:
                self.ears.false_wake(woke, frames)
                mouth.chime("error")
                self._set("ready")
                return
            if by_silence and not self.resumed and self.cfg.voice.language == "en" and sounds_unfinished(text):
                self.resumed = True
                log.info("sounds unfinished; listening on")
                self.ears.resume()
                self._set("listening")
                return
            self.resumed = False
            mouth.chime("done")
            self._set("waiting")
            self.send(text)
            self._ack_later(self.reply_id)
        threading.Thread(target=run, daemon=True, name="stt").start()

    def _command(self, engine, audio: np.ndarray, by_silence: bool, about: Listening) -> None:
        """These words go to on_command and nowhere else: never to the model."""
        self._set("transcribing")
        t = time.time()

        def run():
            try:
                text = clean_transcript(engine.command(audio, self.command_vocab()), self.cfg.voice.wake_name)
            except Exception:  # noqa: BLE001
                log.exception("transcription failed")
                text = ""
            log.info("command: %.1fs of audio in %.2fs", len(audio) / RATE, time.time() - t)
            if self._newer(about):
                return
            if by_silence and not self.resumed and sounds_unfinished(text) and self.phase == "transcribing":
                self.resumed = self.commanding = True                 # "scroll down and ..." with a pause: hear you out
                self.ears.resume()
                self._set("command")
                return
            if self.phase == "transcribing":
                self._set("ready")
            self.on_command(text, about.turn)
        threading.Thread(target=run, daemon=True, name="stt").start()

    def _ack_later(self, rid: int) -> None:
        """A turn with tools can take several seconds: say a short "one moment" so you know you were heard. The reply
        cuts it off when it starts."""
        def run():
            time.sleep(ACK_AFTER_S)
            if self.phase == "waiting" and self.reply_id == rid and (m := self.mouth) is not None:
                self.acks += 1
                m.speak(ACKS[self.acks % len(ACKS)])
        threading.Thread(target=run, daemon=True, name="ack").start()
