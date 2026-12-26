"""Focus sessions."""
import pytest

from desk_assistant.skills import fastpath, focus, timers


@pytest.mark.parametrize("text,want", [
    ("start a focus session", ("start", 1500)), ("Start a focus session for 50 minutes.", ("start", 3000)),
    ("pomodoro", ("start", 1500)), ("start a 45 minute focus session", ("start", 2700)),
    ("start a pomodoro please", ("start", 1500)), ("pomodoro for 50 minutes now", ("start", 3000)),
    ("Let's focus for an hour", ("start", 3600)), ("deep work for 90 minutes", ("start", 5400)),
    ("focus mode on", ("start", 1500)), ("stop the focus session", ("stop", 0)), ("end pomodoro", ("stop", 0)),
])
def test_focus_request(text, want):
    assert fastpath.focus_request(text) == want


@pytest.mark.parametrize("text", ["what is a pomodoro", "start my study session tomorrow", "how do I focus better",
                                  "set a timer for 10 minutes", "focus on the essay"])
def test_not_a_focus_request(text):
    assert fastpath.focus_request(text) is None


def test_minimizes_only_listed_open_windows_once_each():
    shown = []
    wins = [{"hwnd": 1, "exe": "Discord.exe"}, {"hwnd": 2, "exe": "discord.exe"}, {"hwnd": 3, "exe": "code.exe"},
            {"hwnd": 4, "exe": "spotify.exe"}, {"hwnd": 5, "exe": "steam.exe", "min": True},
            {"hwnd": 6, "exe": "whatsapp.exe"}]
    names = focus.minimize(wins, focus.DISTRACTING, lambda h, cmd: shown.append((h, cmd)))
    assert names == ["Discord", "WhatsApp"] and shown == [(1, 6), (2, 6), (6, 6)]   # music and work stay


def test_a_window_that_refused_is_not_claimed():
    names = focus.minimize([{"hwnd": 1, "exe": "discord.exe"}, {"hwnd": 2, "exe": "slack.exe"}], focus.DISTRACTING,
                           lambda h, c: None, is_min=lambda h: h == 2)
    assert names == ["Slack"]


def test_a_reminder_about_a_pomodoro_is_a_reminder():
    assert fastpath.focus_request("set a reminder for my pomodoro in 10 minutes") is None
    assert fastpath.focus_request("set a timer for 5 minutes for my focus session") is None


def test_cancel_all_timers_and_reminders_keeps_the_focus_session(tmp_path):
    t = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None)
    t.add(60, "")
    t.add(1500, "", "focus")
    t.cancel(None)
    assert [i["kind"] for i in t.pending()] == ["focus"]
    t.cancel_ids({t.pending()[0]["id"]})
    assert t.pending() == []


def test_his_own_list_and_a_broken_file(tmp_path):
    (tmp_path / "focus.json").write_text('{"minimize": ["Chrome.exe", "rm -rf /", 5]}', encoding="utf-8")
    assert focus.apps(tmp_path) == ("chrome.exe",)
    (tmp_path / "focus.json").write_text("{broken", encoding="utf-8")
    assert focus.apps(tmp_path) == focus.DISTRACTING
    assert focus.apps(tmp_path / "none") == focus.DISTRACTING


def test_texts_and_the_ring(tmp_path):
    assert focus.start_text(1500, ["Discord", "WhatsApp"]) == \
        "Focus session started: 25 minutes. I minimized Discord and WhatsApp."
    assert focus.start_text(1500, []) == "Focus session started: 25 minutes. Nothing distracting was open."
    assert focus.stop_text([]) == "There was no focus session running."
    assert timers.ring_text({"kind": "focus", "seconds": 1500, "label": ""}, 0) == \
        "Focus session done: 25 minutes. Take a five-minute break."
    t = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None)
    t.add(1500, "", "focus")
    assert timers.list_text(t.pending(), t.pending()[0]["set"]) == "Focus session: 25 minutes left."
    again = timers.Timers(tmp_path / "t.json", on_ring=lambda i, late: None)
    assert [i["kind"] for i in again.pending()] == ["focus"]          # kept across a restart
