"""Speech recognition. Local whisper by default; any OpenAI-style endpoint instead if you choose one."""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

import numpy as np

from ..config import Config
from . import models
from .audio import RATE, to_wav
from .text import calls_name, cut_wake_head, is_name

log = logging.getLogger("desk.voice")


class Whisper:
    """faster-whisper on the GPU when there is one, else a small model on the CPU."""

    def __init__(self, folder: Path, model: str = "auto", language: str = "en", name: str = "jarvis",
                 vocabulary: str = ""):
        from faster_whisper import WhisperModel
        self.on_gpu = models.cuda_ready()
        if model == "auto":
            model = "large-v3-turbo" if self.on_gpu else "base.en" if language == "en" else "base"
        self.language, self.name = language, name
        self.prompt = ", ".join(x for x in (name.capitalize(), vocabulary.strip()) if x) + "."
        # int8_float16 needs 1.2 GB of video memory where float16 needs 2.2, at the same speed
        kw = dict(device="cuda" if self.on_gpu else "cpu", compute_type="int8_float16" if self.on_gpu else "int8",
                  download_root=str(folder))
        try:                          # the cached copy first: the online revision check can stall for minutes
            self.model = WhisperModel(model, local_files_only=True, **kw)
        except Exception:  # noqa: BLE001  not downloaded yet
            log.info("downloading the whisper model %s", model)
            self.model = WhisperModel(model, **kw)
        self.where = f"whisper {model} on the {'GPU' if self.on_gpu else 'CPU'}"
        self.lock = threading.Lock()                                      # one call at a time on the model
        self.transcribe(np.zeros(RATE // 2, dtype=np.float32))           # the first run is slow: take it now

    def command(self, audio: np.ndarray, vocab: str) -> str:
        """A voice command: always in English, whatever language you talk to the assistant in. vocab: the commands and
        the names on your screen, so they are spelled right. It stays in this model."""
        return self.transcribe(audio, prompt=vocab, language="en")

    def warm(self) -> None:
        """An idle GPU slows down within 2 s and the next recognition takes twice as long: keep it awake while you talk."""
        if self.on_gpu and self.lock.acquire(blocking=False):
            try:
                list(self.model.transcribe(np.zeros(RATE // 2, dtype=np.float32), language=self.language, beam_size=1,
                                           without_timestamps=True, max_new_tokens=1)[0])
            finally:
                self.lock.release()

    def transcribe(self, audio: np.ndarray, wake_head: bool = False, prompt: str = "", language: str = "") -> str:
        """wake_head: the clip opens with the tail of the wake phrase, which is cut off here."""
        with self.lock:
            segs, _ = self.model.transcribe(audio, language=language or self.language, beam_size=1, vad_filter=False,
                                            word_timestamps=wake_head, initial_prompt=prompt or self.prompt,
                                            condition_on_previous_text=False)
            segs = [s for s in segs if s.no_speech_prob < 0.6]           # segments decode lazily: inside the lock
        if wake_head:
            return cut_wake_head([(w.start, w.word) for s in segs for w in (s.words or [])], self.name)
        return " ".join(s.text.strip() for s in segs).strip()

    def has_wake(self, audio: np.ndarray) -> tuple[bool, str] | None:
        """The second stage of the wake word: is the name in this clip? (yes or no, what was heard); None when a turn
        is being transcribed. No prompt here: a prompt that names the word makes whisper hear it in noise."""
        a = audio.astype(np.float32) / 32768 if audio.dtype == np.int16 else audio
        if not self.lock.acquire(blocking=False):
            return None
        try:
            segs, _ = self.model.transcribe(a, language=self.language, beam_size=1, vad_filter=False,
                                            without_timestamps=True, condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.6).strip()
        finally:
            self.lock.release()
        if self.language == "en":                          # the words that may come before a call are English
            return calls_name(text, self.name), text[:80]
        return any(is_name(w, self.name) for w in re.findall(r"[^\W\d_']+", text.lower())), text[:80]


class RemoteStt:
    """Any server with an OpenAI-style /audio/transcriptions. It has no has_wake on purpose: the second-stage check
    would send room audio to that server whenever something sounded a little like the wake word."""
    on_gpu = False

    def __init__(self, url: str, key: str, model: str, language: str = "en", name: str = "jarvis"):
        import httpx
        self.url, self.key, self.model = url.rstrip("/") + "/audio/transcriptions", key, model
        self.language, self.name, self.http = language, name, httpx.Client(timeout=30)
        self.where = f"{model} at {httpx.URL(url).host}"

    def warm(self) -> None:
        pass

    def command(self, audio: np.ndarray, vocab: str) -> str:
        """vocab holds names from your screen: it is not sent."""
        return self.transcribe(audio, language="en")

    def transcribe(self, audio: np.ndarray, wake_head: bool = False, language: str = "") -> str:
        r = self.http.post(self.url, headers={"Authorization": f"Bearer {self.key}"} if self.key else {},
                           files={"file": ("speech.wav", to_wav(audio), "audio/wav")},
                           data={"model": self.model, "language": language or self.language, "response_format": "json"})
        r.raise_for_status()
        text = str(r.json().get("text", "")).strip()
        if wake_head:                                       # no word times here: the first word counts as the head
            return cut_wake_head([(0.0 if i < 2 else 1.0, " " + w) for i, w in enumerate(text.split())], self.name)
        return text


def make(cfg: Config, folder: Path):
    v = cfg.voice
    if v.stt == "openai":
        return RemoteStt(v.api_base_url, cfg.secret(v.api_key_env), v.stt_model, v.language, v.wake_name)
    return Whisper(folder, v.whisper_model, v.language, v.wake_name, v.vocabulary)
