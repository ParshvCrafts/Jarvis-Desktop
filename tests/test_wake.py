"""The wake word: pre-roll, voice barge-in, false-wake log, mic reopen,
fast import. Fake wake model / VAD / sounddevice: no mic, no models."""
import hashlib
import threading
import time
from pathlib import Path

import numpy as np

from jarvis.config import Config
from jarvis.voice import audio as vaudio
from jarvis.voice import ears as vears
from jarvis.voice import models as vmodels
from jarvis.voice import session as vsession
from jarvis.voice import stt as vstt
from jarvis.voice import text as vtext
from jarvis.voice import tts as vtts


class FakeWake:
    """openWakeWord stand-in: plays back a list of scores, one per frame."""

    def __init__(self, scores=()):
        self.scores, self.resets = list(scores), 0

    def predict(self, frame):
        return {"hey_jarvis": self.scores.pop(0) if self.scores else 0.0}

    def reset(self):
        self.resets += 1


class FakeVad:
    def __init__(self, probs=()):
        self.probs = list(probs)

    def predict(self, frame, frame_size=640):
        return self.probs.pop(0) if self.probs else 0.0

    def reset_states(self):
        pass


def make_ears(scores=(), probs=(), talking=lambda: False, naming=lambda: False, clips=None, sd=None):
    got = {"wake": [], "utt": [], "nothing": 0}
    ears = vears.Ears(on_wake=got["wake"].append, on_utterance=lambda a, s: got["utt"].append(a),
                      on_nothing=lambda: got.__setitem__("nothing", got["nothing"] + 1),
                      wake_enabled=lambda: True, talking=talking, naming=naming, clips=clips,
                      sd=sd or object(), wake=FakeWake(scores), vad=FakeVad(probs))
    return ears, got


def frame(v):
    return np.full(1280, v, dtype=np.int16)


def make_session(tmp_path=Path("."), send=lambda t: None, on_phase=lambda p: None):
    return vsession.Voice(Config(home=tmp_path, providers=()), tmp_path, send=send, on_phase=on_phase,
                          wake_enabled=lambda: True)


def test_the_utterance_opens_with_the_pre_roll_before_the_wake():
    """The wake fires mid-"Jarvis"; with no pre-roll "Hey Jarvis play lofi" reached whisper as "Lofi."."""
    ears, got = make_ears(scores=[0.0] * 10 + [0.9], probs=[0.9] * 4 + [0.0] * 20)
    for i in range(11):
        ears._frame(frame(i + 1))
    assert got["wake"] == ["wake word"] and ears.state == "listening"
    first = 11 - vears.PRE_ROLL + 1
    assert [int(f[0]) for f in ears.buf] == list(range(first, 12))           # the last 6 frames
    for _ in range(20):
        ears._frame(frame(100))
    assert len(got["utt"]) == 1 and round(got["utt"][0][0] * 32768) == first


def test_cut_wake_head_drops_only_the_wake_fragment():
    """Whisper's real output for pre-rolled clips: the fragment is the first word at 0.00 s."""
    assert vtext.cut_wake_head([(0.0, " Harvest"), (0.24, " Play"), (0.44, " Lofi.")], "jarvis") == "Play Lofi."
    assert vtext.cut_wake_head([(0.0, " Jarvis,"), (0.52, " is"), (0.62, " it")], "jarvis") == "is it"
    assert vtext.cut_wake_head([(0.0, " Hey"), (0.08, " Jarvis,"), (0.5, " what"), (0.7, " time?")], "jarvis") == "what time?"
    assert vtext.cut_wake_head([], "jarvis") == ""
    assert vtext.cut_wake_head([(0.0, " The"), (0.1, " Jarvis"), (0.5, " play")], "jarvis") == "play"


def test_cut_wake_head_keeps_a_real_first_word_whisper_stamped_at_zero():
    """When the fragment is not transcribed, whisper still stamps the first word at 0.00 s."""
    assert vtext.cut_wake_head([(0.0, " Play"), (0.44, " Lofi.")], "jarvis") == "Play Lofi."
    assert vtext.cut_wake_head([(0.0, " Is"), (0.2, " it"), (0.3, " raining?")], "jarvis") == "Is it raining?"
    assert vtext.cut_wake_head([(0.0, " This"), (0.2, " page")], "jarvis") == "This page"
    assert vtext.cut_wake_head([(0.0, " Stop.")], "jarvis") == "Stop."
    assert vtext.cut_wake_head([(0.0, " Hey"), (0.2, " there")], "jarvis") == "Hey there"
    for heard in ("Harvest", "Jarvis", "Davis", "Jervis", "vis,", "Travis"):
        assert vtext.sounds_like(heard, "jarvis"), heard
    for real in ("is", "this", "play", "open", "what's", "Harvard", "service"):
        assert not vtext.sounds_like(real, "jarvis"), real


def test_while_jarvis_speaks_the_wake_word_needs_two_strong_frames():
    ears, got = make_ears(scores=[0.7, 0.7, 0.85, 0.5, 0.85, 0.9], talking=lambda: True)
    for _ in range(5):
        ears._frame(frame(1))
    assert got["wake"] == []                        # 0.7 wakes when quiet, not over its own echo; one 0.85 is not enough
    ears._frame(frame(1))
    assert got["wake"] == ["wake word"]             # 0.85 then 0.9: you, barging in


def test_a_sentence_that_says_jarvis_keeps_the_ears_deaf():
    """Jarvis saying "Hey, I'm Jarvis" scored 0.99 on its own wake word."""
    ears, got = make_ears(scores=[1.0] * 5, talking=lambda: True, naming=lambda: True)
    for _ in range(5):
        ears._frame(frame(1))
    assert got["wake"] == [] and ears.wake.scores == [1.0] * 5                # not even scored


def test_the_wake_model_forgets_the_echo_when_speech_starts_and_stops():
    talking = {"on": False}
    ears, _ = make_ears(talking=lambda: talking["on"])
    ears._frame(frame(1))
    talking["on"] = True
    ears._frame(frame(1))
    talking["on"] = False
    ears._frame(frame(1))
    assert ears.wake.resets == 2


def test_a_false_wake_is_kept_locally_and_capped(tmp_path, monkeypatch):
    import wave
    monkeypatch.setattr(vears, "KEEP_CLIPS", 2)
    for n in range(3):
        monkeypatch.setattr(vears.time, "strftime", lambda f, n=n: f"2026010{n}-000000")
        ears, got = make_ears(scores=[0.0] * 24 + [0.65], clips=tmp_path)
        for _ in range(25):                         # the ring is full: 1.5 s before the wake
            ears._frame(frame(5))
        for _ in range(80):                         # 6.4 s with no speech: "nothing"
            ears._frame(frame(5))
        assert got["nothing"] == 1
    files = sorted((tmp_path / "false-wakes").glob("*.wav"))
    assert [f.name for f in files] == ["20260101-000000_0.65.wav", "20260102-000000_0.65.wav"]
    with wave.open(str(files[0])) as w:
        assert w.getframerate() == 16000 and w.getnframes() == (vears.RING + 75) * 1280   # 1.5 s before + 6 s of nothing


def test_push_to_talk_silence_is_not_a_false_wake(tmp_path):
    ears, got = make_ears(clips=tmp_path)
    ears.listen("push-to-talk")
    for _ in range(80):
        ears._frame(frame(5))
    assert got["nothing"] == 1 and list(tmp_path.rglob("*.wav")) == []


class FakeStream:
    def __init__(self, log):
        self.log = log
        log.append("open")

    def start(self):
        pass

    def close(self):
        self.log.append("close")


class FakeSd:
    def __init__(self, fail=0):
        self.log, self.fail = [], fail

    def InputStream(self, **kw):  # noqa: N802  sounddevice's name
        if self.fail:
            self.fail -= 1
            raise OSError("no default input device")
        return FakeStream(self.log)

    def _terminate(self):
        self.log.append("terminate")

    def _initialize(self):
        self.log.append("initialize")

    def query_devices(self, kind=None):
        return {"name": "Microphone Array"}


def test_the_mic_opens_through_wasapi_and_falls_back_when_that_fails():
    """MME loses the first words after the wake word, while the chime starts."""
    class Sd(FakeSd):
        works = True

        def InputStream(self, **kw):  # noqa: N802
            self.log.append((kw.get("device"), kw.get("extra_settings")))
            if "device" in kw and not self.works:
                raise OSError("invalid device")
            return super().InputStream(**kw)

        def query_hostapis(self):
            return ({"name": "MME", "default_input_device": 1}, {"name": "Windows WASAPI", "default_input_device": 17})

        def WasapiSettings(self, auto_convert):  # noqa: N802
            return f"convert {auto_convert}"
    sd = Sd()
    make_ears(sd=sd)[0]._open()
    assert sd.log == [(17, "convert True"), "open"]
    sd = Sd()
    sd.works = False
    make_ears(sd=sd)[0]._open()
    assert sd.log == [(17, "convert True"), (None, None), "open"]


def test_a_stalled_mic_is_reopened_and_portaudio_rescans_devices(monkeypatch):
    monkeypatch.setattr(vears, "STALL_S", 0.3)
    sd = FakeSd()
    ears, _ = make_ears(sd=sd)
    ears._open()
    ears.state = "listening"
    t = threading.Thread(target=ears._loop, daemon=True)
    t.start()
    deadline = time.time() + 3
    while len(sd.log) < 5 and time.time() < deadline:
        time.sleep(0.05)
    ears.stopping.set()
    t.join(2)
    assert sd.log[:5] == ["open", "close", "terminate", "initialize", "open"]
    assert ears.state == "idle"                     # a half-heard utterance is dropped


def test_a_mic_that_dies_mid_listen_ends_the_turn():
    """The state went idle but the Voice stayed on "listening" (push-to-talk dead)."""
    ears, got = make_ears(sd=FakeSd())
    ears.listen("push-to-talk")
    assert ears._reopen() is True
    assert ears.state == "idle" and got["nothing"] == 1


def test_a_healthy_mic_is_never_reopened(monkeypatch):
    monkeypatch.setattr(vears, "STALL_S", 0.3)
    sd = FakeSd()
    ears, _ = make_ears(sd=sd)
    t = threading.Thread(target=ears._loop, daemon=True)
    t.start()
    for _ in range(12):                             # 1.2 s of audio, every 0.1 s
        ears.frames.put(frame(1))
        time.sleep(0.1)
    ears.stopping.set()
    t.join(2)
    assert sd.log == []


def test_mic_reopen_keeps_trying_and_never_restarts_portaudio_during_speech():
    sd = FakeSd(fail=1)
    ears, _ = make_ears(sd=sd, talking=lambda: True)
    assert ears._reopen() is False
    assert ears._reopen() is True
    assert sd.log == ["open"]                       # no terminate: that would cut the speaker stream


def test_mouth_marks_sentences_that_say_jarvis():
    seen = []

    class Sd:
        def play(self, audio, sr):
            seen.append((audio, m.naming))

        def wait(self):
            pass

        def stop(self):
            pass
    m = bare_mouth(Sd())
    done = threading.Event()
    s = m.stream(done.set)
    s.feed("It is sunny. I'm Jarvis, by the way. Bye now.")
    s.close()
    assert done.wait(3)
    assert seen == [("It is sunny.", False), ("I'm Jarvis, by the way.", True), ("Bye now.", False)]
    assert m.naming is False and not m.speaking.is_set()
    assert m.names_wake()                           # the echo of "Jarvis" for 1 s after


class Echo:
    """A speech engine whose audio is the text itself."""
    def create(self, text):
        return text, 24000


def bare_mouth(sd):
    return vtts.Mouth(Echo(), "jarvis", sd=sd)


def test_a_chime_counts_as_audible():
    class Sd:
        def play(self, *a):
            pass
    m = bare_mouth(Sd())
    assert not m.audible()
    m.chime("done")
    assert m.audible()


def test_voice_keeps_a_false_wake_from_this_turn_not_the_next(monkeypatch):
    """An empty transcript read self.woke on the stt thread, after a new wake replaced it."""
    kept, release = [], threading.Event()

    class Stt:
        def transcribe(self, audio, wake_head=False):
            kept.append(("wake_head", wake_head))
            release.wait(2)
            return ""

    class Ears:
        woke, last = (0.7, ["before"]), ["turn-1"]
        now = heard = vears.Listening("wake word")

        def false_wake(self, woke, audio):
            kept.append((woke, audio))
    v = make_session()
    v.stt, v.ears, v.by_wake = Stt(), Ears(), True
    v.mouth = type("M", (), {"chime": lambda self, k: None})()
    v._heard(np.zeros(10, np.float32))
    v.ears.woke, v.ears.last, v.by_wake = (0.9, ["other"]), ["turn-2"], False     # the next wake, mid-whisper
    release.set()
    deadline = time.time() + 3
    while len(kept) < 2 and time.time() < deadline:
        time.sleep(0.02)
    assert kept == [("wake_head", True), ((0.7, ["before"]), ["turn-1"])]


def test_the_wake_word_imports_without_scikit_learn():
    """Openwakeword's __init__ pulled sklearn for its custom-verifier trainer: 11 of 14 s cold."""
    import subprocess
    import sys

    import pytest
    pytest.importorskip("openwakeword")
    code = ("import sys; from jarvis.voice.ears import import_wake_word; import_wake_word(); "
            "print('sklearn' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout.strip() == "False"


# --- recall cascade (being heard the first time is the metric) ---------------------------
def cascade(scores, verdict=(True, "hey jarvis"), clips=None):
    checks = []

    def confirm(audio):
        checks.append(len(audio))
        return verdict
    ears, got = make_ears(scores=scores)
    ears.confirm, ears.clips = confirm, clips
    for i in range(len(scores) + 3):
        ears._frame(frame(i + 1))
        if got["wake"]:
            break
    return ears, got, checks


def test_a_score_at_the_default_line_wakes_without_a_check():
    ears, got, checks = cascade([0.0, 0.2, 0.52])
    assert vears.WAKE_THRESHOLD == 0.5 and got["wake"] == ["wake word"] and checks == []


def test_a_gray_zone_peak_wakes_when_whisper_hears_jarvis():
    ears, got, checks = cascade([0.0, 0.15, 0.31, 0.22, 0.1])
    assert got["wake"] == ["wake word"] and len(checks) == 1
    assert checks[0] == 1280 * 5                                     # the audio so far (ring, up to 2 s)
    assert ears.woke[0] == 0.31                                      # the peak is logged as the wake score


def test_a_gray_zone_peak_without_jarvis_stays_asleep_and_is_kept_as_a_near_miss(tmp_path):
    ears, got, checks = cascade([0.0, 0.2, 0.3, 0.2, 0.1, 0.0, 0.0], verdict=(False, "harvest moon"),
                                clips=tmp_path)
    assert got["wake"] == [] and len(checks) == 1 and ears.state == "idle"
    kept = list((tmp_path / "near-misses").glob("*.wav"))
    assert len(kept) == 1 and kept[0].name.endswith("_0.30.wav")


def test_no_check_when_whisper_is_busy_and_never_twice_a_second():
    ears, got, checks = cascade([0.2, 0.2, 0.2, 0.2], verdict=None)
    assert got["wake"] == [] and checks == [4 * 1280]
    ears.wake.scores = [0.2] * 5
    for _i in range(5):
        ears._frame(frame(1))
    assert len(checks) == 1                                          # CHECK_EVERY_S


def test_a_low_attempt_is_logged_as_a_near_miss_but_tiny_scores_are_not(tmp_path):
    ears, got, checks = cascade([0.0, 0.09, 0.05, 0.0, 0.03, 0.0], clips=tmp_path)
    assert checks == [] and len(list(tmp_path.rglob("*.wav"))) == 1   # 0.09 >= NEAR_MISS; 0.03 is noise


def test_barge_in_has_no_gray_zone():
    talking = {"on": True}
    ears, got = make_ears(scores=[0.4] * 6, talking=lambda: talking["on"])
    ears.confirm = lambda audio: (True, "jarvis")
    for _i in range(6):
        ears._frame(frame(1))
    assert got["wake"] == []


def test_is_jarvis_word_is_stricter_than_the_fragment_matcher():
    for w in ("Jarvis", "jarvis,", "Jarvus", "Jervis", "Jarvi's", "Javid"):
        assert vtext.is_name(w, "jarvis"), w
    for w in ("harvest", "Davis", "service", "jars", "nervous", "is"):
        assert not vtext.is_name(w, "jarvis"), w


def test_push_to_talk_during_the_whisper_check_wins():
    ears, got = make_ears(scores=[0.2, 0.3, 0.2, 0.2])

    def confirm(audio):
        ears.listen("button")                                        # Ctrl+Alt+Space while whisper runs
        return True, "hey jarvis"
    ears.confirm = confirm
    for i in range(4):
        ears._frame(frame(i + 1))
    assert got["wake"] == ["button"] and ears.state == "listening"


def test_a_gray_wake_opens_earlier_than_a_direct_one():
    ears, got, _ = cascade([0.0] * 8 + [0.2, 0.3, 0.2, 0.1])
    assert got["wake"] == ["wake word"] and len(ears.buf) == vears.PRE_ROLL + vears.GRAY_WAIT + 2


def test_no_gray_check_while_its_own_sentence_named_jarvis():
    ears, got = make_ears(scores=[0.3] * 6, naming=lambda: True)
    ears.confirm = lambda audio: (True, "jarvis")
    for _i in range(6):
        ears._frame(frame(1))
    assert got["wake"] == []


def test_the_check_never_waits_for_a_transcription():
    class Model:
        def transcribe(self, *a, **k):
            raise AssertionError("must not run")
    stt = vstt.Whisper.__new__(vstt.Whisper)
    stt.model, stt.lock = Model(), threading.Lock()
    with stt.lock:                                                   # a turn is being transcribed
        assert stt.has_wake(np.zeros(1280, np.int16)) is None


class TwoHeads(FakeWake):
    """hey_jarvis plus a bare-"jarvis" helper head: scores are (hey, helper) pairs."""
    models = {"hey_jarvis": None, "jarvis_v1": None}

    def predict(self, frame):
        hey, helper = self.scores.pop(0) if self.scores else (0.0, 0.0)
        return {"hey_jarvis": hey, "jarvis_v1": helper}


def test_a_helper_head_only_asks_whisper_never_wakes_alone():
    got = {"wake": []}
    checks = []
    ears = vears.Ears(on_wake=got["wake"].append, on_utterance=lambda a, s: None, on_nothing=lambda: None,
                      wake_enabled=lambda: True, sd=object(), wake=TwoHeads([(0.0, 0.99)] * 6), vad=FakeVad(),
                      confirm=lambda a: checks.append(1) or (False, "jars of jam"))
    assert ears.helpers == ["jarvis_v1"]
    for _ in range(6):
        ears._frame(frame(1))
    assert got["wake"] == [] and checks == [1]                       # 0.99 from a helper: a check, not a wake
    ears.confirm = lambda a: (True, "Jarvis?")
    ears.checked_at = 0.0
    ears.wake.scores = [(0.0, 0.4)] * 4
    for _ in range(4):
        ears._frame(frame(1))
    assert got["wake"] == ["wake word"]


def test_wake_helpers_are_pinned_by_checksum(tmp_path):
    (tmp_path / "jarvis_v1.onnx").write_bytes(b"not the model")
    assert vmodels.wake_helpers(tmp_path, fetch=False) == []
    assert vmodels.wake_helpers(tmp_path / "none", fetch=False) == []


# --- GPU probe (a Python without the nvidia wheels died loading whisper) -----------------------------------
def test_half_a_wake_word_file_is_fetched_again(tmp_path, monkeypatch):
    """The app was closed during its first start: the file is there, and it is not whole."""
    whole, got = {name: name.encode() * 9 for name in (*vmodels.WAKE_BASE, *vmodels.WAKE_WORDS)}, []
    for table in ("WAKE_BASE", "WAKE_WORDS"):
        monkeypatch.setattr(vmodels, table, {n: hashlib.sha256(whole[n]).hexdigest() for n in getattr(vmodels, table)})

    def download(url, path, sha):
        got.append(path.name)
        path.write_bytes(whole[path.name])
    monkeypatch.setattr(vmodels, "download", download)
    vmodels.fetch_wake(tmp_path, "hey jarvis")
    assert sorted(got) == ["embedding_model.onnx", "hey_jarvis_v0.1.onnx", "melspectrogram.onnx", "silero_vad.onnx"]
    (tmp_path / "embedding_model.onnx").write_bytes(b"half")
    got.clear()
    vmodels.fetch_wake(tmp_path, "hey_jarvis")
    vmodels.fetch_wake(tmp_path, "hey_jarvis")
    assert got == ["embedding_model.onnx"]


def test_cuda_ready_false_without_a_gpu(monkeypatch):
    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 0)
    assert vmodels.cuda_ready() is False


def test_cuda_ready_false_when_cudnn_is_missing(monkeypatch):
    import ctypes

    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)

    def load(name):
        if name == "cudnn_ops64_9.dll":
            raise OSError("not found")
    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    monkeypatch.setattr(vmodels.os, "name", "nt")
    assert vmodels.cuda_ready() is False


def test_cuda_ready_true_when_everything_loads(monkeypatch):
    import ctypes

    import ctranslate2
    monkeypatch.setattr(ctranslate2, "get_cuda_device_count", lambda: 1)
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: object(), raising=False)
    assert vmodels.cuda_ready() is True


# --- PortAudio from one thread at a time (a mic reopen racing sd.play crashed the app, 0xC0000005) ----------
class LockCheckingSd(FakeSd):
    def __init__(self):
        super().__init__()
        self.unlocked = []

    def _check(self, what):
        if not vaudio.AUDIO_LOCK._is_owned():
            self.unlocked.append(what)

    def InputStream(self, **kw):  # noqa: N802
        self._check("open")
        stream = super().InputStream(**kw)
        close = stream.close
        stream.close = lambda: (self._check("close"), close())
        return stream

    def _terminate(self):
        self._check("terminate")
        super()._terminate()

    def _initialize(self):
        self._check("initialize")
        super()._initialize()

    def play(self, *a, **kw):
        self._check("play")

    def stop(self):
        self._check("stop")

    def wait(self):
        self.unlocked.append("wait")                      # sd.wait() closes the stream outside the lock: never used

    def get_stream(self):
        self._check("get_stream")
        return type("S", (), {"active": False})()

    def query_devices(self, kind=None):
        self._check("query_devices")
        return super().query_devices(kind)


def test_every_portaudio_open_close_play_and_restart_holds_the_audio_lock():
    sd = LockCheckingSd()
    ears, _ = make_ears(sd=sd)
    ears._open()
    assert ears._reopen() is True
    ears.stop()
    mouth = vtts.Mouth(Echo(), sd=sd)
    mouth.chime("wake")
    mouth._wait_played(mouth.gen)
    mouth.stop()
    assert "terminate" in sd.log and sd.unlocked == []


def test_calling_the_name_wakes_and_only_mentioning_it_does_not():
    for yes in ("Hey Jarvis", "Jarvis", "okay, that's done. Jarvis, play lofi", "so jarvis what's up"):
        assert vtext.calls_name(yes, "jarvis"), yes
    for no in ("having named it Jarvis", "the Jarvis project", "a harvest"):
        assert not vtext.calls_name(no, "jarvis"), no


def test_the_mic_gain_recovers_when_a_video_was_playing_at_the_start():
    loud, quiet = np.full(1280, 1000, np.int16), np.full(1280, 15, np.int16)       # -30 and -67 dBFS
    e, _ = make_ears()
    e.gain = 1.0
    for _ in range(100):
        e._follow_room(loud)
    assert e.gain == 1.0
    for _ in range(400):
        e._follow_room(quiet)
    assert e.gain > 3


def test_a_muted_mic_or_a_noise_gate_does_not_turn_the_gain_up():
    e, _ = make_ears()
    for _ in range(400):
        e._follow_room(np.zeros(1280, np.int16))
    assert e.gain == 1.0


def test_starting_with_a_muted_mic_does_not_turn_the_gain_up():
    e, _ = make_ears()
    for _ in range(3):
        e.frames.put(np.zeros(1280, np.int16))
    e.calibrate(0.05)
    assert e.gain == 1.0 and not e.room
