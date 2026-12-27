import pytest

from jarvis.control.turns import Stopped, Turns
from jarvis.control.windows import Windows, half, match_windows, place

APPS = {"code.exe": "Visual Studio Code", "chrome.exe": "Google Chrome", "explorer.exe": "Windows Explorer"}


def win(hwnd, title, exe, minimized=False):
    return {"hwnd": hwnd, "title": title, "exe": exe, "app": APPS.get(exe.lower(), ""), "rect": (0, 0, 800, 600), "min": minimized}


WINS = [win(1, "gate.py - Jarvis - Visual Studio Code", "Code.exe"), win(2, "audio.rs - Orchard - Visual Studio Code", "code.exe"),
        win(3, "How to open Code - Google Search - Google Chrome", "chrome.exe"), win(4, "notes.txt - Notepad", "notepad.exe"),
        win(5, "Downloads", "explorer.exe", True)]


@pytest.mark.parametrize("said, want", [
    ("Code", [1, 2]), ("VS Code", [1, 2]), ("visual studio code", [1, 2]), ("code orchard", [2]), ("Orchard code", [2]),
    ("chrome", [3]), ("the browser", [3]), ("Notepad", [4]), ("notes", [4]), ("downloads", [5]), ("file explorer", [5]),
    ("jarvis", [1]), ("spotify", []), ("", []), ("code spotify", []),
])
def test_which_windows_you_mean(said, want):
    assert [w["hwnd"] for w in match_windows(said, WINS)] == want


def test_a_word_in_a_page_title_never_beats_the_app_of_that_name():
    assert 3 not in [w["hwnd"] for w in match_windows("code", WINS)]


def test_moving_between_displays_keeps_the_relative_place_and_stays_inside():
    left, right = (-1920, 0, 0, 1040), (0, 0, 2560, 1400)
    assert place((-1920, 0, -1120, 600), left, right) == (0, 0, 800, 600)                 # corner to corner
    assert place((-800, 440, 0, 1040), left, right) == (1760, 800, 2560, 1400)
    assert place((-2500, -50, -1700, 550), left, right) == (0, 0, 800, 600)               # hanging off an edge
    x0, y0, x1, y1 = place((0, 0, 2560, 1400), right, left)                               # too big: shrunk
    assert (x0, y0, x1, y1) == left


def test_halves_cover_the_work_area_on_a_negative_display():
    area = (-1921, 0, 0, 1040)
    a, b = half(area, "left"), half(area, "right")
    assert a[0] == area[0] and a[2] == b[0] and b[2] == area[2]


class Api:
    def __init__(self, obey=True, displays=((0, 0, 1000, 800),), state="normal"):
        self.obey, self._displays, self.did = obey, list(displays), []
        self.fg, self._state, self._frame, self.stuck = 1, state, (100, 100, 500, 400), False

    def windows(self): return WINS
    def foreground(self): return self.fg
    def hung(self, h): return self.stuck
    def ours(self, h): return h == 999
    def same_app(self, a, b): return (a, b) in {(1, 71), (5, 72)}
    def state(self, h): return self._state
    def frame(self, h): return self._frame
    def displays(self): return self._displays
    def display_of(self, h): return next(d for d in self._displays if d[0] <= self._frame[0] < d[2])

    def bring_forward(self, h):
        self.did.append(("front", h))
        if self.obey:
            self.fg = h

    def show(self, h, how):
        self.did.append((how, h))
        if self.obey:
            self._state = {"minimize": "min", "maximize": "max", "restore": "normal"}[how]

    def move(self, h, to):
        self.did.append(("move", to))
        if self.obey:
            self._frame = to


def make(api):
    t = [0.0]
    return Windows(Turns(), api, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])


def test_done_only_when_windows_agrees():
    ok, lies = Api(), Api(obey=False)
    assert make(ok).switch(WINS[2]).state == "done"
    assert make(lies).switch(WINS[2]).state == "unconfirmed"
    assert make(ok).size(WINS[0], "maximize").state == "done"
    assert make(lies).size(WINS[0], "maximize").state == "unconfirmed"
    assert make(Api(obey=False)).move(WINS[0], "left").state == "unconfirmed"


def test_a_stuck_app_is_left_alone():
    api = Api()
    api.stuck = True
    assert make(api).switch(WINS[2]).state == "no" and make(api).move(WINS[0], "left").state == "no" and api.did == []


def test_stop_before_the_effect_means_no_effect():
    api = Api()
    w = make(api)
    turn = w.turns.begin()
    w.turns.stop()
    with w.turns.running(turn), pytest.raises(Stopped):
        w.switch(WINS[2])
    assert api.did == []


def test_displays():
    one, two = Api(), Api(displays=((0, 0, 1000, 800), (1000, 0, 2000, 800)))
    assert make(one).move(WINS[0], "display", 0) .text == "There is only one display." and one.did == []
    assert make(two).move(WINS[0], "display", 0).state == "done" and two._frame[0] >= 1000
    three = Api(displays=((0, 0, 1000, 800), (1000, 0, 2000, 800), (2000, 0, 3000, 800)))
    assert make(three).move(WINS[0], "display", 0).state == "no" and three.did == []        # which one? you must say
    assert make(three).move(WINS[0], "display", 3).state == "done" and three._frame[0] >= 2000
    assert make(three).move(WINS[0], "display", 4).state == "no"


def test_a_maximized_window_is_maximized_again_on_the_other_display():
    api = Api(displays=((0, 0, 1000, 800), (1000, 0, 2000, 800)), state="max")
    assert make(api).move(WINS[0], "display", 2).state == "done"
    assert [d[0] for d in api.did] == ["restore", "move", "maximize"]


def test_the_window_you_work_in_and_the_one_before():
    api = Api()
    w = make(api)
    assert w.target()["hwnd"] == 1 and w.previous()["hwnd"] == 2
    api.fg = 999                                          # Jarvis's own panel (not in the list) is in front
    assert w.target()["hwnd"] == 1
    api.fg = 71                                           # an open menu, a window of its own
    assert w.target()["hwnd"] == 1
    for api.fg in (72, 80):                               # the desktop (the program of folder windows), something unknown
        assert w.target() is None
