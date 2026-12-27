"""The rules around UI Automation. The calls themselves run against a real Chrome: scripts/control_live.py."""
import threading
import time

import pytest

from jarvis.control.turns import Stopped, Turns
from jarvis.control.uia import MAX_STUCK, Target, Uia, number_targets, sentence_at, verdict


def t(kind, name="x", can=("invoke",), rect=(0, 0, 50, 20), password=False):
    return Target(kind, name, rect, frozenset(can), password)


@pytest.mark.parametrize("target, want", [
    (t("tab", "Inbox", ("select",)), "go"), (t("tree item", "src", ("select", "expand")), "go"),
    (t("text box", "", ()), "go"), (t("link", "Read docs"), "go"), (t("drop-down", "", ("expand",)), "go"),
    (t("button", "File", ("expand",)), "go"),
    (t("button", "Refresh"), "tap"), (t("check box", "Dark mode", ("toggle",)), "tap"), (t("menu item", "Copy"), "tap"),
    (t("list item", "Row"), "tap"),                                    # cannot be selected, only activated
    (t("button", "Send"), "no"), (t("button", "Place your order"), "no"), (t("link", "Sign out"), "no"),
    (t("menu item", "Delete repository"), "no"), (t("button", "Pay $4.99"), "no"), (t("button", "SUBMIT"), "no"),
    (t("button", "Approve and run", ("expand",)), "no"), (t("button", ""), "no"), (t("link", ""), "no"),
    (t("text box", "Password", (), password=True), "no"), (t("button", "Label only", ()), "no"),
])
def test_what_a_number_may_do(target, want):
    assert verdict(target, "chrome.exe Some page") == want


def test_some_apps_are_off_limits_whatever_the_control():
    for app in ("Bitwarden.exe vault", "chrome.exe 1Password - Chrome", "consent.exe", "mstsc.exe server"):
        assert verdict(t("tab", "Items", ("select",)), app) == "no"


def test_words_inside_words_are_not_refused():
    assert verdict(t("button", "Paypal logo colours"), "a") == "tap" and verdict(t("button", "Sender list"), "a") == "tap"


def test_numbers_run_in_reading_order_without_doubles_or_strays():
    got = number_targets([t("button", "low", rect=(10, 300, 60, 320)), t("button", "right", rect=(200, 11, 260, 30)),
                          t("list item", "row", rect=(10, 10, 100, 30)), t("link", "row link", rect=(11, 10, 100, 31)),
                          t("button", "outside", rect=(900, 10, 950, 30)), t("button", "flat", rect=(10, 50, 60, 50))],
                         (0, 0, 800, 600))
    assert [(x.n, x.name) for x in got] == [(1, "row link"), (2, "right"), (3, "low")]


def test_the_sentence_around_the_caret():
    s = "First one. The loss fell to 3.5 today! Was it real? Yes."

    def at(caret, how):
        a, b = sentence_at(s[:caret], s[caret:], how)
        return s[caret + a:caret + b]
    mid = s.index("fell")
    assert at(mid, "this") == "The loss fell to 3.5 today!"
    assert at(mid, "previous") == "First one."
    assert at(mid, "next") == "Was it real?"
    assert at(len(s), "previous") == "Yes." and at(0, "this") == "First one."
    assert sentence_at("", "First one.", "previous") is None and sentence_at("", "", "this") is None


class NoCom(Uia):
    def _connect(self):
        self.ia = object()


def test_an_app_that_never_answers_costs_its_time_limit_not_jarvis():
    u, release = NoCom(Turns(), lambda: 1), threading.Event()
    for _ in range(MAX_STUCK):
        with pytest.raises(TimeoutError):
            u._call(lambda: release.wait(20), 0.05)
    t0 = time.perf_counter()
    with pytest.raises(TimeoutError):                      # no fifth thread for a broken machine
        u._call(lambda: 1, 5)
    assert time.perf_counter() - t0 < 1
    release.set()
    for w in u.left_behind:
        w.thread.join(5)
        assert not w.thread.is_alive()
    assert u._call(lambda: 7, 5) == 7                      # and it recovers


def test_stop_reaches_an_effect_waiting_on_the_worker():
    g = Turns()
    u, did, inside, go = NoCom(g, lambda: 1), [], threading.Event(), threading.Event()

    def job():
        inside.set()
        go.wait(5)
        g.issue(did.append, 1)
    err = []

    def run():
        with g.running(g.begin()):
            try:
                u._call(job, 5)
            except Stopped as e:
                err.append(e)
    th = threading.Thread(target=run)
    th.start()
    assert inside.wait(5)
    g.stop()
    go.set()
    th.join(5)
    assert did == [] and len(err) == 1


# --- a text whose app counts wrongly, as Chrome does ---------------------------------------------------------------
class Range:
    """FindText lands `drift` characters late, and moving by characters skips the picture (one more per move over it)."""

    def __init__(self, text, a=0, b=None, drift=0):
        self.t, self.a, self.b, self.drift = text, a, len(text) if b is None else b, drift

    def Clone(self): return Range(self.t, self.a, self.b, self.drift)
    def GetText(self, n): return self.t[self.a:self.b] if n < 0 else self.t[self.a:self.b][:n]

    def MoveEndpointByRange(self, mine, other, its):
        at = (other.a, other.b)[its]
        self.a, self.b = (at, max(at, self.b)) if mine == 0 else (min(self.a, at), at)

    def MoveEndpointByUnit(self, which, _unit, n):
        at = (self.a, self.b)[which]
        to = max(0, min(len(self.t), at + n))
        to += (self.t[min(at, to):max(at, to)].count("\ufffc") > 0) * (1 if n > 0 else -1)
        self.a, self.b = (to, max(to, self.b)) if which == 0 else (min(self.a, to), to)

    def FindText(self, words, _back, _case):
        i = self.t.lower().find(words.lower(), self.a, self.b)
        return None if i < 0 else Range(self.t, i + self.drift, i + self.drift + len(words), self.drift)


class Doc:
    def __init__(self, text, drift): self.r = Range(text, drift=drift)
    DocumentRange = property(lambda self: self.r.Clone())


PAGE = "Notes\nThe loss fell. Then\nthe LOSS rose.\n\ufffc \nRead docs\nThe loss appears here, a loss."


@pytest.mark.parametrize("drift", [0, 1, 3])
def test_words_are_selected_where_they_are_even_when_the_app_counts_wrongly(drift):
    import re
    p, u = Doc(PAGE, drift), Uia(Turns(), lambda: 1)
    places = [m.span() for m in re.finditer("loss", PAGE, re.I)]
    for n, (a, b) in enumerate(places, 1):
        r = u._range(p, "loss", n, a, b)
        assert (r.a, r.b) == (a, b)
    r = u._range(p, "then the loss", 1, 21, 34)
    assert r is None or r.GetText(-1) == "Then\nthe LOSS"
    assert u._range(p, "loss", 1, 0, 4) is None              # not those words: refused


def test_next_sentence_moves_on_and_starts_after_the_line_end():
    p, u = Doc(PAGE, 1), Uia(Turns(), lambda: 1)
    here = Range(PAGE, 6, 20)                                # "The loss fell." is selected
    assert u._sentence(p, here, "this").GetText(-1) == "The loss fell."
    r = u._sentence(p, here, "next")
    assert r.GetText(-1).startswith("Then")
    assert u._sentence(p, r, "previous").GetText(-1) == "The loss fell."


# --- using one control ---------------------------------------------------------------------------------------------
class El:
    """A control as Windows gives it: still there, enabled, itself on top."""
    CurrentIsEnabled, CurrentIsOffscreen = True, False

    def __init__(self): self.did = []
    def BuildUpdatedCache(self, _): return self
    def Invoke(self): self.did.append("invoke")
    def Select(self): self.did.append("select"); self.CurrentIsSelected = True


class OneControl(NoCom):
    def __init__(self, turns, target, fg=1):
        super().__init__(turns, lambda: self.fg)
        self.fg, self.now, self.top, self.details = fg, target, target.el, None

    def _connect(self):
        u = self

        class Ia:
            RawViewWalker = type("W", (), {"GetParentElement": staticmethod(lambda e: None)})
            def ElementFromPoint(self, _): return u.top
            def CompareElements(self, a, b): return a is b
        self.ia = Ia()

    def _target(self, el): return self.now
    def _pattern(self, el, *_): return el


def one(kind="button", name="Refresh", can=("invoke",)):
    target = t(kind, name, can)
    target.el = El()
    g = Turns()
    return g, target, OneControl(g, target)


def test_a_button_waits_for_the_tap_and_is_pressed_once():
    g, target, u = one()
    assert u.act(target, 1, "chrome.exe").state == "ask" and target.el.did == []
    assert u.act(target, 1, "chrome.exe", confirmed=True).state == "unconfirmed" and target.el.did == ["invoke"]


@pytest.mark.parametrize("change, why", [
    (lambda u, el: setattr(u, "fg", 2), "front"), (lambda u, el: setattr(u, "top", El()), "covers"),
    (lambda u, el: setattr(u, "now", t("button", "Delete")), "changed"),
    (lambda u, el: setattr(u, "now", t("button", "Refresh", rect=(0, 40, 50, 60))), "moved"),
    (lambda u, el: setattr(el, "CurrentIsEnabled", False), "switched off")])
def test_a_control_that_is_not_as_you_saw_it_is_not_pressed(change, why):
    g, target, u = one()
    change(u, target.el)
    r = u.act(target, 1, "chrome.exe", confirmed=True)
    assert r.state == "no" and why in r.text and target.el.did == []


def test_selectable_things_with_a_dangerous_name():
    assert verdict(t("list item", "Delete", ("select",)), "chrome.exe") == "no"          # a menu made of list items
    assert verdict(t("tab", "How to delete a git branch", ("select",)), "chrome.exe") == "tap"
    g, target, u = one("radio button", "Dark", ("select",))
    assert u.act(target, 1, "x").state == "ask"
    assert u.act(target, 1, "x", confirmed=True).state == "done" and target.el.did == ["select"]


def test_an_app_that_wakes_up_after_the_time_limit_is_not_acted_on(monkeypatch):
    from jarvis.control import uia
    monkeypatch.setattr(uia, "CALL_S", 0.05)
    monkeypatch.setattr(Uia._call, "__defaults__", (0.05,))
    g, target, u = one()
    wake = threading.Event()
    target.el.BuildUpdatedCache = lambda _: wake.wait(5) and target.el
    with g.running(g.begin()):
        r = u.act(target, 1, "chrome.exe", confirmed=True)
    assert r.state == "no" and "did nothing" in r.text
    wake.set()
    u.left_behind[0].thread.join(5)
    assert target.el.did == []


def test_a_name_means_the_closest_control():
    from jarvis.control.uia import by_name
    found = [t("button", "Sign up for free"), t("link", "Sign up"), t("link", "Why sign up?"), t("text box", "Search"), t("button", "Search")]
    assert [x.name for x in by_name(found, "sign up")] == ["Sign up"]
    assert [x.name for x in by_name(found, "Sign up", "button")] == ["Sign up for free"]
    assert [x.kind for x in by_name(found, "search", "box")] == ["text box"]
    assert [x.n for x in by_name(found, "search")] == [1, 2]
    assert [x.name for x in by_name(found, "sign up", "tab")] == ["Sign up"]        # you got the kind wrong
    assert by_name(found, "zebra") == [] and by_name(found, "?") == []


def test_line_ends_and_hard_spaces_do_not_make_a_text_different():
    from jarvis.control.uia import _same
    assert _same("a\r\nb\u00a0c\n", "a\nb c") and not _same("a b", "a  b") and not _same("a", "b")


# --- changing text, and taking it back -----------------------------------------------------------------------------
class Field(NoCom):
    """A text field with an undo of its own. steps: how many states one voice edit leaves in it (Notepad 1, others 2)."""

    def __init__(self, monkeypatch, text, steps=1):
        super().__init__(Turns(), lambda: 1)
        from jarvis.control import keys
        self.history, self.future, self.steps, self.sel, self.edits_until = [text], [], steps, (0, 0), 99
        self.el = type("E", (), {"CurrentHasKeyboardFocus": True})()
        monkeypatch.setattr(keys, "hands_off", lambda: True)
        monkeypatch.setattr(keys, "write", self.write)
        monkeypatch.setattr(keys, "chord", self.chord)
    text = property(lambda self: self.history[-1])
    DocumentRange = property(lambda self: Range(self.text))
    def _connect(self): pass
    def _pattern(self, *_): return self
    def _writable(self, *_): return self.el, self

    def _select(self, p, r, text, said):
        from jarvis.control.windows import Receipt
        self.sel, self.edits_until = (r.a, r.b), self.edits_until - 1
        return Receipt("done", said) if self.edits_until >= 0 else Receipt("no", "The cursor left that text.")

    def write(self, new):
        a, b = self.sel
        if self.steps == 2:
            self.history.append(self.text[:a] + self.text[b:])
            self.history.append(self.text[:a] + new + self.text[a:])
        else:
            self.history.append(self.text[:a] + new + self.text[b:])
        return True

    def chord(self, vk, *mods):
        src, to = (self.history, self.future) if vk == ord("Z") else (self.future, self.history)
        if vk in (ord("Z"), ord("Y")) and len(src) > (vk == ord("Z")):
            to.append(src.pop())
        return True


def test_a_word_is_never_changed_inside_another_one(monkeypatch):
    f = Field(monkeypatch, "the category of cat food, cat")
    assert f.edit(1, "x", "cat", 0, "dog", every=True).text == "Changed 2 places" and f.text == "the category of dog food, dog"
    f = Field(monkeypatch, "a glossary")
    assert f.edit(1, "x", "loss", 0, "gain").state == "no" and f.text == "a glossary"


@pytest.mark.parametrize("steps", [1, 2])
def test_undo_takes_back_all_places_and_nothing_you_typed(monkeypatch, steps):
    f = Field(monkeypatch, "cat cat cat", steps)
    f.history.insert(0, "")                                # your own typing, one undo further back
    f.edit(1, "x", "cat", 0, "dog", every=True)
    assert f.text == "dog dog dog" and f.undo(1).state == "done" and f.text == "cat cat cat"


def test_an_edit_that_stops_halfway_says_so_and_can_be_undone(monkeypatch):
    f = Field(monkeypatch, "cat cat cat")
    f.edits_until = 2
    r = f.edit(1, "x", "cat", 0, "dog", every=True)
    assert r.state == "unconfirmed" and "2 of 3" in r.text and f.text == "cat dog dog"
    assert f.undo(1).state == "done" and f.text == "cat cat cat"


def test_an_app_that_would_undo_your_typing_too_gets_it_back(monkeypatch):
    f = Field(monkeypatch, "my cat")
    f.edit(1, "x", "cat", 0, "dog")
    f.history = ["", "my dog"]                             # typing and edit are one step in this app
    assert f.undo(1).state == "no" and f.text == "my dog"


def test_a_refused_undo_can_be_said_again(monkeypatch):
    f = Field(monkeypatch, "my cat")
    f.edit(1, "x", "cat", 0, "dog")
    f.el.CurrentHasKeyboardFocus = False
    assert "cursor" in f.undo(1).text
    f.el.CurrentHasKeyboardFocus = True
    assert f.undo(1).state == "done" and f.text == "my cat"


def test_an_app_that_takes_a_word_back_in_pieces(monkeypatch):
    """Chrome 12-26: accuracy, ac, gone."""
    f = Field(monkeypatch, "loss, loss")
    f.edit(1, "x", "loss", 0, "accuracy", every=True)
    f.history = ["your typing", "loss, loss", "loss, ", "loss, ac", "loss, accuracy", ", accuracy", "ac, accuracy", "accuracy, accuracy"]
    assert f.undo(1).state == "done" and f.text == "loss, loss"


def test_an_undo_that_goes_too_far_after_a_good_step_is_put_back_whole(monkeypatch):
    f = Field(monkeypatch, "loss, loss")
    f.edit(1, "x", "loss", 0, "accuracy", every=True)
    f.history = ["", "loss, accuracy", "accuracy, accuracy"]
    assert f.undo(1).state == "no" and f.text == "accuracy, accuracy"


def test_an_undo_that_gets_stuck_halfway_is_put_back(monkeypatch):
    f = Field(monkeypatch, "my cat")
    f.edit(1, "x", "cat", 0, "cats")
    f.history = ["my ", "my cats"]                         # the app joined your "cat" with the edit
    assert f.undo(1).state == "no" and f.text == "my cats"


def test_undo_stops_when_you_click_elsewhere(monkeypatch):
    f = Field(monkeypatch, "cat cat")
    f.edit(1, "x", "cat", 0, "dog", every=True)
    chord, sent = f.chord, []

    def leave(vk, *m):
        sent.append(vk)
        f.el.CurrentHasKeyboardFocus = False
        return chord(vk, *m)
    monkeypatch.setattr("jarvis.control.keys.chord", leave)
    assert f.undo(1).state == "unconfirmed" and sent == [ord("Z")]


@pytest.mark.parametrize("name", ["Sign-out", "Log-in", "Sends money", "Make payment", "Move to Bin", "Deletes account"])
def test_other_spellings_of_what_is_never_pressed(name):
    assert verdict(Target("link", name, (0, 0, 9, 9), frozenset({"invoke"})), "chrome.exe Shop") == "no"
