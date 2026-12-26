"""Timers, focus and stats on both routes: the fast path and the model's tools."""
import datetime as dt

import pytest

from desk_assistant.skills import fastpath, reflexes, timers


class Arms:
    def wins(self):
        return []


def make(tmp_path, clock=lambda: 1_000_000.0):
    t = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None, clock=clock)
    r = reflexes.Reflexes(t, Arms(), tmp_path, user32=None, clock=clock,
                          stats=lambda what: f"<{what}>")
    return r, t


@pytest.mark.parametrize("text,kind,secs", [
    ("Can you set a timer for five minutes?", "timer", 300),
    ("could you please set a timer for 10 minutes", "timer", 600),
    ("I want you to set a 3 minute timer.", "timer", 180),
    ("set a timer for five minutes for me", "timer", 300),
    ("set a timer for 5 minutes, please", "timer", 300),
    ("can you remind me in 20 minutes to stretch", "reminder", 1200),
])
def test_polite_timer_requests_parse(text, kind, secs):
    got = fastpath.timer_request(text)
    assert got is not None and got[0] == kind and got[1] == secs
    assert got[2] in ("", "stretch")


def test_a_focus_request_and_the_compound_question(tmp_path):
    r, t = make(tmp_path)
    assert r.fast("can you start a focus session?").startswith("Focus session started: 25 minutes.")
    assert [i["kind"] for i in t.pending()] == ["focus"]
    out = r.fast("what's the current battery of my laptop and what's the current time? Answer in really short.")
    assert out.startswith("<battery> It's ")


@pytest.mark.parametrize("text,what", [
    ("what's the current battery of my laptop", "battery"), ("how much charge is left", "battery"),
    ("is my laptop charging", "battery"), ("what's the current time", "time"), ("what day is it today", "date"),
    ("how's the gpu temperature", "gpu"), ("how much memory am I using", "ram"),
])
def test_vocab_questions(text, what):
    assert fastpath.vocab_query(text) == what


@pytest.mark.parametrize("text", ["my battery died yesterday, what should I do", "what time is my meeting",
                                  "how do I replace the battery in my laptop", "what is a gpu",
                                  "how much time is left on my timer"])
def test_not_vocab_questions(text):
    assert fastpath.vocab_query(text) is None


def test_a_mixed_request_goes_to_the_model_whole_and_nothing_runs(tmp_path):
    r, t = make(tmp_path)
    assert r.fast("set a timer for 5 minutes and email my professor") is None
    assert t.pending() == []                                         # planned, never half-done


def test_two_commands_at_once(tmp_path):
    r, t = make(tmp_path)
    out = r.fast("set a timer for 5 minutes and remind me in an hour to call mom")
    assert "5 minutes" in out and len(t.pending()) == 2


def test_an_hour_and_a_half_is_one_timer_not_two_parts(tmp_path):
    r, t = make(tmp_path)
    r.fast("set a timer for an hour and a half")
    assert [i["seconds"] for i in t.pending()] == [5400]


def test_timer_action_set_list_cancel(tmp_path):
    r, t = make(tmp_path)
    out = r.timer_action({"action": "set", "kind": "reminder", "seconds": 600, "label": "stretch\nnow"})
    assert out["ok"] and t.pending()[0]["label"] == "stretch now"
    assert "stretch" in r.timer_action({"action": "list"})["message"]
    assert r.timer_action({"action": "cancel", "kind": "reminder"})["ok"] and t.pending() == []


def test_timer_action_at_a_clock_time(tmp_path):
    now = dt.datetime(2026, 11, 1, 14, 0).timestamp()
    r, t = make(tmp_path, clock=lambda: now)
    assert r.timer_action({"action": "set", "kind": "reminder", "at": "3:30 pm", "label": "lecture"})["ok"]
    assert t.pending()[0]["due"] == pytest.approx(now + 5400)
    assert r.timer_action({"action": "set", "at": "half past"})["ok"] is False


@pytest.mark.parametrize("p", [{"action": "set"}, {"action": "set", "seconds": True}, {"action": "set", "seconds": 0},
                               {"action": "set", "seconds": 10**9}, {"action": "set", "kind": "focus", "seconds": 60},
                               {"action": "nuke"}, {"action": "cancel", "kind": "focus"}])
def test_timer_action_refuses_bad_input(tmp_path, p):
    r, t = make(tmp_path)
    assert r.timer_action(p)["ok"] is False and t.pending() == []


def test_focus_and_status_actions(tmp_path):
    r, t = make(tmp_path)
    assert r.focus_action({"action": "start", "minutes": 50})["message"].startswith("Focus session started: 50 min")
    assert r.focus_action({"action": "start", "minutes": 0})["ok"] is False
    assert r.focus_action({"action": "stop"})["message"] == "Focus session ended."
    assert r.status_action({"what": "battery"})["message"] == "<battery>"
    assert r.status_action({"what": "rm -rf"})["ok"] is False


# --- edge cases ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["how much time is left?", "check my memory", "what's in my memory", "what is RAM",
                                  "how's my day", "what's my day look like", "do you have time"])
def test_vocab_never_hijacks_other_questions(text):
    assert fastpath.vocab_query(text) is None


def test_a_task_after_a_local_question_is_never_dropped(tmp_path):
    r, t = make(tmp_path)
    for text in ("Check my battery. Reply to Mom that I'll be late.", "What time is it? Respond to the professor's email",
                 "what time is it? be sure to warn me if it's late"):
        assert r.fast(text) is None, text                           # all of it goes to the model
    assert r.fast("what time is it? answer in really short").startswith("It's ")


def test_weather_at_home_is_local_alone_and_goes_to_the_model_in_company(tmp_path):
    r, t = make(tmp_path)
    r.weather = lambda: "It's 20 degrees."
    assert r.fast("what's the weather?") == r.fast("Hey Jarvis, what's the weather? Answer briefly.") == "It's 20 degrees."
    assert r.fast("what's the weather and set a timer for 5 minutes") is None and t.pending() == []


def test_i_need_to_focus_is_not_a_command():
    assert fastpath.focus_request("I need to focus.") is None
    assert fastpath.focus_request("help me focus") is None


def test_cancel_by_label_and_an_honest_nothing(tmp_path):
    """The model cancelled kind "timer" for a reminder, got "no timer", and said "cancelled"."""
    r, t = make(tmp_path)
    r.timer_action({"action": "set", "kind": "reminder", "seconds": 540, "label": "drink water"})
    miss = r.timer_action({"action": "cancel", "kind": "timer"})
    assert miss["verified"] is False and "nothing was cancelled" in miss["message"] and len(t.pending()) == 1
    hit = r.timer_action({"action": "cancel", "kind": "timer", "label": "Water"})
    assert hit["verified"] is True and t.pending() == []
