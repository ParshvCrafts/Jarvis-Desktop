from jarvis.config import Config, Prefs
from jarvis.voice import session as vsession
from jarvis.voice.audio import CHIMES, Endpointer
from jarvis.voice.text import clean_transcript, sentences, speakable


def run(ep, probs):
    for p in probs:
        verdict = ep.feed(p)
        if verdict:
            return verdict
    return None


def test_endpointer_ends_after_speech_then_silence():
    ep = Endpointer(silence_s=0.8)
    assert run(ep, [0.9] * 10) is None                      # still talking
    assert run(ep, [0.1] * 9) is None                       # 0.72 s quiet: a pause, not the end
    assert run(ep, [0.1] * 2) == "end"


def test_endpointer_pause_mid_sentence_resets_the_silence_clock():
    ep = Endpointer(silence_s=0.8)
    assert run(ep, [0.9] * 5 + [0.1] * 8 + [0.9] * 3 + [0.1] * 9) is None
    assert ep.feed(0.1) == "end"                            # the 10th quiet frame = 0.8 s


def test_endpointer_gives_up_on_no_speech_and_ignores_a_click():
    ep = Endpointer(no_speech_s=1.0)
    assert run(ep, [0.9, 0.9] + [0.1] * 20) == "nothing"   # 0.16 s blip is not speech


def test_endpointer_caps_a_monologue():
    ep = Endpointer(max_s=2.0)
    assert run(ep, [0.9] * 30) == "end"


def test_speakable_strips_screen_formatting():
    s = speakable("**Done.** See [the post](https://x.com/a) or https://example.com/x 🎉\n- one\n- two `code`")
    assert s == "Done. See the post or the link one two code"
    assert speakable("12:10 PM PDT; ok") == "12:10 PM PDT, ok"


def test_sentences_split_for_streaming_and_cap_long_ones():
    assert sentences("Two units down. Two incidents wait! Approve?") == [
        "Two units down.", "Two incidents wait!", "Approve?"]
    long = "word, " * 80
    parts = sentences(long, max_len=100)
    assert all(len(p) <= 101 for p in parts) and "".join(parts).replace(" ", "") == long.replace(" ", "").strip()
    assert sentences("  ") == []


def test_clean_transcript_drops_wake_phrase_and_hallucinations():
    assert clean_transcript("Hey Jarvis, open YouTube.", "jarvis") == "open YouTube."
    assert clean_transcript("Jarvis what's broken", "jarvis") == "what's broken"
    assert clean_transcript(" Thank you.", "jarvis") == ""
    assert clean_transcript("you", "jarvis") == ""
    assert clean_transcript("Jarvisification is a word", "jarvis") == "Jarvisification is a word"


def test_chimes_are_short_and_quiet():
    for wave in CHIMES.values():
        assert len(wave) / 24000 < 0.3 and abs(wave).max() <= 0.2


def test_prefs_survive_restart_and_a_broken_file(tmp_path):
    p = tmp_path / "prefs.json"
    Prefs(p).set("wake_word", False)
    assert Prefs(p).get("wake_word", True) is False
    p.write_text("{nope", encoding="utf-8")
    assert Prefs(p).get("wake_word", True) is True


class Engine:
    on_gpu, where = True, "test"


def test_voice_loads_the_wake_word_alongside_the_gpu_models_and_opens_the_mic_last(monkeypatch, tmp_path):
    """A cold start took 115 s, the CPU wake word (64 s) waiting behind whisper + Kokoro (51 s)."""
    import threading
    import time as _t

    events, ready = [], threading.Event()

    class Slow:
        on_gpu, where = True, "test"

        def __init__(self, name, secs):
            self.name, self.secs = name, secs

        def __call__(self, *a, **k):
            events.append((self.name, "begin", _t.monotonic()))
            _t.sleep(self.secs)
            events.append((self.name, "end", _t.monotonic()))
            return self

    class FakeEars:
        def __init__(self, *a, talking=None, **k):
            Slow("ears", 0.3)()
            self.talking = talking

        def start(self):
            events.append(("mic", "open", _t.monotonic()))

    class FakeMouth:
        on_gpu = True

        def __init__(self, engine, name):
            self.engine = engine
            Slow("kokoro", 0.15)()
            self.speaking = threading.Event()

        def audible(self):
            return self.speaking.is_set()
    monkeypatch.setattr(vsession.models, "use_cuda_wheels", lambda: None)
    monkeypatch.setattr(vsession.stt, "make", lambda *a: Slow("whisper", 0.15)())
    monkeypatch.setattr(vsession.tts, "make", lambda *a: Engine())
    monkeypatch.setattr(vsession.tts, "Mouth", FakeMouth)
    monkeypatch.setattr(vsession, "Ears", FakeEars)
    v = vsession.Voice(Config(home=tmp_path, providers=()), tmp_path, send=lambda t: None, on_phase=lambda p: p == "ready" and ready.set(),
                    wake_enabled=lambda: True)
    v.load()
    assert ready.wait(3) and v.phase == "ready"
    at = {(n, e): ts for n, e, ts in events}
    assert at[("ears", "begin")] < at[("whisper", "end")]                  # in parallel, not after
    assert at[("mic", "open")] >= max(at[("ears", "end")], at[("kokoro", "end")])
    assert v.ears.talking() is False


def test_a_wake_word_failure_leaves_voice_off_and_says_why(monkeypatch, tmp_path):
    import threading

    off = threading.Event()

    def broken(*a, **k):
        raise OSError("MME error 1")

    class FakeMouth:
        on_gpu = True

        def __init__(self, engine, name):
            self.engine = engine
            self.speaking = threading.Event()
    monkeypatch.setattr(vsession.models, "use_cuda_wheels", lambda: None)
    monkeypatch.setattr(vsession.stt, "make", lambda *a: Engine())
    monkeypatch.setattr(vsession.tts, "make", lambda *a: Engine())
    monkeypatch.setattr(vsession.tts, "Mouth", FakeMouth)
    monkeypatch.setattr(vsession, "Ears", broken)
    v = vsession.Voice(Config(home=tmp_path, providers=()), tmp_path, send=lambda t: None, on_phase=lambda p: p == "off" and off.set(),
                    wake_enabled=lambda: True)
    v.load()
    assert off.wait(3) and "MME error 1" in v.why_off


def test_a_number_is_an_answer_not_filler():
    assert clean_transcript("13.", "jarvis") == "13."


def test_play_and_the_title_heard_as_one_word():
    assert clean_transcript("Playlofi beats", "jarvis") == "play lofi beats"
    for whole in ("Playlist please", "playing chess", "Playstation news"):
        assert clean_transcript(whole, "jarvis") == whole
