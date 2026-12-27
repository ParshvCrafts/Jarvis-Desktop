import threading

import pytest

from jarvis.control import intents
from jarvis.control.guide import REPLANS, STEP_S, Guide, labels, planner, read_plan, request
from jarvis.control.intents import Cmd, Miss
from jarvis.control.uia import Target
from jarvis.core.llm import LLMError

GOOD = '{"steps": [{"say": "Click the View tab", "control": "View"}, {"say": "Click Freeze Panes", "control": "Freeze Panes"}]}'


@pytest.mark.parametrize("reply, plan", [
    (GOOD, [("Click the View tab", "View"), ("Click Freeze Panes", "Freeze Panes")]),
    ("Sure!\n```json\n" + GOOD + "\n```", [("Click the View tab", "View"), ("Click Freeze Panes", "Freeze Panes")]),
    ('{"steps": []}', []), ("I can do that for you.", None), ('{"steps": "View"}', None), ('{"steps": [{}]}', None),
    ('{"steps": [{"control": "View"}]}', [("Click View", "View")]), ('{"steps": [{"say": "x"}]}', [("x", "")]),
    ('{"steps": [' + ",".join(['{"say": "x"}'] * 9) + "]}", None)])
def test_only_a_real_plan_counts(reply, plan):
    assert read_plan(reply) == plan


def test_a_model_that_misses_the_format_gets_one_more_try():
    replies = ["Click View.", GOOD, GOOD]
    assert len(planner(lambda text, cancel: replies.pop(0))("freeze", "Excel", threading.Event())) == 2 and len(replies) == 1
    assert planner(lambda text, cancel: "hm")("freeze", "Excel", threading.Event()) is None


class World:
    """Excel, a mouse and a clock. What a click opens is told by `opens`."""

    def __init__(self, plan):
        self.now, self.said, self.rings, self.front, self.at = 0.0, [], [], "excel.exe", {}
        self.names, self.moves = ["View", "Home"], []
        self.plans, self.asked = [plan], []
        self.allow, self.cards = True, []
        self.g = Guide(self, self, self, self.think, self.may_send, clock=lambda: self.now, sleep=self.sleep, mouse=lambda: self,
                       spawn=lambda fn: fn())

    def may_send(self, app, seen, cancel):
        self.cards.append((app, list(seen)))
        return self.allow

    def think(self, goal, app, cancel, seen, done):
        self.asked.append((list(seen), list(done)))
        return self.plans[min(len(self.asked), len(self.plans)) - 1]

    def sleep(self, s):
        self.now += s
        while self.moves and self.moves[0][0] <= self.now:
            self.moves.pop(0)[1]()
    click = None

    def close(self): pass

    def clicked(self):
        c, self.click = self.click, None
        return c

    def target(self): return {"hwnd": 1, "exe": self.front, "rect": (0, 0, 800, 600), "title": "Book1 - Excel"}

    def targets(self, hwnd, rect, menus=False):
        assert menus
        return [Target("button", n, self.place(n), frozenset({"select"})) for n in self.names]

    def place(self, n): return (100 * len(n), 10, 100 * len(n) + 50, 30)
    def say(self, state, text, rect=None): self.said.append((state, text))
    def point(self, rects, hwnd): self.rings.append(rects)
    def hide_labels(self): self.rings.append([])

    def hit(self, at, name, then=()):
        def go():
            x1, y1, x2, y2 = self.place(name)
            self.click = ((x1 + x2) // 2, (y1 + y2) // 2)
            self.names += list(then)
        self.moves.append((at, go))

    def run(self): self.g.start("freeze the top row", self.target(), "Excel")


PLAN = [("Click the View tab", "View"), ("Click Freeze Panes", "Freeze Panes"), ("Click Freeze Top Row", "Freeze Top Row")]


def test_it_points_at_each_step_and_moves_on_when_you_clicked_it():
    w = World(PLAN)
    w.hit(3, "Home")                                       # not the one shown: nothing moves on
    w.hit(6, "View", ["Freeze Panes"]), w.hit(10, "Freeze Panes", ["Freeze Top Row"]), w.hit(14, "Freeze Top Row")
    w.run()
    steps = [t[:6] for s, t in w.said if s == "ask"]
    assert list(dict.fromkeys(steps)) == ["1 of 3", "2 of 3", "3 of 3"] and w.said[-1] == ("done", "That was the last step.")
    assert w.rings[-2:] == [[w.place("Freeze Top Row")], []]
    assert w.now < 16


def test_a_click_made_while_the_window_was_read_counts_before_anything_is_drawn_again():
    w = World(PLAN[:2])
    w.names = ["View", "Freeze Panes"]
    reading = w.targets

    def slow(*a, **k):                                     # the click falls into a look, which already sees another window
        if w.now > 2 and w.names[0] == "View":
            x, y, *_ = w.place("View")
            w.click, w.names = (x + 5, y + 5), ["Freeze Panes"]
        return reading(*a, **k)
    w.targets = slow
    w.moves.append((8, w.g.end))
    w.run()
    assert not any(t.startswith("1 of 2") and "next step" in t for _, t in w.said) and any(t.startswith("2 of 2") for _, t in w.said)


def test_a_menu_that_closed_too_early_is_shown_again_and_opening_it_is_not_the_step_itself():
    w = World(PLAN[1:])
    w.names = ["Freeze Panes"]
    w.hit(2, "Freeze Panes", ["Freeze Top Row"])
    w.moves.append((5, lambda: w.names.remove("Freeze Top Row")))
    w.hit(9, "Freeze Panes", ["Freeze Top Row"])
    w.hit(12, "Freeze Top Row")
    w.run()
    assert any("Click Freeze Panes again" in t for _, t in w.said) and w.said[-1][0] == "done" and w.now >= 12 and len(w.asked) == 1
    assert w.rings[-2:] == [[w.place("Freeze Top Row")], []]


def test_what_is_not_on_the_screen_is_said_not_guessed_and_next_step_moves_on():
    w = World([("Type a name", ""), ("Click the View tab", "View")])
    w.moves.append((2, w.g.next))
    w.hit(5, "View")
    w.run()
    assert "next step" in next(t for s, t in w.said if s == "ask") and w.said[-1][0] == "done"


def test_a_plan_that_does_not_fit_the_window_is_made_again_from_what_is_there():
    w = World([("Open View", "View"), ("Click Sort by", "Sort by")])
    w.names = ["Sort", "View"]
    w.plans.append([("Click Sort", "Sort")])
    w.hit(3, "View", ["Icons"]), w.hit(12, "Sort")
    w.run()
    assert w.asked == [(["Sort", "View"], []), (["Sort", "View", "Icons"], ["Open View"])] and w.said[-1][0] == "done"
    assert any(s == "busy" and "different" in t for s, t in w.said)


def test_next_step_means_nothing_while_the_steps_are_worked_out():
    w = World(PLAN[:2])
    think, answers = w.g.plan, []

    def busy(*a):
        answers.append(w.g.next())
        return think(*a)
    w.g.plan = busy
    w.moves.append((3, lambda: answers.append(w.g.next())))
    w.moves.append((5, w.g.end))
    w.run()
    assert answers == [False, True] and [t[:6] for s, t in w.said if s == "ask"][0] == "1 of 2"


def test_an_app_that_hangs_ends_it_instead_of_being_read_again_and_again():
    w = World(PLAN)
    tries = []

    def hangs(*a, **k):
        tries.append(1)
        raise TimeoutError
    w.targets = hangs
    w.run()
    assert len(tries) == 1 and w.said[-1][0] == "no" and not w.g.on


def test_it_does_not_ask_for_ever():
    w = World([("Click Nothing", "Nothing")])
    w.run()
    assert len(w.asked) == REPLANS + 1 and w.said[-1][0] == "no"


def test_only_labels_that_look_like_the_apps_own_are_offered():
    def t(kind, name): return Target(kind, name, (0, 0, 9, 9), frozenset())
    found = [t("button", "Sort"), t("menu item", "Freeze Top Row"), t("tab", "View"), t("list item", "Letter to Ann"),
             t("button", "report-2026.pdf"), t("button", "ann@example.com"), t("button", "Close"), t("link", "Pay now"),
             t("button", "Sort"), t("button", "Ann wrote to you about the house")]
    assert labels(found, "excel.exe") == ["Sort", "Freeze Top Row", "View"]
    assert labels(found, "chrome.exe") == ["Sort", "Freeze Top Row"]                    # its tabs are the pages you have open
    assert '"Sort"' in request("sort", "File Explorer", ["Sort"]) and "done already" in request("sort", "X", [], ["Click Sort"])


def test_labels_leave_only_after_a_yes_and_one_no_holds_for_the_rest():
    w = World([("Open View", "View"), ("Click Sort by", "Sort by")])
    w.hit(3, "View")
    w.run()
    assert w.cards[0] == ("Excel", ["View", "Home"]) and w.asked[0][0] == ["View", "Home"] and len(w.cards) == len(w.asked) > 1
    w = World([("Click Nothing", "Nothing")])
    w.allow = False
    w.run()
    assert len(w.cards) == 1 and all(seen == [] for seen, _ in w.asked)


def test_a_provider_that_is_down_is_said_in_its_own_words():
    w = World(PLAN)
    w.g.plan = lambda *a: (_ for _ in ()).throw(LLMError("no provider answered"))
    w.run()
    assert w.said[-1] == ("no", "I couldn't work it out: no provider answered")


def test_getting_there_another_way_counts():
    w = World(PLAN[:2])
    w.names = ["Home"]                                     # View is hidden; a key shortcut opens the right place
    w.moves.append((3, lambda: w.names.append("Freeze Panes")))
    w.hit(6, "Freeze Panes")
    w.run()
    assert w.said[-1][0] == "done"


def test_it_ends_with_you_and_shows_nothing_over_another_app():
    w = World(PLAN)
    w.moves.append((2, w.g.end))
    w.run()
    n = len(w.said)
    assert w.said[-1][0] == "ask" and w.now < 3 and not w.g.on and len(w.said) == n
    w = World(PLAN)
    w.front = "chrome.exe"
    w.names = ["View"]
    w.g.start("x", {"exe": "excel.exe", "rect": (0, 0, 1, 1)}, "Excel")
    assert not any(w.rings) and w.said[-1][0] == "no" and w.now >= STEP_S and len(w.asked) == 1


@pytest.mark.parametrize("plan, words", [(None, "no usable"), ([], "sure way")])
def test_no_plan_is_said_plainly(plan, words):
    w = World(plan)
    w.run()
    assert w.said[-1][0] == "no" and words in w.said[-1][1]


@pytest.mark.parametrize("text, cmd", [
    ("Show me how to freeze the top row", Cmd("guide", "freeze the top row")),
    ("show me how to freeze the top row here", Cmd("guide", "freeze the top row", how="here")),
    ("walk me through adding a chart in this app", Cmd("guide", "adding a chart", how="here")),
    ("show me how to copy and paste here", Cmd("guide", "copy and paste", how="here")), ("next step", Cmd("guide", how="next")), ("show me the search box", Cmd("where", "search", how="box"))])
def test_ways_to_ask(text, cmd):
    assert intents.parse_all(text) == [cmd]


def test_a_how_question_without_here_stays_with_the_model():
    from test_control import Rig
    rig = Rig()
    started = []
    rig.c.guide = type("G", (), {"on": False, "end": lambda s: None, "start": lambda s, *a: started.append(a), "next": lambda s: started.append("next")})()
    assert rig.c.asked("show me how to cook pasta") is None and rig.c.asked("next step") is None and started == []
    assert "Working" in rig.c.asked("show me how to clear my history here") and started[0][0] == "clear my history" and started[0][2] == "Google Chrome"
    rig.api.wins[2] = {**rig.api.wins[2], "title": "Vault - Bitwarden - Google Chrome"}
    assert rig.say("show me how to export this")[0] == "no" and len(started) == 1
    rig.api.wins[2] = {**rig.api.wins[2], "exe": "Viewer-X.exe", "app": "", "title": "Letter to Ann | Viewer"}
    rig.say("show me how to print this")
    assert started[-1][2] == "Viewer x"                    # the program, never the title
    assert not isinstance(intents.parse("show me how to undo that"), Miss)
