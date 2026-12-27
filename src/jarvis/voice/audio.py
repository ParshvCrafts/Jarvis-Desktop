"""Sound levels, chimes, the end of an utterance, and the lock every sound device call takes."""
from __future__ import annotations

import io
import threading
import wave

import numpy as np

RATE = 16000
FRAME = 1280                  # 80 ms: openWakeWord's frame; the voice detector reads it as two 40 ms chunks
FRAME_S = FRAME / RATE
END_SILENCE_S = 0.9           # quiet that ends a turn; shorter cuts people off mid-thought
RESUME_SILENCE_S = 1.5
# PortAudio is not safe for streams opened, closed or restarted from two threads at once: a mic being reopened while a
# reply starts playing crashes the process with an access violation. Every open, close, play, stop and restart takes
# this lock, only for the length of the call. Order: Mouth.lock first, then this one.
AUDIO_LOCK = threading.RLock()


class Endpointer:
    """Decides when an utterance is over from per-frame speech probabilities.
    feed() returns None (keep listening), "end" (speech, then silence) or "nothing" (no speech at all)."""

    def __init__(self, threshold: float = 0.5, silence_s: float = END_SILENCE_S, max_s: float = 20.0,
                 no_speech_s: float = 6.0, speech_s: float = 0.0):
        self.threshold, self.silence_s, self.max_s, self.no_speech_s = threshold, silence_s, max_s, no_speech_s
        self.t = 0.0
        self.speech_s = speech_s                           # > 0 when resuming an utterance already heard
        self.quiet_s = 0.0

    def feed(self, prob: float, dt: float = FRAME_S) -> str | None:
        self.t += dt
        if prob >= self.threshold:
            self.speech_s += dt
            self.quiet_s = 0.0
        else:
            self.quiet_s += dt
        eps = 1e-6                                         # 10 x 0.08 s adds up to 0.7999...
        heard = self.speech_s >= 0.24 - eps                # three frames: a click or a cough is not speech
        if heard and (self.quiet_s >= self.silence_s - eps or self.t >= self.max_s - eps):
            return "end"
        if not heard and self.t >= self.no_speech_s - eps:
            return "nothing"
        return None


def frame_rms(frame: np.ndarray) -> float:
    return float(np.sqrt(np.mean((frame.astype(np.float32) / 32768.0) ** 2)))


def loudest_db(frames: list[np.ndarray]) -> float:
    return 20 * float(np.log10(max((frame_rms(f) for f in frames), default=0.0) + 1e-9))


def mic_gain(rms: list[float], target_db: float = -55.0, cap: float = 4.0) -> float:
    """Digital gain that brings the room's median level to target_db; never below 1, never above cap."""
    if not rms:
        return 1.0
    floor_db = 20 * np.log10(float(np.median(rms)) + 1e-9)
    return float(min(cap, max(1.0, 10 ** ((target_db - floor_db) / 20))))


def room_level(rms) -> list[float]:
    """The quieter quarter: what the room sounds like when nobody speaks and no video plays."""
    quiet = sorted(rms)
    return quiet[:max(1, len(quiet) // 4)]


def loudness(rms: float) -> float:
    """0..1 for the eye: -52 dBFS (a quiet room) to -16 dBFS (close speech)."""
    return float(min(1.0, max(0.0, (20 * np.log10(rms + 1e-9) + 52) / 36)))


def tone(freqs: tuple[float, ...], dur: float = 0.07, rate: int = 24000, vol: float = 0.18) -> np.ndarray:
    """A short soft chime (one note per frequency), generated: no sound files."""
    n = int(dur * rate)
    env = np.sin(np.linspace(0, np.pi, n)) ** 2
    t = np.arange(n) / rate
    return np.concatenate([vol * env * np.sin(2 * np.pi * f * t) for f in freqs]).astype(np.float32)


CHIMES = {"wake": tone((660, 990)), "done": tone((990, 660)), "error": tone((330, 247), dur=0.12)}


def to_wav(audio: np.ndarray, rate: int = RATE) -> bytes:
    """16-bit mono WAV bytes from int16 samples or float samples in -1..1."""
    if audio.dtype != np.int16:
        audio = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    return buf.getvalue()


def from_wav(data: bytes) -> tuple[np.ndarray, int]:
    """(float32 mono, rate) from 16-bit WAV bytes. Servers that stream a WAV write a made-up length into the header,
    which the wave module refuses, so the chunks are walked here."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    pos, channels, rate = 12, 1, 24000
    while pos + 8 <= len(data):
        tag, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        if tag == b"fmt ":
            channels = int.from_bytes(data[body + 2:body + 4], "little")
            rate = int.from_bytes(data[body + 4:body + 8], "little")
            if int.from_bytes(data[body + 14:body + 16], "little") != 16:
                raise ValueError("only 16-bit WAV is supported")
        elif tag == b"data":
            raw = data[body:body + size]
            raw = raw[:len(raw) - len(raw) % (2 * channels)]
            pcm = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).mean(axis=1)
            return (pcm / 32768.0).astype(np.float32), rate
        pos = body + size + (size & 1)
    raise ValueError("the WAV file holds no audio")
