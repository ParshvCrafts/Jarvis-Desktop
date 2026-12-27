import types

import pytest

from jarvis.control.commands import CONFIRM_S, Control
from jarvis.control.turns import Turns
from jarvis.control.uia import Target
from jarvis.control.windows import Receipt, Windows
from jarvis.skills.fastpath import Quiet

W = [{"hwnd": 1, "title": "a.py - Jarvis - Visual Studio Code", "exe": "Code.exe", "app": "Visual Studio Code", "rect": (0, 0, 800, 600), "min": False},
     {"hwnd": 2, "title": "b.rs - Orchard - Visual Studio Code", "exe": "Code.exe", "app": "Visual Studio Code", "rect": (0, 0, 800, 600), "min": False},
     {"hwnd": 3, "title": "Docs - Google Chrome", "exe": "chrome.exe", "app": "Google Chrome", "rect": (0, 0, 800, 600), "min": False}]


class Api:
    fg = 3
    def __init__(self): self.did, self.wins = [], list(W)
    def windows(self): return self.wins
    def foreground(self): return self.fg
    def hung(self, h): return False
    def ours(self, h): return h == 99
    def same_app(self, a, b): return False
    def bring_forward(self, h): self.did.append(h); self.fg = h


class Uia:
    def __init__(self):
        self.did = []
        self.found = [Target("button", "Refresh", (0, 0, 9, 9), frozenset({"invoke"}), n=1),
                      Target("tab", "Two", (0, 0, 9, 9), frozenset({"select"}), n=2)]

    def targets(self, hwnd, rect): return self.found

    def act(self, t, hwnd, app, confirmed=False):
        if t.kind == "button" and not confirmed:
            return Receipt("ask", "Press Refresh?")
        self.did.append((t.name, hwnd))
        return Receipt("done", "ok")

    def find(self, *a): self.did.append(a); return Receipt("done", "found")
    def unit(self, *a): self.did.append(a); return Receipt("done", "sel")
    def edit(self, *a): self.did.append(a); return Receipt("done", "edited")
    def undo(self, *a): self.did.append(a); return Receipt("done", "undone")
    def in_terminal(self): return self.terminal
    terminal = False
    def scroll(self, *a): self.did.append(a); return Receipt("done", "scrolled")
    def tab(self, *a): self.did.append(a); return Receipt("done", "tab")


class Code:
    """The extension's answers."""
    def __init__(self): self.did, self.next = [], []
    def is_front(self, w): return w["exe"] == "Code.exe"
    terminal = False
    def cursor(self): return "The cursor is in a terminal" if self.terminal else "other"
    def not_typing(self): return "The cursor is not in the file" if self.terminal else ""
    def do(self, verb, **a): self.did.append((verb, a)); return self.next.pop(0) if self.next else {"state": "done", "text": verb}


class Hands:
    def __init__(self): self.opened = []
    def open_url(self, p): self.opened.append(p["url"]); return {"ok": True, "verified": True, "page": "A page"}
    def app_list(self): return {"Calculator": "calc.exe", "Google Chrome": "chrome"}
    def open_app(self, p): self.opened.append(p["app"]); return {"ok": True, "app": p["app"], "verified": True}


class Voice:
    phase, why, followed = "ready", "", 0
    turn = None
    def follow(self, turn): self.followed, self.phase, self.turn = self.followed + 1, "command", turn
    def command_down(self, hold=True, turn=None): self.phase, self.turn = "ready" if self.why else "command", turn; return self.why
    def hear(self, text, turn=None): self.phase = "ready"; self.on_command(text, turn or self.turn)
    def command_up(self): self.phase = "ready"
    def command_cancel(self): self.phase = "ready"


class Screen:
    def __init__(self): self.said, self.marks = [], None
    def say(self, state, text, window=None): self.said.append((state, text))
    def labels(self, marks, hwnd): self.marks = marks
    def point(self, rects, hwnd): self.rings = rects
    def hide_labels(self): self.marks = None


class Rig:
    def __init__(self):
        self.now = 0.0
        self.turns, self.api, self.uia, self.hands, self.screen, self.voice = Turns(), Api(), Uia(), Hands(), Screen(), Voice()
        wins = Windows(self.turns, self.api, sleep=lambda s: None, clock=self._tick)
        self.c = Control(self.turns, wins, self.uia, self.hands, self.screen, self.voice, clock=lambda: self.now, code=Code(), spawn=lambda f: f())

    def _tick(self):
        self.now += 0.01
        return self.now

    def say(self, text):
        """Hold the key, speak, let go."""
        self.c.key_down()
        self.c.key_up()
        self.voice.hear(text)
        return self.screen.said[-1]


@pytest.fixture
def rig():
    return Rig()


def test_switching_asks_when_two_windows_match_and_the_number_decides(rig):
    state, text = rig.say("Switch to Code")
    assert state == "ask" and "Orchard" in text and rig.api.did == []
    assert rig.say("two")[0] == "done" and rig.api.did == [2]
    assert rig.say("two")[0] == "no" and rig.api.did == [2]                 # a number is used once


def test_a_correction_launches_only_the_last_app(rig):
    rig.say("Open Notepad, actually Firefox")
    assert rig.hands.opened == ["Firefox"]


def test_open_brings_an_open_app_forward_and_new_starts_another(rig):
    rig.api.fg = 1
    rig.say("open Chrome")
    assert rig.api.did == [3] and rig.hands.opened == []
    rig.say("open a new Chrome window")
    assert rig.hands.opened == ["Chrome"]


def test_what_is_not_a_command_does_nothing_at_all(rig):
    for text in ("what's the weather", "type open Chrome", "don't open Chrome", "", "delete"):
        assert rig.say(text)[0] == "no"
    assert rig.api.did == [] and rig.uia.did == [] and rig.hands.opened == []


def test_a_button_waits_for_a_tap_and_only_one(rig):
    rig.say("show numbers")
    assert rig.screen.marks == [(1, (0, 0, 9, 9)), (2, (0, 0, 9, 9))]
    assert rig.say("choose one")[0] == "ask" and rig.uia.did == [] and rig.screen.marks is None
    rig.c.key_tap()
    rig.c.key_tap()
    assert rig.uia.did == [("Refresh", 3)]


@pytest.mark.parametrize("between", ["late", "new command", "escape", "stop"])
def test_a_question_dies_with_time_or_anything_else_you_do(rig, between):
    rig.turns.on_stop.append(rig.c.forget)
    rig.say("show numbers")
    rig.say("one")
    if between == "late":
        rig.now += CONFIRM_S + 1
    elif between == "new command":
        rig.say("scroll down")
        rig.uia.did.clear()
    elif between == "escape":
        rig.c.other_key(0x1B)
    else:
        rig.turns.stop()
    rig.c.key_tap()
    assert rig.uia.did == []


def test_stop_or_typing_between_speaking_and_acting_wins(rig):
    for interrupt in (rig.turns.stop, lambda: rig.c.other_key(0x41)):
        rig.c.key_down()
        rig.c.key_up()
        interrupt()                                        # while whisper is still working
        rig.voice.hear("switch to Chrome")
        assert rig.api.did == [] and rig.screen.said[-1][1] == "Cancelled"


def test_typing_while_a_command_works_ends_it_with_the_reason(rig):
    rig.hands.open_app = lambda p: (rig.c.other_key(0x41), rig.turns.check())
    assert rig.say("open calculator") == ("no", "Stopped: you took over.")


def test_while_another_app_records_the_key_does_not_listen(rig):
    rig.voice.why = "Dictation is recording."
    rig.c.key_down()
    rig.c.key_up()
    assert rig.screen.said == [("no", "Dictation is recording.")]


def test_a_typed_command_works_from_its_own_panel(rig):
    rig.api.fg = 99                                        # the panel, which is never in the window list
    rig.c.typed("show numbers")
    assert rig.api.did == [1] and rig.screen.marks           # your window gets the focus back first
    rig.api.fg = 99
    rig.c.typed("find training loss")
    assert rig.c.code.did[-1][1]["words"] == "training loss"


def test_no_window_and_a_crash_are_said_plainly(rig):
    rig.api.wins = []
    assert rig.say("scroll down") == ("no", "No window is in front.")
    rig.api.wins = list(W)
    rig.uia.scroll = lambda *a: 1 / 0
    assert rig.say("scroll down")[0] == "no" and "ZeroDivisionError" in rig.screen.said[-1][1]
    assert rig.say("next tab")[0] == "done"                 # and the next one works


def test_help_lists_commands_and_the_names_you_see_help_whisper(rig):
    assert rig.say("what can I say")[0] == "help"
    assert "Switch to Code." in rig.c.vocab() and "Orchard - V" not in rig.c.vocab()


def test_old_numbers_and_numbers_typed_in_the_panel(rig):
    rig.say("show numbers")
    rig.now += 31
    assert rig.say("choose 2")[0] == "no" and rig.uia.did == []
    rig.say("show numbers")
    rig.api.fg = 99                                        # Jarvis's panel has the keyboard
    rig.c.typed("2")
    assert rig.api.fg == 3 and rig.uia.did == [("Two", 3)]


def test_the_enter_that_sends_a_typed_command_does_not_cancel_it(rig):
    jobs = []
    rig.c.spawn = jobs.append
    rig.c.typed("switch to chrome")
    rig.c.other_key(0x0D)
    jobs.pop()()
    assert rig.screen.said[-1][0] == "done"
    rig.c.typed("switch to chrome")
    rig.c.other_key(0x41)                                  # you typed on: your hands win
    jobs.pop()()
    assert "took over" in rig.screen.said[-1][1]


def test_the_end_of_an_old_command_does_not_write_over_stop_or_a_newer_one(rig):
    jobs = []
    rig.c.spawn = jobs.append
    rig.c.typed("switch to chrome")
    rig.c.typed("scroll down")
    jobs[0]()
    assert rig.screen.said == []
    jobs[1]()
    assert rig.screen.said[-1] == ("done", "scrolled")
    rig.c.typed("scroll down")
    rig.turns.stop()
    n = len(rig.screen.said)
    jobs[2]()
    assert len(rig.screen.said) == n and len(rig.uia.did) == 1


def test_a_tap_listens_until_you_stop_when_the_key_allows_it(rig):
    how = []
    rig.voice.command_down = lambda hold=True, turn=None: how.append(hold) or setattr(rig.voice, "phase", "command") or ""
    rig.c.key_tap()
    assert how == []                                       # Right Ctrl: a tap means nothing
    rig.c.tap_talks, rig.c.key = True, "the Copilot key"
    rig.c.key_tap()
    assert how == [False] and rig.screen.said[-1][0] == "listening"
    rig.c.key_tap()                                        # tapped again: done talking
    assert rig.voice.phase == "ready"
    rig.c.heard("show numbers", rig.c.turn)
    assert rig.screen.said[-1] == ("done", "Hold the Copilot key and say a number")


def test_a_row_stops_where_a_step_fails(rig):
    rig.uia.find = lambda *a: Receipt("no", "not here")
    state, text = rig.say("switch to Chrome, find zebra, then scroll down")
    assert state == "no" and "step 2 of 3" in text and not any(d[-2:] == ("down", 1) for d in rig.uia.did)


def test_again_repeats_scrolling_but_never_a_press(rig):
    rig.say("scroll down")
    assert rig.say("again twice")[0] == "done"
    assert [d[-2:] for d in rig.uia.did] == [("down", 1)] * 3
    rig.say("show numbers")
    rig.say("two")
    assert rig.say("again")[0] == "no" and rig.uia.did[-1] == ("Two", 3)


def test_find_next_counts_on(rig):
    rig.say("find loss")
    rig.say("find next")
    rig.say("find previous")
    assert [d[-1] for d in rig.uia.did] == [1, 2, 1]


@pytest.mark.parametrize("text", ["what's the weather in Austin", "switch to a cheaper plan", "open the door for him",
                                  "find training loss", "select all", "twelve", "stop", "again", "help"])
def test_after_the_wake_word_everything_else_still_goes_to_the_model(rig, text):
    assert rig.c.asked(text) is None and rig.api.did == [] and rig.uia.did == [] and rig.hands.opened == []


def test_hey_jarvis_switches_quietly_and_listens_on_for_a_number(rig):
    out = rig.c.asked("Switch to Chrome.")
    assert isinstance(out, Quiet) and rig.api.fg == 3 and rig.voice.followed == 0
    out = rig.c.asked("switch to Code")
    assert isinstance(out, Quiet) and rig.voice.followed == 0
    out.then()                                             # the panel does this once the answer is shown
    assert rig.voice.followed == 1
    rig.voice.hear("two")
    assert rig.api.did[-1] == 2


def test_a_follow_up_word_cannot_do_more_than_the_wake_word_can(rig):
    rig.c.asked("show numbers").then()
    rig.screen.said.clear()
    rig.voice.hear("select all")
    assert rig.uia.did == [] and "Hold" in rig.screen.said[-1][1]
    rig.screen.said.clear()
    rig.voice.hear("so anyway I told him")           # somebody talking: not a word about it
    rig.voice.hear("")
    assert rig.uia.did == [] and rig.screen.said == []
    rig.voice.hear("one")                            # a button still needs your hand
    assert rig.uia.did == [] and rig.screen.said[-1][0] == "ask"


def test_a_failed_hands_free_command_is_told_aloud(rig):
    rig.uia.scroll = lambda *a: Receipt("no", "This window doesn't let me scroll it.")
    out = rig.c.asked("scroll down")
    assert out == "This window doesn't let me scroll it." and not isinstance(out, Quiet)


@pytest.mark.parametrize("text, verb, args", [
    ("go to line 1,240", "line", {"n": 1240, "to": 0}), ("lines 10 to 20", "line", {"n": 10, "to": 20}),
    ("find training loss", "find", {"words": "training loss", "n": 0, "step": 1}),
    ("find the second training loss", "find", {"words": "training loss", "n": 2, "step": 1}),
    ("select everything after the second loss", "find", {"words": "loss", "n": 2, "side": "after"}),
    ("replace every loss with accuracy", "replace", {"words": "loss", "n": 0, "every": True, "by": "accuracy"}),
    ("delete that", "replace", {"words": "", "n": 0, "every": False, "by": ""}),
    ("select this function", "unit", {"how": "this", "what": "function"}), ("undo that", "undo", {}),
    ("next error", "problem", {"step": 1}), ("open control.py", "open", {"words": "control.py"}),
    ("show terminal", "view", {"which": "terminal"}), ("make that snake case", "style", {"how": "snake"}),
])
def test_in_vs_code_the_extension_does_it(rig, text, verb, args):
    rig.api.fg = 1
    assert rig.say(text)[0] == "done"
    assert rig.c.code.did == [(verb, args)] and rig.uia.did == []


def test_elsewhere_windows_does_it_and_code_words_say_where_they_work(rig):
    rig.say("replace the second loss with accuracy")
    assert rig.uia.did[-1] == (3, "chrome.exe Docs - Google Chrome", "loss", 2, "accuracy", False)
    assert rig.say("go to line 5")[1].startswith("That works in VS Code only") and rig.c.code.did == []
    rig.say("open terminal")
    assert rig.hands.opened == ["terminal"]


def test_delete_this_line_selects_it_first_and_only_then_deletes(rig):
    rig.say("delete the previous sentence")
    assert rig.uia.did == [(3, "previous", "sentence"), (3, "chrome.exe Docs - Google Chrome", "", 0, "", False)]
    rig.uia.did.clear()
    rig.uia.unit = lambda *a: Receipt("no", "no sentence")
    assert rig.say("delete the previous sentence")[0] == "no" and rig.uia.did == []     # else it deletes what was selected before


def test_a_rename_over_several_files_waits_for_the_key(rig):
    rig.api.fg = 1
    rig.c.code.next = [{"state": "ask", "text": "Rename a to b in 9 places across 3 files?", "at": {"version": 7}}]
    assert rig.say("rename this to batch size")[0] == "ask"
    assert rig.c.code.did == [("rename", {"to": "batch size"})]
    rig.c.key_tap()
    assert rig.c.code.did[-1] == ("rename", {"to": "batch size", "sure": {"version": 7}})


def test_two_files_with_one_name_are_offered_by_number(rig):
    rig.api.fg = 1
    rig.c.code.next = [{"state": "choose", "items": ["a/index.js", "b/index.js"]}]
    assert "2  b/index.js" in rig.say("open file index")[1]
    rig.say("two")
    assert rig.c.code.did[-1] == ("open", {"path": "b/index.js"})


@pytest.mark.parametrize("text", ["replace loss with accuracy", "delete this line", "undo that", "rename this to x", "save"])
def test_the_wake_word_alone_never_changes_text(rig, text):
    rig.api.fg = 1
    assert rig.c.asked(text) is None and rig.c.code.did == [] and rig.uia.did == []


@pytest.fixture
def pressed(monkeypatch):
    from jarvis.control import keys
    did = []
    monkeypatch.setattr(keys, "hands_off", lambda: True)
    monkeypatch.setattr(keys, "chord", lambda *a: did.append(a) or True)
    monkeypatch.setattr(keys, "clipboard_count", lambda: len(did))
    return did


def test_a_control_can_be_named_and_the_rules_stay_the_same(rig):
    assert rig.say("click two")[0] == "no"                 # a number without numbers
    assert rig.say("click the refresh button")[0] == "ask" and rig.uia.did == []
    rig.c.key_tap()
    assert rig.uia.did == [("Refresh", 3)]
    assert rig.say("click zebra")[0] == "no"
    rig.uia.found = [Target("link", "Docs home", (0, 0, 9, 9), frozenset({"invoke"})), Target("link", "Docs API", (0, 20, 9, 29), frozenset({"invoke"}))]
    assert rig.say("click docs")[0] == "ask" and [m[0] for m in rig.screen.marks] == [1, 2]
    rig.say("two")
    assert rig.uia.did[-1] == ("Docs API", 3)


def test_where_points_and_touches_nothing(rig):
    assert rig.say("where is the refresh button")[0] == "done"
    assert rig.screen.rings == [(0, 0, 9, 9)] and rig.uia.did == []
    assert isinstance(rig.c.asked("where is refresh"), Quiet) and rig.c.asked("where is Austin") is None


@pytest.mark.parametrize("text", ["press enter", "press control enter", "press delete", "press alt f4", "press the windows key",
                                  "press f5", "press control w"])
def test_keys_that_send_delete_or_close_are_yours(rig, pressed, text):
    assert rig.say(text)[0] == "no" and pressed == []


def test_allowed_keys_go_to_your_window_but_not_to_a_terminal(rig, pressed):
    assert rig.say("press control f") == ("done", "Pressed ctrl+f") and pressed == [(ord("F"), 0x11)]
    rig.uia.terminal = True
    assert rig.say("copy that")[0] == "no" and len(pressed) == 1        # Ctrl+C there ends your program
    rig.uia.terminal = False
    rig.api.wins = [dict(W[2], exe="WindowsTerminal.exe")]
    assert rig.say("paste")[0] == "no" and len(pressed) == 1


def test_browser_words_need_a_browser_and_say_when_nothing_changed(rig, pressed):
    assert rig.say("new tab")[0] == "unconfirmed" and pressed == [(ord("T"), 0x11)]
    rig.api.fg = 1
    assert rig.say("new tab")[0] == "no" and len(pressed) == 1


def test_searching_and_addresses(rig):
    rig.say("search for faiss & cosine")
    rig.say("go to arxiv dot org")
    assert rig.hands.opened == ["https://www.google.com/search?q=faiss+%26+cosine", "https://arxiv.org"]


# --- words, Stop and keys that cross each other ------------------------------------------------------------------
def test_words_from_the_room_do_not_become_a_command_because_the_key_went_down_meanwhile(rig):
    rig.c.asked("show numbers").then()
    room = rig.voice.turn
    rig.c.key_down()                                       # while whisper still works on what a video said
    rig.voice.hear("delete that", room)
    assert rig.uia.did == [] and rig.screen.said[-1][0] == "listening"


def test_a_tap_over_the_follow_up_listening_starts_a_command_of_its_own(rig):
    rig.c.tap_talks = True
    rig.c.asked("show numbers").then()
    rig.c.key_tap()
    assert rig.voice.phase == "command" and rig.c.turn.by_key
    rig.voice.hear("select all")
    assert len(rig.uia.did) == 1


def test_stop_while_a_spoken_command_is_being_looked_at(rig):
    def slow(hwnd, rect):
        rig.turns.stop()
        return [Target("button", "Austin", (0, 0, 9, 9), frozenset({"invoke"}), n=1)]
    rig.uia.targets = slow
    assert rig.c.asked("where is Austin") == "Stopped" and not hasattr(rig.screen, "rings")
    said = rig.turns.stops
    rig.turns.stop()                                       # after you spoke, before the words got here
    assert rig.c.asked("scroll down", said) == "Stopped" and rig.uia.did == []


def test_a_question_that_comes_after_stop_is_not_asked(rig):
    rig.api.fg = 1
    rig.c.code.do = lambda verb, **a: rig.turns.stop() or {"state": "ask", "text": "Rename?", "at": {}}
    rig.say("rename this to x")
    assert rig.c.question is None


def test_after_the_wake_word_a_number_opens_no_menu_and_no_link(rig):
    rig.uia.found = [Target("link", "Docs page", (0, 0, 9, 9), frozenset({"invoke"}), n=1),
                     Target("button", "More", (0, 0, 9, 9), frozenset({"expand"}), n=2), Target("tab", "Two", (0, 0, 9, 9), frozenset({"select"}), n=3)]
    for n, did in ((1, 0), (2, 0), (3, 1)):
        rig.c.asked("show numbers").then()
        rig.voice.hear(str(n))
        assert len(rig.uia.did) == did and (did or rig.screen.said[-1][0] == "ask")
    rig.say("show numbers")
    assert rig.say("one")[0] == "done"                     # with the key: as before


def test_what_belongs_to_the_model_reaches_it(rig):
    rig.uia.found = [Target("button", "Track my order status", (0, 0, 9, 9), frozenset({"invoke"}), n=1)]
    rig.hands.app_list = lambda: {"Skype for Business Recording Manager": "x", "Google Chrome": "chrome"}
    rig.say("scroll down")
    n = len(rig.uia.did)
    for text in ("say that again", "repeat that", "give me the numbers", "start recording", "where is my order", "scroll down and where is Austin"):
        assert rig.c.asked(text) is None, text
    rig.uia.targets = lambda *a: 1 / 0
    assert rig.c.asked("where is Track") is None and len(rig.uia.did) == n
    rig.say("scroll down")
    rig.now += 31
    assert rig.c.asked("again") is None


def test_an_edit_in_vs_code_needs_the_cursor_in_the_file(rig):
    rig.api.fg, rig.c.code.terminal = 1, True
    for text in ("delete that", "delete this line", "rename this to x", "undo that", "make that snake case"):
        assert rig.say(text)[0] == "no", text
    assert rig.c.code.did == []
    assert rig.say("save")[0] == "done"


def test_copy_says_whether_something_was_copied(rig, pressed, monkeypatch):
    from jarvis.control import keys
    assert rig.say("copy") == ("done", "Copied")
    monkeypatch.setattr(keys, "clipboard_count", lambda: 5)
    assert rig.say("copy")[0] == "no"


def test_no_key_goes_into_the_terminal_of_vs_code(rig, pressed):
    rig.api.fg, rig.c.code.terminal = 1, True
    for text in ("press control c", "close tab", "copy"):
        assert rig.say(text)[0] == "no" and "terminal" in rig.screen.said[-1][1]
    assert pressed == []
    rig.c.code.terminal = False
    assert rig.say("press escape")[0] == "done"


def test_the_audit_says_which_commands_ran_and_never_what_was_said(rig):
    told = []
    rig.c.record = lambda verbs, by, ok, started, why: told.append((verbs, by, ok, why))
    rig.say("find my secret diary, then scroll down")
    rig.c.asked("switch to Code")
    rig.say("what's the weather")                          # not a command: nothing was done
    assert told == [(["find", "scroll"], "voice", True, ""), (["switch"], "asked", False, "ask")]
    rig.c.guide = types.SimpleNamespace(start=lambda *a: None, end=lambda: None)
    rig.say("show me how to export")
    assert told[-1] == (["guide"], "voice", True, "")     # it goes on by itself; it did not fail


def test_hands_free_can_be_switched_off_alone(rig):
    rig.c.hands_free = False
    assert rig.c.asked("scroll down") is None and rig.uia.did == []
    assert rig.say("scroll down")[0] == "done"


@pytest.mark.parametrize("text", ["show numbers", "find bank", "scroll down", "next tab", "click copy", "select all", "copy",
                                  "where is the search box", "replace a with b", "undo that", "show me how to export"])
def test_inside_a_password_manager_nothing_is_read_or_done(rig, text):
    for exe, title in (("KeePass.exe", "Database"), ("keeperpasswordmanager.exe", "Vault"), ("chrome.exe", "Bitwarden - Google Chrome")):
        rig.api.wins = [dict(W[2], exe=exe, title=title)]
        rig.uia.targets = lambda *a: pytest.fail("read")
        assert rig.say(text)[0] == "no" and rig.uia.did == []
        assert rig.c.asked("where is refresh") is None


def test_on_the_desktop_nothing_acts_on_the_window_behind(rig, pressed):
    rig.api.fg = 555
    for text in ("paste", "scroll down", "next tab", "delete that"):
        assert rig.say(text) == ("no", "No window is in front.")
    assert rig.api.did == [] and rig.uia.did == [] and pressed == []


def test_after_the_wake_word_a_list_item_asks_too(rig):
    rig.uia.found = [Target("list item", "Speakers", (0, 0, 9, 9), frozenset({"select"}), n=1)]
    rig.c.asked("show numbers").then()
    rig.voice.hear("one")
    assert rig.uia.did == [] and rig.screen.said[-1][0] == "ask"


@pytest.mark.parametrize("w", [{"exe": "wsl.exe"}, {"exe": "python3.13.exe"}, {"exe": "tool.exe", "console": True}])
def test_a_console_of_any_program_gets_no_key(rig, pressed, w):
    rig.api.wins = [{**W[2], "title": "x", **w}]
    assert rig.say("paste")[0] == "no" and pressed == []
