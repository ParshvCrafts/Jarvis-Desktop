"""Check the whole voice chain without a microphone or a speaker: synthetic voices say real commands, the real wake
word and end-of-speech code hear them, whisper writes them down. Also plays the assistant's own voice at its ears,
which must not wake it. Run it after any change to voice/ears.py, stt.py or text.py:

    python scripts/voice_check.py            (needs the voice extra and the Kokoro voice: desk-assistant setup)"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import numpy as np

from desk_assistant import config
from desk_assistant.voice import models, stt, text, tts
from desk_assistant.voice.audio import FRAME, RATE
from desk_assistant.voice.ears import Ears

COMMANDS = ("what time is it", "open YouTube", "play lofi", "what's the weather", "is it going to rain today")
SPEAKERS = ("am_michael", "af_heart", "bm_lewis")
OWN_WORDS = ("It's sixty two degrees and partly cloudy.", "I opened YouTube and it is playing now.",
             "Your timer is done.")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", type=Path, default=config.home_dir() / "models")
    ap.add_argument("--whisper", default="auto", help="a faster-whisper model name")
    a = ap.parse_args()
    models.use_cuda_wheels()
    voice, hear = tts.Kokoro(a.models), stt.Whisper(a.models, a.whisper)
    got: list = []
    ears = Ears(lambda why: None, lambda audio, by_silence: got.append(audio), lambda: got.append(None), lambda: True,
                confirm=hear.has_wake, helper_dir=a.models / "wake")
    print(f"{voice.where}; {hear.where}")

    def say(words: str, who: str, speed: float) -> np.ndarray:
        voice.voice, voice.speed = who, speed
        audio, rate = voice.create(words)
        at = np.arange(0, len(audio) - 1, rate / RATE)
        audio = np.interp(at, np.arange(len(audio)), audio)
        quiet = np.zeros(RATE, np.int16)
        return np.concatenate([quiet, np.clip(audio * 16000, -32768, 32767).astype(np.int16), quiet, quiet])

    def play(audio: np.ndarray) -> None:
        got.clear()
        ears.cancel()
        ears.wake.reset()
        ears.hits, ears.cand, ears.checked_at = 0, None, 0.0
        for i in range(0, len(audio) - FRAME + 1, FRAME):
            ears._frame(audio[i:i + FRAME])

    def plain(s: str) -> str:
        return "".join(c for c in s.lower() if c.isalnum())

    right, took = 0, []
    for who in SPEAKERS:
        for command in COMMANDS:
            play(say("Hey Jarvis " + command, who, 1.15))
            heard = "(did not wake)"
            if got and got[0] is not None:
                t = time.perf_counter()
                heard = text.clean_transcript(hear.transcribe(got[0], wake_head=True), "jarvis")
                took.append(time.perf_counter() - t)
            ok = plain(heard) == plain(command)
            right += ok
            print(f"{'ok ' if ok else 'BAD'} {who:11} {command:26} -> {heard}")
    woke = 0
    for line in OWN_WORDS:
        play(say(line, "bm_george", 1.1))
        woke += bool(got)
    total = len(SPEAKERS) * len(COMMANDS)
    print(f"\nexact: {right}/{total}; woke itself: {woke}/{len(OWN_WORDS)}; "
          f"transcription: {np.median(took) if took else 0:.2f} s (median)")
    return 0 if right == total and not woke else 1


if __name__ == "__main__":
    sys.exit(main())
