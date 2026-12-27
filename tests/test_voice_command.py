"""The command key: what you say with it goes to voice control and nowhere else."""
import threading
import time

import numpy as np
from test_wake import frame, make_ears, make_session

from jarvis.voice import stt
from jarvis.voice.audio import END_SILENCE_S, FRAME_S
from jarvis.voice.ears import COMMAND, COMMAND_SILENCE_S, HOLD_MAX_S, Listening


class Engine:
    def __init__(self, sent, heard): self.sent, self.heard = sent, heard
    def warm(self): pass

    def transcribe(self, a, wake_head=False):
        return self.heard

    def command(self, a, vocab):
        self.sent.append(vocab)
        return self.heard


def command_voice(heard="switch to code"):
    sent = []
    v = make_session(send=lambda t: sent.append(("model", t)))
    v.sent = sent
    v.on_command = lambda t, turn: sent.append(("command", t))
    v.command_vocab = lambda: "names"
    v.stt = Engine(sent, heard)
    v.mouth = type("M", (), {"chime": lambda self, k: sent.append(k), "speak": lambda *a: None, "stop": lambda self: None})()
    v.ears, _ = make_ears()
    v.ears.on_wake, v.phase = v._woke, "ready"
    return v


def test_while_another_app_records_nothing_is_heard_kept_or_woken(tmp_path):
    ears, got = make_ears(scores=[0.9] * 50, probs=[0.9] * 50, clips=tmp_path)
    recording = [True]
    ears.yielding = lambda: recording[0]
    for _ in range(30):
        ears._frame(frame(5))
    assert got["wake"] == [] and not ears.ring and not ears.room and ears.since_end == [] and list(tmp_path.iterdir()) == []
    recording[0] = False
    ears.listen("push-to-talk")
    ears._frame(frame(5))
    recording[0] = True                                    # the other app starts while the assistant listens: it lets go
    ears._frame(frame(5))
    assert ears.state == "idle" and ears.buf == [] and got["utt"] == [] and got["nothing"] == 1


def test_names_from_the_screen_are_not_sent_to_a_speech_server():
    sent = []

    class Http:
        def post(self, url, **kw):
            sent.append(kw)
            return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: {"text": "scroll down"}})()
    r = stt.RemoteStt("http://localhost:1/v1", "", "m", language="de")
    r.http = Http()
    assert r.command(np.zeros(160, np.float32), "Payroll 2026.xlsx") == "scroll down"
    assert "Payroll" not in repr(sent) and sent[0]["data"]["language"] == "en"


def test_a_held_key_listens_through_pauses_until_it_is_released():
    ears, got = make_ears(probs=[0.9] * 4 + [0.0] * 40 + [0.9] * 3)
    ears.listen("command key", hold=True)
    for _ in range(44):                                    # 3 s of silence: far past the usual end of a turn
        ears._frame(frame(5))
    assert ears.state == "listening" and got["utt"] == []
    ears.finish()
    ears._frame(frame(5))
    assert len(got["utt"]) == 1 and ears.state == "idle"


def test_a_held_key_without_speech_or_stuck_down_is_not_a_command():
    ears, got = make_ears(probs=[0.1] * 10)
    ears.listen("command key", hold=True)
    for _ in range(5):
        ears._frame(frame(5))
    ears.finish()
    ears._frame(frame(5))
    assert got["nothing"] == 1 and got["utt"] == []
    ears, got = make_ears(probs=[0.9] * 400)
    ears.listen("command key", hold=True)
    for _ in range(int(HOLD_MAX_S / FRAME_S) + 1):
        ears._frame(frame(5))
    assert got["nothing"] == 1 and got["utt"] == []


def test_a_turn_after_a_command_ends_by_silence_again():
    ears, got = make_ears(probs=[0.9] * 4 + [0.0] * 40)
    ears.listen("command key", hold=True)
    ears.cancel()
    ears.listen("push-to-talk")
    for _ in range(30):
        ears._frame(frame(5))
    assert len(got["utt"]) == 1


def test_a_command_never_goes_to_the_model_and_makes_no_sound():
    v = command_voice()
    assert v.command_down() == "" and v.phase == "command"
    v._heard(np.zeros(1600, np.float32))
    deadline = time.time() + 3
    while len(v.sent) < 2 and time.time() < deadline:
        time.sleep(0.01)
    assert v.sent == ["names", ("command", "switch to code")] and v.phase == "ready"


def test_the_command_key_says_why_it_does_not_listen():
    v = command_voice()
    v.yielding = lambda: True
    assert "Another app" in v.command_down() and v.phase == "ready"
    v.yielding = lambda: False
    for phase, word in (("loading", "loading"), ("off", "off")):
        v.phase = phase
        assert word in v.command_down()
    v.phase, v.room_now = "paused", lambda: False
    assert "GPU" in v.command_down()


def test_a_cancelled_command_does_not_turn_the_next_question_into_one():
    v = command_voice()
    v.command_down()
    v.command_cancel()
    assert v.phase == "ready" and not v.commanding and v.ears.state == "idle"
    v.command_down()
    v.ears.deaf = lambda s: None
    v.stop()
    assert not v.commanding and v.phase == "ready"


def test_a_reply_does_not_start_while_the_command_key_is_down():
    v = command_voice()
    v.mouth.stream = lambda done: "speaking"
    v.command_down()
    assert v.reply_stream() is None and v.phase == "command"
    v.command_cancel()
    assert v.reply_stream() == "speaking"


def test_a_tapped_command_ends_by_itself_and_the_gpu_is_woken_while_you_talk():
    v = command_voice()
    warmed = []
    v.stt.warm, v.uses_gpu = (lambda: warmed.append(1)), True
    assert v.command_down(hold=False) == "" and v.phase == "command" and not v.ears.holding
    v.command_cancel()
    deadline = time.time() + 3
    while v.warming.locked() and time.time() < deadline:
        time.sleep(0.02)
    assert warmed and not v.warming.locked()


def test_a_tapped_command_ends_sooner_than_a_question():
    ears, _ = make_ears()
    ears.listen(COMMAND)
    assert ears.ep.silence_s == COMMAND_SILENCE_S < END_SILENCE_S
    ears.listen("push-to-talk")
    assert ears.ep.silence_s == END_SILENCE_S


def test_stop_drops_words_that_are_still_being_worked_out():
    v = command_voice()
    began, go = threading.Event(), threading.Event()

    class Slow:
        def warm(self): pass

        def transcribe(self, a, wake_head=False):
            began.set()
            go.wait(5)
            return "open Excel"

        def command(self, a, vocab):
            return self.transcribe(a)
    v.stt = Slow()
    v.mouth.speak = lambda *a: None
    v._heard(np.zeros(1600, np.float32))
    assert began.wait(5)
    v.stop()
    go.set()
    time.sleep(0.2)
    assert not any(isinstance(s, tuple) for s in v.sent) and v.phase == "ready"


def test_words_from_before_a_new_key_press_are_dropped():
    v = command_voice()
    got, go = [], threading.Event()
    v.on_command = lambda text, turn: got.append(turn)

    class Slow:
        def warm(self): pass

        def transcribe(self, a, wake_head=False):
            go.wait(5)
            return "x"

        def command(self, a, vocab):
            return self.transcribe(a)
    v.stt = Slow()
    v.follow("room")
    v._heard(np.zeros(1600, np.float32))
    v.command_down(True, "key")
    go.set()
    time.sleep(0.2)
    assert got == [] and v.phase == "command"
    v._heard(np.zeros(1600, np.float32))
    end = time.time() + 3
    while not got and time.time() < end:
        time.sleep(0.01)
    assert got == ["key"]


def test_room_words_do_not_get_the_rights_of_a_key_pressed_right_after_them():
    v = command_voice("press delete")
    got = []
    v.on_command = lambda text, turn: got.append((text, turn))
    v.follow("room")
    with v.ears.lock:
        v.ears.heard = v.ears.now                          # the room finished talking ...
    v.command_down(True, "key")                            # ... and you pressed the key before that was handled
    v._heard(np.zeros(1600, np.float32))
    time.sleep(0.1)
    assert got == [] and v.phase == "command"


def test_the_key_pressed_while_a_wake_sentence_is_worked_out_keeps_listening():
    v = command_voice("open Excel")
    go = threading.Event()

    class Slow:
        def warm(self): pass

        def transcribe(self, *a, **k):
            go.wait(5)
            return "open Excel"
    v.stt = Slow()
    v.ears.now = v.ears.heard = Listening("wake word")
    v._heard(np.zeros(1600, np.float32))
    v.command_down(True, "key")
    go.set()
    time.sleep(0.2)
    assert v.phase == "command" and not any(isinstance(x, tuple) for x in v.sent)


def test_a_shortcut_during_a_question_does_not_drop_the_question():
    v = command_voice("what is the weather")
    slow = threading.Event()
    v.stt.transcribe = lambda a, wake_head=False: slow.wait(3) and "what is the weather"
    v.ears.listen("push-to-talk")
    v.ears.heard = v.ears.now
    v._heard(np.zeros(160, np.float32))
    v.command_down()                                       # Right Ctrl, which turns out to be Right Ctrl+V
    v.command_cancel()
    slow.set()
    end = time.time() + 3
    while ("model", "what is the weather") not in v.sent and time.time() < end:
        time.sleep(0.01)
    assert ("model", "what is the weather") in v.sent


def test_a_recorder_that_starts_during_a_command_ends_it():
    v = command_voice()
    v.ears.on_nothing = v._nothing
    v.ears.listen("push-to-talk")                          # the listening before this one was a question
    v.ears.heard = v.ears.now
    v.command_down()
    v.ears.yielding = lambda: True
    v.ears._frame(frame(5))
    assert v.phase == "ready" and ("command", "") in v.sent
