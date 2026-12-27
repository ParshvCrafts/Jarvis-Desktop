"""The microphone: wake word or push-to-talk, then listen until the end of speech.

Missing a wake is the most annoying failure a voice assistant has, and waking by itself is the second. One threshold
trades one for the other, so there are two stages: a score over WAKE_THRESHOLD wakes at once; a score in the gray zone
below it asks local speech recognition whether the name is really in the last two seconds, and wakes only on a yes."""
from __future__ import annotations

import logging
import queue
import sys
import threading
import time
import types
from collections import deque
from collections.abc import Callable
from pathlib import Path

import numpy as np

from . import models
from .audio import (
    AUDIO_LOCK,
    FRAME,
    FRAME_S,
    RATE,
    RESUME_SILENCE_S,
    Endpointer,
    frame_rms,
    loudest_db,
    loudness,
    mic_gain,
    room_level,
    to_wav,
)

log = logging.getLogger("desk.voice")

COMMAND = "command key"       # why the ears listen: these words are for this computer, not for the model
COMMAND_SILENCE_S = 0.6       # a tapped command is short and known: less waiting than in a conversation
HOLD_MAX_S = 15.0             # the command key held: longer than this is a stuck key
WAKE_THRESHOLD = 0.5          # openWakeWord's own default
GRAY_THRESHOLD = 0.12
GRAY_WAIT = 3                 # frames after the first gray score to find the peak (it comes just after the word)
CHECK_FRAMES = 25             # 2 s of audio for the second-stage check
CHECK_EVERY_S = 1.0           # at most one check a second (a TV in the room)
# While the assistant speaks the mic hears it. The wake word stays armed so you can interrupt, but stricter: a high
# score, two frames in a row, no gray zone. A sentence that says the assistant's own name scores 0.99, so the ears are
# deaf during that one.
BARGE_THRESHOLD = 0.8
BARGE_FRAMES = 2
RING = 25                     # frames of recent audio kept
PRE_ROLL = 6                  # 0.48 s of it opens the utterance: the wake fires in the middle of the name, so without
                              # it "Hey Jarvis play lofi" in one breath is heard as "lofi"
ROOM_S, ROOM_EVERY_S = 60.0, 5.0      # the mic gain follows the quiet moments of the last minute
STALL_S = 3.0                 # no audio for this long (unplugged, sleep, device change): reopen the mic
ATTEMPT_END = 0.02            # a run of scores ends under this: one attempt, its peak logged
NEAR_MISS = 0.08              # an attempt peaking this high that did not wake
KEEP_CLIPS = 100              # newest clips kept of each kind, and none older than KEEP_DAYS, when keeping is on
KEEP_DAYS = 14


def import_wake_word():
    """(Model, VAD, its models folder) from openwakeword without scikit-learn. The package imports its trainer for
    custom verifiers, which pulls in sklearn and scipy.stats: 11 of 14 seconds of a cold start, for nothing used
    here. That module is replaced by a stub."""
    name = "openwakeword.custom_verifier_model"
    if name not in sys.modules:
        stub = types.ModuleType(name)

        def train_custom_verifier(*_a, **_k):
            raise RuntimeError("custom verifiers are not available here")
        stub.train_custom_verifier = train_custom_verifier
        sys.modules[name] = stub
    import openwakeword
    from openwakeword.model import Model
    from openwakeword.vad import VAD
    return Model, VAD, Path(openwakeword.__file__).parent / "resources" / "models"


class Listening:
    """One time of listening: what started it and, for a command, the turn it belongs to. Compared by identity."""

    def __init__(self, why: str, turn=None):
        self.why, self.turn = why, turn


class Ears:
    """States: idle (wake word armed if enabled), listening, finishing. on_utterance gets float32 audio and whether
    silence ended it (not push-to-talk)."""

    def __init__(self, on_wake: Callable[[str], None], on_utterance: Callable[[np.ndarray, bool], None],
                 on_nothing: Callable[[], None], wake_enabled: Callable[[], bool],
                 talking: Callable[[], bool] = lambda: False, naming: Callable[[], bool] = lambda: False,
                 confirm: Callable[[np.ndarray], tuple[bool, str] | None] | None = None,
                 strict: Callable[[], bool] = lambda: False, wake_model: str = "hey_jarvis",
                 helper_dir: Path | None = None, clips: Path | None = None, sd=None, wake=None, vad=None,
                 yielding: Callable[[], bool] = lambda: False):
        if sd is None:
            import sounddevice as sd
        custom = wake_model.endswith((".onnx", ".tflite"))
        self.key = Path(wake_model).stem if custom else wake_model
        if wake is None or vad is None:
            Model, VAD, folder = import_wake_word()
            models.fetch_wake(folder, "" if custom else wake_model)
            helpers = models.wake_helpers(helper_dir) if helper_dir and wake_model == "hey_jarvis" else []
            wake = Model(wakeword_models=[wake_model, *helpers], inference_framework="onnx")
            vad = VAD()
        self.sd, self.wake, self.vad = sd, wake, vad
        self.helpers = [k for k in getattr(wake, "models", {}) if k != self.key]       # they only ask for a check
        self.on_wake, self.on_utterance, self.on_nothing = on_wake, on_utterance, on_nothing
        self.wake_enabled, self.talking, self.naming = wake_enabled, talking, naming
        self.yielding = yielding                                       # another app has the mic: hear nothing
        self.holding = False                                           # the command key: only its release ends it
        self.now, self.heard = Listening(""), None                     # the newest listening; the one last finished
        self.confirm = confirm                                         # the second stage, or None
        self.strict = strict                                           # a fullscreen video or game: no gray zone
        self.clips = clips                                             # where misses and false wakes are kept, or None
        self.cand: list | None = None                                  # [peak, frames] of a gray-zone score
        self.checked_at = 0.0
        self.last_verdict = ""
        self.attempt = 0.0                                             # peak of the run of scores in progress
        self.attempt_woke = False
        self.gain = 1.0                                                # set from the room's noise
        self.room: deque = deque(maxlen=int(ROOM_S / FRAME_S))         # loudness of the recent idle frames
        self.room_due = 0
        self.frames: queue.Queue = queue.Queue(maxsize=200)
        self.state = "idle"
        self.deaf_until = 0.0
        self.lock = threading.Lock()
        self.buf: list[np.ndarray] = []
        self.ep = Endpointer()
        self.ring: deque = deque(maxlen=RING)
        self.last: list[np.ndarray] = []                               # the frames of the last utterance
        self.since_end: list[np.ndarray] = []                          # frames after it (while it is transcribed)
        self.woke: tuple[float, list[np.ndarray]] | None = None        # (score, audio before) of the last wake
        self.hits = 0                                                  # frames in a row while interrupting
        self.was_talking = False
        self.stream = None
        self.stopping = threading.Event()
        self.level = 0.0                                               # 0..1 while listening, for the panel

    # --- the device ----------------------------------------------------------------------------------------
    def _open(self) -> None:
        if self.stopping.is_set():                                     # stop() won the race with a reopen
            return

        def callback(indata, _frames, _time, _status):
            try:
                self.frames.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass
        def start(**where) -> None:
            stream = self.sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME, callback=callback,
                                         **where)
            try:
                stream.start()
            except Exception:
                stream.close()
                raise
            self.stream = stream
        with AUDIO_LOCK:
            if where := self._wasapi():
                try:
                    return start(**where)
                except Exception as e:  # noqa: BLE001  the older interface may still open it
                    log.warning("the mic does not open through WASAPI: %s", e)
            start()

    def _wasapi(self) -> dict:
        """The default mic through Windows' newer audio interface. Through the default one (MME) about 0.15 s of the mic is
        lost each time this program starts a sound, and the chime starts while you say the words after "Hey Jarvis"."""
        try:
            device = next(a["default_input_device"] for a in self.sd.query_hostapis() if a["name"] == "Windows WASAPI")
            return dict(device=device, extra_settings=self.sd.WasapiSettings(auto_convert=True)) if device >= 0 else {}
        except (AttributeError, StopIteration):                        # not Windows
            return {}

    def start(self) -> None:
        self._open()
        self.calibrate()
        threading.Thread(target=self._loop, daemon=True, name="ears").start()
        with AUDIO_LOCK:
            name = self.sd.query_devices(kind="input")["name"]
        log.info("mic open: %s", name)

    def stop(self) -> None:
        self.stopping.set()
        if self.stream is not None:
            with AUDIO_LOCK:
                self.stream.close()

    def _reopen(self) -> bool:
        """Close the dead stream and open the current default mic. PortAudio lists devices once, so it is restarted
        to see a new one, but only in silence (a restart cuts the speaker too)."""
        try:
            if self.stream is not None:
                with AUDIO_LOCK:
                    self.stream.close()
        except Exception:  # noqa: BLE001  it is already broken
            log.debug("closing the stalled mic failed", exc_info=True)
        with self.lock:                                                # a half-heard utterance is gone
            was_active, self.state, self.buf = self.state != "idle", "idle", []
        if was_active:
            self.woke = None
            self.on_nothing()
        try:
            with AUDIO_LOCK:                                           # no reply can start mid-restart
                if not self.talking():
                    self.sd._terminate()
                    self.sd._initialize()
                self._open()
                name = self.sd.query_devices(kind="input")["name"]
            self.wake.reset()
            log.info("mic reopened: %s", name)
        except Exception as e:  # noqa: BLE001
            log.warning("mic reopen failed: %s", e)
            return False
        return True

    def calibrate(self, seconds: float = 1.5) -> None:
        """Many laptop mics are so quiet that speech stays too faint for the wake word. Lift the room's level toward
        -55 dBFS, at most 4x: more, from one quiet moment, would make noise look like speech."""
        frames, end = [], time.time() + seconds
        while time.time() < end:
            try:
                frames.append(self.frames.get(timeout=0.5))
            except queue.Empty:
                break
        rms = [level for f in frames if (level := frame_rms(f))]      # exactly 0 is a muted mic, not a quiet room
        self.gain = mic_gain(rms)
        self.room.extend(rms)
        log.info("mic gain %.1fx", self.gain)

    def _follow_room(self, frame: np.ndarray) -> None:
        """A video that played while the app started must not leave you too quiet for the rest of the day."""
        level = frame_rms(frame)
        if level == 0:                                                 # muted, or a noise gate: says nothing of the room
            return
        self.room.append(level)
        self.room_due += 1
        if self.room_due * FRAME_S < ROOM_EVERY_S or len(self.room) * FRAME_S < ROOM_EVERY_S:
            return
        self.room_due = 0
        gain = mic_gain(room_level(self.room))
        if abs(gain - self.gain) > 0.5:
            log.info("mic gain %.1fx -> %.1fx (the room changed)", self.gain, gain)
            self.gain = gain

    # --- control (any thread) ------------------------------------------------------------------------------
    def listen(self, why: str = "button", hold: bool = False, turn=None) -> None:
        """hold: until finish(), however long you pause (at most HOLD_MAX_S)."""
        ep = Endpointer(silence_s=HOLD_MAX_S, no_speech_s=HOLD_MAX_S, max_s=HOLD_MAX_S) if hold else \
            Endpointer(silence_s=COMMAND_SILENCE_S) if why == COMMAND else Endpointer()
        with self.lock:
            self.now = Listening(why, turn)
            self.state, self.buf, self.ep, self.holding = "listening", list(self.ring)[-5:], ep, hold   # 0.4 s lead-in
            self.vad.reset_states()
        self.woke = None
        self.on_wake(why)

    def finish(self) -> None:
        """Push-to-talk pressed again: done talking."""
        with self.lock:
            if self.state == "listening":
                self.state = "finishing"

    def resume(self) -> None:
        """A pause mid-thought ("open YouTube and ..."): listen on, keeping what was said and what arrived while it
        was being transcribed."""
        with self.lock:
            self.state, self.buf, self.holding = "listening", self.last + self.since_end, False
            self.ep = Endpointer(silence_s=RESUME_SILENCE_S, speech_s=0.24)
            self.vad.reset_states()
        self.woke = None

    def cancel(self) -> None:
        with self.lock:
            self.state, self.buf = "idle", []

    def deaf(self, seconds: float) -> None:
        """Ignore the wake word for a moment (the room's echo after speech)."""
        self.deaf_until = time.time() + seconds

    # --- the wake word -------------------------------------------------------------------------------------
    def _wake_score(self, frame: np.ndarray) -> float | None:
        """The wake word's score for this frame once it should fire, else None."""
        talking = bool(self.talking())
        if talking != self.was_talking:                            # speech started or stopped: forget the echo
            self.was_talking, self.hits, self.cand = talking, 0, None
            self.wake.reset()
        if time.time() < self.deaf_until or not self.wake_enabled() or (talking and self.naming()):
            self.hits, self.cand = 0, None
            return None
        out = self.wake.predict(frame)
        score = float(out.get(self.key, 0.0))
        helper = max((float(out.get(k, 0.0)) for k in self.helpers), default=0.0)
        if talking:
            self.hits = self.hits + 1 if score >= BARGE_THRESHOLD else 0
            return score if self.hits >= BARGE_FRAMES else None
        fired = self._fire(score, helper)
        self._attempt(max(score, helper), fired is not None)
        return fired

    def _fire(self, score: float, helper: float = 0.0) -> float | None:
        if score >= WAKE_THRESHOLD:
            self.cand, self.last_verdict = None, "model"
            return score
        score = max(score, helper)
        if self.cand is None:
            if score >= GRAY_THRESHOLD and self.confirm is not None and not self.strict() and not self.naming():
                self.cand = [score, 0]
            return None
        self.cand[0], self.cand[1] = max(self.cand[0], score), self.cand[1] + 1
        if self.cand[1] < GRAY_WAIT:
            return None
        peak, self.cand = self.cand[0], None
        if time.time() - self.checked_at < CHECK_EVERY_S:
            return None
        self.checked_at = t = time.time()
        try:
            verdict = self.confirm(np.concatenate(list(self.ring)[-CHECK_FRAMES:]))
        except Exception:  # noqa: BLE001  a failed check is a miss, never a crash
            log.warning("wake check failed", exc_info=True)
            verdict = None
        ok, heard = verdict if verdict is not None else (False, "(no check: busy)")
        self.last_verdict = f"check {'yes' if ok else 'no'}"
        log.info("wake check: score %.2f, %s, %d characters heard (%.2fs)", peak, self.last_verdict, len(heard),
                 time.time() - t)
        return peak if ok else None

    def _attempt(self, score: float, fired: bool) -> None:
        """One run of non-zero scores is one attempt. A run that came close and never woke is logged, so the real
        miss rate can be seen, and its audio kept if you turned that on."""
        if score >= ATTEMPT_END:
            self.attempt = max(self.attempt, score)
            self.attempt_woke = self.attempt_woke or fired
            return
        peak, woke = self.attempt, self.attempt_woke
        self.attempt, self.attempt_woke = 0.0, False
        if peak >= NEAR_MISS and not woke:
            log.info("wake near-miss: peak %.2f (%s)", peak, self.last_verdict or "under the check line")
            if not self.strict():
                self._keep("near-misses", peak, list(self.ring))
        self.last_verdict = ""

    def false_wake(self, woke: tuple[float, list[np.ndarray]] | None, audio: list[np.ndarray]) -> None:
        """The wake word fired but nobody said anything."""
        if woke is not None:
            log.info("false wake: score %.2f", woke[0])
            self._keep("false-wakes", woke[0], woke[1] + audio)

    def _keep(self, kind: str, score: float, frames: list[np.ndarray]) -> None:
        """Local WAV files for tuning, only when keep_clips is on. Never uploaded."""
        if self.clips is None or not frames:
            return
        try:
            folder = self.clips / kind
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{time.strftime('%Y%m%d-%H%M%S')}_{score:.2f}.wav").write_bytes(to_wav(np.concatenate(frames)))
            files = sorted(folder.glob("*.wav"))
            old = [f for f in files[-KEEP_CLIPS:] if time.time() - f.stat().st_mtime > KEEP_DAYS * 86400]
            for f in files[:-KEEP_CLIPS] + old:
                f.unlink()
        except Exception:  # noqa: BLE001  this must never break listening
            log.warning("could not keep a clip", exc_info=True)

    # --- the loop ------------------------------------------------------------------------------------------
    def _loop(self) -> None:
        quiet_since, backoff = time.time(), 1.0
        while not self.stopping.is_set():
            try:
                frame = self.frames.get(timeout=0.5)
            except queue.Empty:
                if time.time() - quiet_since >= STALL_S and not self.stopping.is_set():
                    log.warning("no mic audio for %.0fs; reopening it", time.time() - quiet_since)
                    if self._reopen():
                        backoff = 1.0
                    else:                                          # no mic at all: try again, less and less often
                        self.stopping.wait(backoff)
                        backoff = min(backoff * 2, 30.0)
                    quiet_since = time.time()
                continue
            quiet_since = time.time()
            try:
                self._frame(frame)
            except Exception:  # noqa: BLE001  one bad frame must not end listening
                log.exception("ears frame failed")

    def _frame(self, frame: np.ndarray) -> None:
        if self.yielding():
            self._yield()
            return
        if self.state == "idle" and not self.talking():
            self._follow_room(frame)
        if self.gain != 1.0:
            frame = np.clip(frame.astype(np.float32) * self.gain, -32768, 32767).astype(np.int16)
        self.ring.append(frame)
        with self.lock:
            state = self.state
        if state == "idle":
            self._idle(frame)
        elif state in ("listening", "finishing"):
            self._listening(frame, state)

    def _yield(self) -> None:
        """What you say to the other app is neither kept nor checked."""
        with self.lock:
            cut_off, self.state, self.buf = self.state != "idle", "idle", []
            if cut_off:
                self.heard = self.now                                  # it is over: what follows is about this one
        self.ring.clear()
        self.since_end, self.cand, self.attempt = [], None, 0.0
        self.wake.reset()
        if cut_off:
            self.woke = None
            self.on_nothing()

    def _idle(self, frame: np.ndarray) -> None:
        self.since_end = (self.since_end + [frame])[-40:]              # 3.2 s
        score = self._wake_score(frame)
        if score is None:
            return
        self.wake.reset()
        self.hits = 0
        recent = list(self.ring)
        # a gray wake is decided GRAY_WAIT frames after the word: open earlier so nothing said right after it is cut
        lead = PRE_ROLL + (GRAY_WAIT + 2 if self.last_verdict.startswith("check") else 0)
        with self.lock:
            if self.state != "idle":                                  # push-to-talk won during the check
                return
            self.now = Listening("wake word")
            self.state, self.buf, self.ep, self.holding = "listening", recent[-lead:], Endpointer(), False
            self.vad.reset_states()
        log.info("wake word (score %.2f%s)", score, ", interrupting" if self.was_talking else "")
        self.woke = (score, recent[:-lead])
        self.on_wake("wake word")

    def _listening(self, frame: np.ndarray, state: str) -> None:
        self.buf.append(frame)
        self.level = loudness(frame_rms(frame))
        verdict = self.ep.feed(float(self.vad.predict(frame, frame_size=640)))
        if self.holding and verdict == "end":                          # HOLD_MAX_S and still down: a stuck key
            verdict = "nothing"
        if state == "finishing":                                       # a held key without speech is not a command
            verdict = "nothing" if self.holding and self.ep.speech_s < 0.15 else "end"
        if verdict is None:
            return
        with self.lock:
            audio, self.buf, self.state, self.heard = self.buf, [], "idle", self.now
        if verdict == "nothing":
            log.info("no speech: loudest frame %.0f dBFS after gain %.1fx", loudest_db(audio), self.gain)
            woke, self.woke = self.woke, None
            self.false_wake(woke, audio)
            self.on_nothing()
            return
        self.last, self.since_end = audio, []
        log.info("utterance %.1fs, loudest frame %.0f dBFS", len(audio) * FRAME_S, loudest_db(audio))
        self.on_utterance(np.concatenate(audio).astype(np.float32) / 32768.0, state == "listening")
