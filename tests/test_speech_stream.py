import threading

import numpy as np

from desk_assistant.voice import audio as vaudio
from desk_assistant.voice import tts as vtts


class FakeSd:
    def __init__(self):
        self.played = []

    def play(self, audio, sr):
        self.played.append(audio)

    def wait(self):
        pass

    def stop(self):
        pass


class Lengths:
    """A speech engine that returns the text's length as its audio."""
    def create(self, text):
        return np.array([len(text)]), 24000


def fake_mouth():
    return vtts.Mouth(Lengths(), sd=FakeSd())


def test_stream_plays_pieces_in_order_and_reports_done():
    m, done = fake_mouth(), threading.Event()
    s = m.stream(done.set)
    s.feed("One. Two")
    s.feed(" three. Four")
    s.close()
    assert done.wait(3)
    assert [int(a[0]) for a in m.sd.played] == [len("One."), len("Two three."), len("Four")]
    assert not m.speaking.is_set()


def test_a_stopped_stream_that_is_never_closed_still_ends():
    m, done = fake_mouth(), threading.Event()
    m.stream(done.set).feed("Half a sentence")             # no close(): the turn was superseded
    m.stop()
    assert done.wait(3)                                    # the player thread does not hang on the queue


def test_mic_gain_lifts_a_quiet_room_within_limits():
    quiet = [10 ** (-65 / 20)] * 20                        # a real, very quiet laptop mic
    assert 3.1 < vaudio.mic_gain(quiet) < 3.2               # +10 dB
    assert vaudio.mic_gain([10 ** (-30 / 20)] * 5) == 1.0    # never turns a loud room down
    assert vaudio.mic_gain([1e-7] * 5) == 4.0                # dead silence: capped at +12 dB
    assert vaudio.mic_gain([]) == 1.0
