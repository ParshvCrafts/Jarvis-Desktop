"""Speech: the engines that turn text into audio, and the Mouth that plays it sentence by sentence."""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..config import Config
from . import models
from .audio import AUDIO_LOCK, CHIMES, from_wav, loudness
from .text import Chunker

log = logging.getLogger("desk.voice")
NAMING_HOLD_S = 2.5           # after a sentence that said the assistant's name: its echo is still in the mic's memory
TOO_SLOW = 0.8                # synthesis time over speech time: above this, replies would stutter
# Kokoro picks the language by the first letter of the voice
KOKORO_LANG = {"a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it", "j": "ja", "p": "pt-br",
               "z": "cmn"}


class Kokoro:
    """Kokoro-82M: natural speech, local, fast on a GPU and usable on a good CPU."""

    def __init__(self, folder: Path, voice: str = "", speed: float = 1.1):
        import onnxruntime as ort
        from kokoro_onnx import Kokoro as Model
        self.voice, self.speed = voice or "bm_george", speed
        want = [p for p in ("CUDAExecutionProvider", "CPUExecutionProvider") if p in ort.get_available_providers()]
        sess = ort.InferenceSession(str(folder / "kokoro-v1.0.onnx"), providers=want)
        self.on_gpu = sess.get_providers()[0] == "CUDAExecutionProvider"
        self.model = Model.from_session(sess, str(folder / "voices-v1.0.bin"))
        if self.voice not in self.model.get_voices():
            raise ValueError(f"Kokoro has no voice {self.voice!r}. It has: {', '.join(self.model.get_voices())}")
        self.where = f"Kokoro ({self.voice}) on the {'GPU' if self.on_gpu else 'CPU'}"

    def create(self, text: str) -> tuple[np.ndarray, int]:
        return self.model.create(text, voice=self.voice, speed=self.speed,
                                 lang=KOKORO_LANG.get(self.voice[:1], "en-us"))


class WindowsVoice:
    """The speech built into Windows: nothing to download, instant on any computer, plainer."""
    on_gpu = False

    def __init__(self, voice: str = "", speed: float = 1.1):
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        self.synth = SpeechSynthesizer()
        if voice:
            found = [v for v in SpeechSynthesizer.all_voices if voice.lower() in v.display_name.lower()]
            if not found:
                raise ValueError(f"Windows has no voice {voice!r}. It has: "
                                 + ", ".join(v.display_name for v in SpeechSynthesizer.all_voices))
            self.synth.voice = found[0]
        self.synth.options.speaking_rate = max(0.5, min(6.0, speed))
        self.where = f"{self.synth.voice.display_name} (built into Windows)"

    def create(self, text: str) -> tuple[np.ndarray, int]:
        import asyncio

        async def run() -> bytes:
            from winrt.windows.storage.streams import Buffer, InputStreamOptions
            stream = await self.synth.synthesize_text_to_stream_async(text)
            buf = await stream.read_async(Buffer(stream.size), stream.size, InputStreamOptions.NONE)
            return bytes(buf)
        return from_wav(asyncio.run(run()))


class RemoteVoice:
    """Any server with an OpenAI-style /audio/speech."""
    on_gpu = False

    def __init__(self, url: str, key: str, model: str, voice: str = "", speed: float = 1.1):
        import httpx
        self.url, self.key = url.rstrip("/") + "/audio/speech", key
        self.body = {"model": model, "voice": voice or "alloy", "speed": speed, "response_format": "wav"}
        self.http = httpx.Client(timeout=30)
        self.where = f"{model} at {httpx.URL(url).host}"

    def create(self, text: str) -> tuple[np.ndarray, int]:
        r = self.http.post(self.url, json={**self.body, "input": text},
                           headers={"Authorization": f"Bearer {self.key}"} if self.key else {})
        r.raise_for_status()
        return from_wav(r.content)


def make(cfg: Config, folder: Path):
    """The engine from the settings. "auto": Kokoro when it is downloaded and keeps up on this computer, else the
    voice built into Windows."""
    v = cfg.voice
    if v.tts == "openai":
        return RemoteVoice(v.api_base_url, cfg.secret(v.api_key_env), v.tts_model, v.voice, v.speed)
    if v.tts == "windows":
        return WindowsVoice(v.voice, v.speed)
    if v.tts == "auto" and not models.kokoro_ready(folder):
        log.info("Kokoro is not downloaded (desk-assistant setup): using the Windows voice")
        return WindowsVoice("", v.speed)
    try:
        engine = Kokoro(folder, v.voice, v.speed)
        engine.create("Ready.")                                         # the first run builds the graph
        if v.tts == "auto" and not engine.on_gpu:
            t = time.perf_counter()
            audio, rate = engine.create("This is a short test of how fast speech is on this computer.")
            ratio = (time.perf_counter() - t) / (len(audio) / rate)
            log.info("Kokoro takes %.2f s for each second of speech", ratio)
            if ratio > TOO_SLOW:
                log.info("too slow to talk without pauses: using the Windows voice")
                return WindowsVoice("", v.speed)
        return engine
    except Exception:
        if v.tts != "auto":
            raise
        log.warning("Kokoro did not start: using the Windows voice", exc_info=True)
        return WindowsVoice("", v.speed)


class Mouth:
    """Plays speech sentence by sentence (the next is synthesised while the current one plays). stop() cuts the sound
    within one audio buffer and drops the rest."""

    def __init__(self, engine, name: str = "jarvis", sd=None):
        if sd is None:
            import sounddevice as sd
        self.sd, self.engine = sd, engine
        self.names = re.compile(rf"\b{re.escape(name)}\b", re.I)
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.gen = 0                                                    # goes up on stop: stale sentences drop
        self.lock = threading.Lock()
        self.speaking = threading.Event()
        self.naming = False                                             # the sentence playing says the name
        self.naming_until = 0.0                                         # ... and its echo, just after it
        self.busy_until = 0.0                                           # a chime is playing
        self.now: tuple[np.ndarray, int, float] | None = None           # (audio, rate, started) being played

    def synth(self, text: str) -> tuple[np.ndarray, int]:
        return self.engine.create(text)

    def audible(self) -> bool:
        """Speech or a chime may be coming out of the speaker (the mic hears it)."""
        return self.speaking.is_set() or time.time() < self.busy_until

    def level(self) -> float:
        """How loud the sentence is right now, read from the audio being played."""
        now = self.now
        if now is None or not self.speaking.is_set():
            return 0.0
        audio, sr, t0 = now
        at = int((time.time() - t0) * sr)
        part = audio[max(0, at - sr // 40):at + sr // 40]
        return loudness(float(np.sqrt(np.mean(part.astype(np.float32) ** 2)))) if len(part) else 0.0

    def names_wake(self) -> bool:
        """What is being said, or was just said, contains the assistant's own name."""
        return self.naming or time.time() < self.naming_until

    def chime(self, kind: str) -> None:
        try:
            self.busy_until = time.time() + len(CHIMES[kind]) / 24000 + 0.3
            with AUDIO_LOCK:
                self.sd.play(CHIMES[kind], 24000)
        except Exception:  # noqa: BLE001  a missing speaker must not break a turn
            log.warning("chime failed", exc_info=True)

    def speak(self, text: str, on_done: Callable[[], None] = lambda: None) -> None:
        s = self.stream(on_done)
        s.feed(text)
        s.close()

    def stream(self, on_done: Callable[[], None] = lambda: None) -> SpeechStream:
        """Speech for a reply that is still arriving: feed() pieces of text, close() at the end."""
        with self.lock:
            self.gen += 1
            gen = self.gen
        return SpeechStream(self, gen, on_done)

    def _next(self, gen: int, pieces: queue.Queue[str | None]) -> str | None:
        """The next piece, waiting for the reply to grow; None at the end or once this speech was stopped
        (a stopped stream may never be closed, so never block on it for good)."""
        while gen == self.gen:
            try:
                return pieces.get(timeout=0.25)
            except queue.Empty:
                continue
        return None

    def _play_all(self, gen: int, pieces: queue.Queue[str | None], on_done: Callable[[], None]) -> None:
        """on_done runs once at the end however it ends (finished, stopped, superseded or failed)."""
        def later(text):
            return (text, self.pool.submit(self.synth, text)) if text is not None else None
        try:
            nxt = later(self._next(gen, pieces))
            while nxt is not None:
                said, job = nxt
                audio, sr = job.result()
                nxt = later(self._next(gen, pieces))
                with self.lock:                                         # stop() cannot slip in between
                    if gen != self.gen:
                        return
                    self.naming = self.names.search(said) is not None   # the ears stay deaf to this one
                    self.speaking.set()
                    with AUDIO_LOCK:
                        self.sd.play(audio, sr)
                    self.now = (audio, sr, time.time())
                self._wait_played(gen)
                if self.naming:
                    self.naming_until = time.time() + NAMING_HOLD_S
                if gen != self.gen:
                    return
        except Exception:  # noqa: BLE001
            log.exception("speech failed")
        finally:
            if gen == self.gen:
                self.speaking.clear()
                self.naming = False
            on_done()

    def _wait_played(self, gen: int) -> None:
        """Until the sentence has played or this speech was stopped. Not sd.wait(): it closes the stream outside
        AUDIO_LOCK."""
        while gen == self.gen:
            with AUDIO_LOCK:
                try:
                    if not self.sd.get_stream().active:
                        return
                except Exception:  # noqa: BLE001  stopped and closed under us, or never started
                    return
            time.sleep(0.03)

    def stop(self) -> None:
        with self.lock:
            self.gen += 1
            self.speaking.clear()
            if self.naming:
                self.naming_until = time.time() + NAMING_HOLD_S
            self.naming = False
        with AUDIO_LOCK:
            self.sd.stop()


class SpeechStream:
    def __init__(self, mouth: Mouth, gen: int, on_done: Callable[[], None]):
        self.mouth, self.gen, self.chunker = mouth, gen, Chunker()
        self.pieces: queue.Queue = queue.Queue()
        self.closed = False
        threading.Thread(target=mouth._play_all, args=(gen, self.pieces, on_done), daemon=True, name="speak").start()

    def feed(self, piece: str) -> None:
        if not self.closed and self.gen == self.mouth.gen:
            for part in self.chunker.feed(piece):
                self.pieces.put(part)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            for part in self.chunker.flush():
                self.pieces.put(part)
            self.pieces.put(None)
