"""GPU governor: voice models step aside for a game and come back. Fakes only."""
import threading
import time
from pathlib import Path

import numpy as np

from jarvis.config import Config
from jarvis.voice import ears as vears
from jarvis.voice import session as vsession
from jarvis.win import governor


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeVoice:
    def __init__(self):
        self.phase, self.calls = "ready", []

    def unload(self):
        self.calls.append("unload")
        self.phase = "paused"

    def reload(self):
        self.calls.append("reload")
        self.phase = "ready"


def run(gov, clock, seconds, step=5):
    out = []
    for _ in range(int(seconds / step)):
        clock.t += step
        if (d := gov.tick()) is not None:
            out.append(d)
    return out


def setup(free=6000, fs=False):
    state = {"free": free, "fs": fs}
    v, clock = FakeVoice(), Clock()
    gov = governor.Governor(v, gpu=lambda: {"free_mb": state["free"]} if state["free"] is not None else None,
                            fullscreen=lambda: state["fs"], clock=clock)
    return v, clock, gov, state


def test_a_fullscreen_game_short_of_memory_unloads_after_a_minute_and_it_comes_back_after():
    v, clock, gov, state = setup(free=700, fs=True)
    assert run(gov, clock, 55) == []                       # under a minute: wait
    assert run(gov, clock, 10) == ["unload"]
    assert run(gov, clock, 60) == []                       # the game still runs: stay paused
    state.update(free=5500, fs=False)                      # the game quit
    assert run(gov, clock, 15) == []                       # 20 s of room first
    assert run(gov, clock, 40) == []                       # and 2 minutes paused (HOLD_S)
    assert run(gov, clock, 20) == ["reload"] and v.calls == ["unload", "reload"]


def test_no_flapping_a_reload_leaves_more_than_the_unload_line():
    """Speech recognition (1.2 GB) and Kokoro (0.5 GB) come back into the room that is left."""
    assert governor.RELOAD_FREE_MB - 1700 > governor.PRESSURE_FREE_MB + 300


def test_paused_holds_two_minutes_and_a_failed_reload_waits_before_trying_again():
    v, clock, gov, state = setup(free=300)
    run(gov, clock, 35)
    assert v.phase == "paused"
    state["free"] = 6000
    assert run(gov, clock, 60) == []                       # free, but paused under 2 minutes
    v.reload = lambda: v.calls.append("reload")            # fails: stays paused
    assert run(gov, clock, 70) == ["reload"]
    assert run(gov, clock, 100) == []                      # the next try waits HOLD_S
    assert run(gov, clock, 30) == ["reload"]


def test_fullscreen_with_plenty_of_memory_keeps_the_voice():
    v, clock, gov, _ = setup(free=4000, fs=True)            # a fullscreen video: VRAM is fine
    assert run(gov, clock, 300) == []


def test_memory_pressure_without_fullscreen_unloads_after_30_s():
    v, clock, gov, state = setup(free=300)                  # a windowed game or a training run
    assert run(gov, clock, 25) == []
    assert run(gov, clock, 10) == ["unload"]
    state["free"] = 2500                                    # some room, not enough to come back
    assert run(gov, clock, 120) == []


def test_never_unloads_mid_conversation_and_never_acts_without_nvml():
    v, clock, gov, state = setup(free=300)
    v.phase = "speaking"
    assert run(gov, clock, 120) == []
    state["free"] = None
    v.phase = "ready"
    assert run(gov, clock, 120) == []


def test_a_short_dip_does_not_count():
    v, clock, gov, state = setup(free=300)
    run(gov, clock, 20)
    state["free"] = 6000                                    # the dip ended: the clock restarts
    run(gov, clock, 5)
    state["free"] = 300
    assert run(gov, clock, 25) == []


ENGINE = type("Engine", (), {"on_gpu": True, "where": "test"})()


class FakeMouth:
    engine = ENGINE

    def __init__(self, *a):
        self.stopped, self.speaking, self.on_gpu = False, threading.Event(), True
        self.pool = type("P", (), {"shutdown": lambda self, wait=True, cancel_futures=False: None})()

    def stop(self):
        self.stopped = True

    def chime(self, kind):
        pass


class FakeEars:
    def __init__(self):
        self.cancelled = 0
        self.now = self.heard = vears.Listening("wake word")

    def cancel(self):
        self.cancelled += 1


def make_voice(monkeypatch):
    phases = []
    v = vsession.Voice(Config(home=Path("."), providers=()), Path("."), send=lambda t: None, on_phase=phases.append, wake_enabled=lambda: True)
    v.phase, v.mouth, v.stt, v.ears = "ready", FakeMouth(), object(), FakeEars()
    monkeypatch.setattr(vsession.stt, "make", lambda *a: ENGINE)
    monkeypatch.setattr(vsession.tts, "make", lambda *a: ENGINE)
    monkeypatch.setattr(vsession.tts, "Mouth", FakeMouth)
    return v, phases


def wait_for(cond, secs=3):
    end = time.time() + secs
    while not cond() and time.time() < end:
        time.sleep(0.02)
    return cond()


def test_voice_unloads_and_reloads(monkeypatch):
    v, phases = make_voice(monkeypatch)
    v.unload()
    assert v.phase == "paused" and v.mouth is None and v.stt is None and v.ears.cancelled == 1
    assert not v.ready
    v.reload()
    assert wait_for(lambda: v.phase == "ready") and v.stt is ENGINE and isinstance(v.mouth, FakeMouth)
    assert phases[-3:] == ["paused", "loading", "ready"]


def test_unload_never_happens_mid_turn(monkeypatch):
    v, _ = make_voice(monkeypatch)
    v.phase = "listening"
    v.unload()
    assert v.mouth is not None and v.phase == "listening"


def test_a_failed_reload_stays_paused_for_the_next_try(monkeypatch):
    v, _ = make_voice(monkeypatch)
    v.unload()

    def oom(*a):
        raise RuntimeError("CUDA out of memory")
    monkeypatch.setattr(vsession.stt, "make", oom)
    v.reload()
    assert wait_for(lambda: v.phase == "paused") and v.mouth is None


def test_push_to_talk_while_paused_reloads_only_with_room(monkeypatch):
    v, _ = make_voice(monkeypatch)
    v.unload()
    v.room_now = lambda: False
    v.talk_key()
    time.sleep(0.2)
    assert v.phase == "paused"
    v.room_now = lambda: True
    v.talk_key()
    assert wait_for(lambda: v.phase == "ready")


def test_a_wake_that_raced_the_unload_is_dropped(monkeypatch):
    v, phases = make_voice(monkeypatch)
    v.unload()
    v._woke("wake word")
    v._heard(np.zeros(10, np.float32))
    assert v.phase == "paused" and v.ears.cancelled == 3


def test_a_wake_while_the_governor_holds_the_lock_is_dropped_not_waited_on(monkeypatch):
    """_woke passed its check, unload set "paused", then _woke set "listening" with no models."""
    v, _ = make_voice(monkeypatch)
    with v.models_lock:                                    # unload or reload in progress
        t = time.time()
        v._woke("wake word")
        assert time.time() - t < 0.1                       # the ears thread never stalls
        assert v.reply_stream() is None                    # nor does the UI thread
    assert v.phase == "ready" and v.ears.cancelled == 1


def test_no_wake_word_while_reloading(monkeypatch):
    v, _ = make_voice(monkeypatch)
    v.phase = "loading"
    v._woke("wake word")
    assert v.phase == "loading" and v.ears.cancelled == 1


def test_a_reply_keeps_its_mouth_even_if_the_governor_unloads_mid_reply(monkeypatch):
    v, _ = make_voice(monkeypatch)
    streams = []
    v.mouth.stream = lambda done: streams.append(done) or "stream"
    assert v.reply_stream() == "stream" and v.phase == "speaking"
    v.unload()                                             # refused: a reply is playing
    assert v.mouth is not None


def test_words_still_being_transcribed_when_you_press_stop_are_dropped(monkeypatch):
    v, _ = make_voice(monkeypatch)
    sent, go = [], threading.Event()
    v.send = sent.append
    v.ears.woke, v.ears.last, v.ears.deaf = None, [], lambda s: None
    v.stt = type("Slow", (), {"transcribe": lambda self, a, wake_head=False: go.wait(3) and "open the bank page"})()
    v._heard(np.zeros(16000, np.float32))
    v.stop()
    go.set()
    for t in [t for t in threading.enumerate() if t.name == "stt"]:
        t.join(3)
    assert sent == [] and v.phase == "ready"
