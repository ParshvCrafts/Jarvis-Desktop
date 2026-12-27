"""Timers, reminders and laptop stats on the local fast path."""
import datetime as dt
from pathlib import Path

import pytest

from jarvis.config import Config
from jarvis.skills import fastpath, timers
from jarvis.voice import session as vsession
from jarvis.win import system


@pytest.mark.parametrize("text,secs", [
    ("10 minutes", 600), ("10 min", 600), ("an hour", 3600), ("an hour and a half", 5400), ("half an hour", 1800),
    ("1 hour 30 minutes", 5400), ("1 hour and 30 minutes", 5400), ("90 seconds", 90), ("five and a half minutes", 330),
    ("twenty five minutes", 1500), ("twenty-five minutes", 1500), ("a minute", 60), ("2 hours", 7200),
    ("a couple of minutes", 120), ("10-minute", 600), ("1.5 hours", 5400),
])
def test_parse_duration(text, secs):
    assert fastpath.parse_duration(text) == secs


@pytest.mark.parametrize("text", ["pasta", "the evening", "10", "minutes", "tomorrow", "10 minutes pasta", "a while"])
def test_parse_duration_refuses_what_is_not_a_duration(text):
    assert fastpath.parse_duration(text) is None


NOW = dt.datetime(2026, 11, 1, 14, 10)


@pytest.mark.parametrize("text,want", [
    ("Set a timer for 10 minutes.", ("timer", 600, "")),
    ("Set a timer for 10 minutes for pasta", ("timer", 600, "pasta")),
    ("set a 25 minute timer", ("timer", 1500, "")),
    ("Start a timer for an hour and a half to check the oven", ("timer", 5400, "check the oven")),
    ("timer for 5 minutes", ("timer", 300, "")),
    ("10 minute timer please", ("timer", 600, "")),
    ("Remind me in 20 minutes to stretch.", ("reminder", 1200, "stretch")),
    ("remind me to call mom in an hour", ("reminder", 3600, "call mom")),
    ("In 15 minutes, remind me to take out the laundry", ("reminder", 900, "take out the laundry")),
    ("Remind me at 3:30 pm to join the lecture", ("reminder", 80 * 60, "join the lecture")),
    ("remind me to submit the essay at 9 pm", ("reminder", (6 * 60 + 50) * 60, "submit the essay")),
    ("remind me at 3 to drink water", ("reminder", 50 * 60, "drink water")),        # next 3 o'clock: 3 PM
    ("remind me at 9:00 a.m. to wake up", ("reminder", (18 * 60 + 50) * 60, "wake up")),   # tomorrow morning
])
def test_timer_request(text, want):
    assert fastpath.timer_request(text, now=NOW) == want


@pytest.mark.parametrize("text", [
    "remind me to call mom tomorrow", "set a timer", "what is a timer", "start the timer", "remind me about the essay",
    "how does a kitchen timer work", "play 10 minutes of rain sounds",
])
def test_not_a_timer_goes_to_jarvis(text):
    assert fastpath.timer_request(text, now=NOW) is None


def test_cancel_and_query():
    assert fastpath.timer_cancel("cancel the timer") == ("timer", False)          # the soonest one
    assert fastpath.timer_cancel("Stop my reminders.") == ("reminder", True)
    assert fastpath.timer_cancel("cancel all timers") == ("timer", True)
    assert fastpath.timer_cancel("clear all my timers and reminders") == ("all", True)
    assert fastpath.timer_cancel("stop the music") is None
    assert fastpath.timer_cancel("turn off the alarm") is None                    # once: wiped everything
    assert fastpath.timer_query("How much time is left on my timer?")
    assert fastpath.timer_query("what timers do I have")
    assert fastpath.timer_query("list my reminders")
    assert not fastpath.timer_query("how much time is left in the semester")
    assert not fastpath.timer_query("how much time is left")                    # whose time? the model decides


def test_play_and_media_commands_are_not_taken_by_timers():
    assert fastpath.timer_request("play lofi", now=NOW) is None
    assert fastpath.media_command("pause") == ("pause", 1)


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_timers_ring_once_and_survive_a_restart(tmp_path):
    rang, clock = [], Clock()
    t = timers.Timers(tmp_path / "timers.json", on_ring=lambda i, late: rang.append((i["label"], late)), clock=clock)
    t.add(600, "pasta")
    t.add(60, "tea", kind="reminder")
    clock.t += 61
    t.tick()
    assert rang == [("tea", 1.0)]
    again = timers.Timers(tmp_path / "timers.json", on_ring=lambda i, late: rang.append((i["label"], late)), clock=clock)
    assert [i["label"] for i in again.pending()] == ["pasta"]               # the app restarted: still there
    clock.t += 3600                                                          # the laptop slept through it
    again.tick()
    again.tick()
    assert rang[-1][0] == "pasta" and rang[-1][1] > 3000 and len(rang) == 2    # rang once, late
    assert "while I was off" in timers.ring_text({"kind": "timer", "label": "pasta", "seconds": 600}, rang[-1][1])


def test_timer_limits_and_a_broken_file(tmp_path):
    (tmp_path / "timers.json").write_text("{not json", encoding="utf-8")
    t = timers.Timers(tmp_path / "timers.json", on_ring=lambda i, late: None)
    assert t.pending() == []
    with pytest.raises(ValueError):
        t.add(0)
    with pytest.raises(ValueError):
        t.add(8 * 24 * 3600)
    for _ in range(timers.MAX_TIMERS):
        t.add(60)
    with pytest.raises(ValueError):
        t.add(60)


def test_a_file_saved_with_a_bom_still_loads(tmp_path):
    import codecs
    (tmp_path / "t.json").write_bytes(codecs.BOM_UTF8 + b'[{"id": "x", "kind": "timer", "label": "", "due": 5, "seconds": 5}]')
    assert len(timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None).pending()) == 1


def test_cancel_by_kind(tmp_path):
    t = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None)
    t.add(600, "late")
    t.add(60, "soon")
    t.add(60, "b", kind="reminder")
    assert [i["label"] for i in t.cancel("timer", every=False)] == ["soon"]
    assert [i["label"] for i in t.cancel("reminder")] == ["b"]
    assert [i["label"] for i in t.cancel(None)] == ["late"] and t.pending() == []


def test_a_failed_save_still_rings(tmp_path, monkeypatch):
    """Tick removed the due item, then the save raised: it never rang."""
    rang, clock = [], Clock()
    t = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: rang.append(i["label"]), clock=clock)
    t.add(60, "tea")

    def locked(*a, **k):
        raise PermissionError("held by antivirus")
    monkeypatch.setattr(timers.Path, "replace", locked)
    t.add(120, "pasta")                                   # no exception reaches the spoken reply
    clock.t += 200
    t.tick()
    assert rang == ["tea", "pasta"]


def test_entries_without_a_kind_are_dropped(tmp_path):
    (tmp_path / "t.json").write_text('[{"id": "x", "label": "", "due": 5, "seconds": 5}]', encoding="utf-8")
    assert timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None).pending() == []


def test_seconds_until_edges():
    noon = dt.datetime(2026, 11, 1, 12, 0)
    assert fastpath.seconds_until("12 am", noon) == 12 * 3600
    assert fastpath.seconds_until("12 pm", dt.datetime(2026, 11, 1, 11, 0)) == 3600
    assert fastpath.seconds_until("midnight", dt.datetime(2026, 11, 1, 23, 30)) == 1800
    assert fastpath.seconds_until("12:00", dt.datetime(2026, 11, 1, 11, 59, 59, 600000)) is None   # under 1 s
    assert fastpath.seconds_until("13 pm", noon) is None


def test_spoken_texts():
    assert timers.say_duration(5400) == "1 hour and 30 minutes"
    assert timers.say_duration(61) == "1 minute and 1 second"
    assert timers.set_text({"kind": "timer", "seconds": 600, "label": "pasta", "due": 0}) == \
        "Timer set for 10 minutes: pasta."
    assert timers.set_text({"kind": "reminder", "seconds": 1200, "label": "stretch", "due": 0}) == \
        "OK, I'll remind you in 20 minutes to stretch."
    assert timers.ring_text({"kind": "reminder", "seconds": 60, "label": "stretch"}, 2) == "Reminder: stretch."
    assert timers.ring_text({"kind": "timer", "seconds": 600, "label": ""}, 0) == "Your timer for 10 minutes is done."
    assert timers.list_text([], 0) == "No timers or reminders are set."
    assert timers.list_text([{"kind": "timer", "label": "pasta", "due": 130}], 10) == "Timer (pasta): 2 minutes left."
    assert timers.list_text([{"kind": "reminder", "label": "call Mom", "due": 70}], 10) ==         "Reminder (call Mom): 1 minute left."                                    # not "call mom"
    assert timers.cancel_text([], "timer") == "There was no timer to cancel."
    assert timers.cancel_text([{"kind": "timer", "label": "pasta", "seconds": 600}], "timer") ==         "Cancelled the 10 minutes timer (pasta)."
    assert timers.cancel_text([{"kind": "timer", "label": "", "seconds": 60}] * 2 +
                              [{"kind": "reminder", "label": "", "seconds": 60}], "all") ==         "Cancelled 2 timers and 1 reminder."


@pytest.mark.parametrize("text,what", [
    ("What's my battery?", "battery"), ("battery level", "battery"), ("Am I charging?", "battery"),
    ("how much battery do I have left", "battery"), ("CPU usage", "cpu"), ("what's the GPU temperature?", "gpu"),
    ("how hot is my GPU", "gpu"), ("VRAM usage", "gpu"), ("how much RAM am I using", "ram"),
    ("How's my laptop doing?", "all"), ("system status", "all"),
])
def test_stats_query(text, what):
    assert fastpath.stats_query(text) == what


@pytest.mark.parametrize("text", ["what's in my memory", "buy a new battery", "what GPU should I buy", "laptop"])
def test_not_stats(text):
    assert fastpath.stats_query(text) is None


def test_stats_reply():
    read = {"battery": lambda: {"percent": 63, "plugged": False, "left_s": 7500},
            "cpu_ram": lambda: {"cpu": 12, "ram_used_gb": 14.1, "ram_total_gb": 31.7},
            "gpu": lambda: {"temp_c": 44, "load": 3, "used_mb": 2560, "total_mb": 8188, "free_mb": 5600}}
    assert system.reply("battery", read) == "Battery 63%, about 2 hours 5 minutes left."
    assert system.reply("all", read) == ("Battery 63%, about 2 hours 5 minutes left. CPU at 12%. Memory 14.1 of "
                                         "31.7 GB in use. GPU 44 degrees, 3% busy, 2.5 of 8 GB of video memory used.")
    read["gpu"], read["battery"] = (lambda: None), (lambda: None)
    assert system.reply("gpu", read) == "I can't read the GPU right now."
    assert system.reply("battery", read) == "I can't read a battery on this computer."


def test_an_alarm_waits_for_the_voice_to_load():
    """A timer due while the app was off rang 7 s before the voice was ready, so it was silent."""
    import threading
    import time

    said, done = [], threading.Event()
    v = vsession.Voice(Config(home=Path("."), providers=()), Path("."), send=lambda t: None, on_phase=lambda p: None, wake_enabled=lambda: True)
    v.mouth = type("M", (), {"chime": lambda self, k: said.append("chime")})()
    v.say = lambda text: (said.append(text), done.set())
    v.alarm("Your timer is done.")
    time.sleep(0.6)
    assert said == []                                # still loading
    v.phase = "ready"
    assert done.wait(3) and said == ["chime", "Your timer is done."]


def test_hush_ends_the_speech_it_names_and_no_later_one():
    v = vsession.Voice(Config(home=Path("."), providers=()), Path("."), send=lambda t: None, on_phase=lambda p: None, wake_enabled=lambda: True)
    stops = []
    v.mouth, v.phase, v.reply_id = type("M", (), {"stop": lambda self: stops.append(1)})(), "speaking", 2
    v.hush(1)
    v.hush(0)
    assert stops == []
    v.hush(2)
    assert stops == [1]


def test_an_alarm_never_cuts_a_reply_and_alarms_ring_in_turn():
    """Say() bumped the speech generation, cutting the reply that was playing."""
    import threading
    import time

    said = []
    v = vsession.Voice(Config(home=Path("."), providers=()), Path("."), send=lambda t: None, on_phase=lambda p: None, wake_enabled=lambda: True)
    v.phase = "speaking"                              # a reply is playing
    v.mouth = type("M", (), {"chime": lambda self, k: None})()

    def say(text):
        said.append(text)
        v.phase = "speaking"
        threading.Timer(0.3, lambda: setattr(v, "phase", "ready")).start()
    v.say = say
    v.alarm("first")
    v.alarm("second")
    time.sleep(0.8)
    assert said == []                                 # still answering: nothing cut
    v.phase = "ready"
    deadline = time.time() + 5
    while len(said) < 2 and time.time() < deadline:
        time.sleep(0.05)
    assert sorted(said) == ["first", "second"]
