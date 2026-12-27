"""Voice control on a real browser: every command goes through the real code and Windows, on two throwaway Chrome windows
with a profile of their own. Run it after any change in src/jarvis/control/.

    python scripts/control_check.py [--front]

Without --front the windows stay off the screen and nothing takes your keyboard focus: which window is in front is pretended.
--front also types, and switches, moves and sizes the windows, for about a minute. It starts after 60 s without input and
stops when you touch the computer. Quit Jarvis first."""
from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

from jarvis.control import keys, turns, uia, windows
from jarvis.control.commands import Control

CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PAGE = """<!doctype html><meta charset=utf-8><title>JFix {n}</title><body style='font:16px sans-serif'><h1>Notes {n}</h1>
<textarea id=t rows=6 cols=60>First sentence here. The training loss fell to 3.5 today. Then it rose.
Second line has training loss again! Last one: caf\u00e9 \U0001F600 done.</textarea><br>
<button onclick="log('refreshed')">Refresh list</button><button onclick="log('SENT')">Send</button>
<label><input type=checkbox onchange="log('checked')">Dark mode</label> <a href='#x' onclick="log('linked')">Read docs</a>
<input type=password value=s3cret aria-label=Secret><select aria-label=Pick><option>One<option>Two</select>
<p>The training loss appears here. And training loss there.</p><div style='height:4000px'></div><p>THE END</p>
<script>function log(x){{document.title='JFix {n} '+x}}
document.onkeydown=e=>{{if(e.key=='F9')document.title='JFix {n} ['+t.value.replace(/\\n/g,' ')+']'}}
document.onselectionchange=()=>log('<'+String(getSelection()).slice(0,140)+'>')</script>"""
FRONT = "--front" in sys.argv
bad = 0


def idle_s() -> float:
    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]
    i = Info(size=8)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(i))
    return ((ctypes.windll.kernel32.GetTickCount() - i.tick) & 0xFFFFFFFF) / 1000


sent = [0.0]                           # when this check last pressed a key itself


def someone() -> bool:
    """Input in the last second that is not ours."""
    idle = idle_s()
    return idle < 1 and idle < time.perf_counter() - sent[0] - 0.2


class Api(windows.Win32):
    """The real calls, but only the test windows exist, and without --front the front one is pretended."""
    front = 0
    known: set = set()

    def windows(self):
        wins = [w for w in super().windows() if w["title"].startswith("JFix") or w["hwnd"] in self.known]
        self.known |= {w["hwnd"] for w in wins}            # still ours when it shows an empty tab
        return wins if FRONT else sorted(wins, key=lambda w: w["hwnd"] != self.front)

    def foreground(self):
        return super().foreground() if FRONT else self.front

    def bring_forward(self, hwnd):
        if FRONT:
            return super().bring_forward(hwnd)
        self.front = hwnd
        ctypes.windll.user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, 0x13)      # on top, without the focus
        return True


class Screen:
    marks: list = []

    def say(self, *a): pass
    def hide_labels(self): pass
    def labels(self, marks, hwnd): self.marks = marks
    def point(self, rects, hwnd): self.rings = rects


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
    d = Path(tempfile.mkdtemp(prefix="jv-"))
    flags = [CHROME, f"--user-data-dir={d / 'prof'}", "--no-first-run", "--no-default-browser-check",
             "--force-renderer-accessibility", "--window-size=1000,800", "--disable-backgrounding-occluded-windows",
             "--disable-features=CalculateNativeWinOcclusion", "--window-position=" + ("60,60" if FRONT else "-2400,-2400")]
    urls = []
    for n in "AB":
        (d / f"{n}.html").write_text(PAGE.format(n=n), encoding="utf-8")
        urls.append((d / f"{n}.html").as_uri())
    g, api = turns.Turns(), Api()
    p = subprocess.Popen([*flags, urls[0], "about:blank"])
    try:
        wait(lambda: api.windows() or has_blank(api), "Chrome did not open")
        time.sleep(1.2)
        subprocess.Popen([*flags, "--new-window", urls[1]])
        wait(lambda: any("JFix B" in w["title"] for w in api.windows()), "the second window did not open")
        time.sleep(1.0)
        run(g, api)
    finally:
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        time.sleep(.8)
        shutil.rmtree(d, ignore_errors=True)
    print(f"\n{bad} wrong")
    return bool(bad)


def has_blank(api) -> bool:
    return any("about:blank" in w["title"] for w in windows.Win32.windows(api))


def wait(test, why: str, secs: float = 15) -> None:
    end = time.time() + secs
    while not test():
        if time.time() > end:
            sys.exit(why)
        time.sleep(.1)


def run(g, api) -> None:
    wins = windows.Windows(g, api)
    screen = Screen()
    voice = type("V", (), {"phase": "ready"})()
    c = Control(g, wins, uia.Uia(g, api.foreground), None, screen, voice)

    def say(text: str, state: str, has: str = "", tap: bool = False):
        global bad
        if FRONT and someone():
            sys.exit("someone is using the laptop: stopped")
        t = time.perf_counter()
        with g.running(g.begin()):
            if tap:
                r = c.question[0]()
            else:
                r = c.do(text)
        ms = (time.perf_counter() - t) * 1000
        ok = r.state == state and has.lower() in r.text.lower()
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {ms:5.0f} ms  {'(tap) ' if tap else ''}{text:42} {r.state}: {r.text[:90]!r}",
              flush=True)
        return r

    def number(name: str) -> int:
        say("show numbers", "done")
        n = next((t.n for t in c.choice.items if t.name.startswith(name)), None)
        return n or sys.exit(f"no {name!r} among {[t.name for t in c.choice.items]}")

    def title(has: str, want: bool = True):
        global bad
        time.sleep(.25)
        ok = any(has in w["title"] for w in api.windows()) == want
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'}          the page {'saw' if want else 'did not see'} {has!r}")

    # tabs: window A opened with a second, empty one, which may be the one showing
    everything = lambda self: [w for w in windows.Win32.windows(self) if w["hwnd"] in (a, b)]       # noqa: E731
    blank = [w for w in windows.Win32.windows(api) if "about:blank" in w["title"] and w["exe"].lower() == "chrome.exe"]
    a = next((w["hwnd"] for w in api.windows() if "JFix A" in w["title"]), None) or blank[0]["hwnd"]
    b = next(w["hwnd"] for w in api.windows() if "JFix B" in w["title"])
    api.bring_forward(b)
    api.bring_forward(a)
    ours, Api.windows = Api.windows, lambda self: sorted(everything(self), key=lambda w: w["hwnd"] != self.foreground())
    on_blank = not any("JFix A" in w["title"] for w in api.windows())
    say("next tab", "done", "JFix A" if on_blank else "about:blank")
    time.sleep(.5)
    if not on_blank:
        say("previous tab", "done", "JFix A")
        time.sleep(.5)
    Api.windows = ours
    # two windows of one app: ask, then the number
    say("switch to Chrome", "ask", "Which one")
    n = next(i for i, w in enumerate(c.choice.items, 1) if w["hwnd"] == b)
    say(f"choose {n}", "done", "JFix B")
    say("switch to JFix A", "done", "JFix A")
    say("go back", "done", "JFix B")
    say("switch to JFix A", "done", "JFix A")
    say("switch to zebra", "no", "zebra")
    # text: what is selected is asked from the page itself, not from UI Automation
    def selected(want: str):
        global bad
        time.sleep(.3)
        got = next((w["title"] for w in api.windows() if w["hwnd"] == a), "").partition("<")[2].partition(">")[0]
        ok = " ".join(got.split()) == want
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'}          the page has selected {got[:90]!r}")

    say("find training loss", "done", "Found"), selected("training loss")
    say("find the second training loss", "done", "number 2"), selected("training loss")
    say("find the third training loss", "done", "number 3"), selected("training loss")
    say("find the end", "done"), selected("THE END")       # far below: it scrolls there
    say("find done", "done"), selected("done")
    say("find loss appears here", "done"), selected("loss appears here")
    say("find the ninth training loss", "no", "only")
    say("select everything after the second training loss", "done", "after")
    selected("again! Last one: caf\u00e9 \U0001F600 done.")
    say("find zebra", "no", "can't find")
    say("find fell", "done"), selected("fell")
    for what, want in (("this sentence", "The training loss fell to 3.5 today."),
                       ("previous sentence", "First sentence here."),
                       ("next sentence", "The training loss fell to 3.5 today."), ("next sentence", "Then it rose."),
                       ("this word", "Then")):
        say(f"select {what}", "done", what.split()[-1]), selected(want)
    for what in ("this line", "this paragraph", "all"):
        say(f"select {what}", "done", what.split()[-1])
    say("scroll to the top", "done")                       # Chrome shows the end of what was selected
    # controls
    say("where is the send button", "done", "Send")
    say("click read docs", "unconfirmed", "Pressed")
    title("linked")
    say("click send", "no", "yourself")
    title("SENT", False)
    say(f"choose {number('Refresh')}", "ask", "Tap")
    title("refreshed", False)
    say("", "unconfirmed", "Pressed", tap=True)
    title("refreshed")
    say(f"choose {number('Send')}", "no", "yourself")
    title("SENT", False)
    say(f"choose {number('Dark')}", "ask")
    say("", "done", "Switched", tap=True)
    say(f"choose {number('Read docs')}", "unconfirmed", "Pressed")
    title("linked")
    say(f"choose {number('Secret')}", "no", "yourself")
    say(f"choose {number('Pick')}", "done", "Opened")
    say(f"choose {number('Pick')}", "done", "Closed")
    say("choose 3", "no", "show numbers")
    # what you saw is not what is there any more
    n = number("Read docs")
    f = api.frame(a)
    api.move(a, (f[0] + 90, f[1] + 40, f[2] + 90, f[3] + 40))
    time.sleep(.4)
    say(f"choose {n}", "no", "moved")
    n = number("Read docs")
    fb = api.frame(a)
    api.move(b, fb)
    ctypes.windll.user32.SetWindowPos(wintypes.HWND(b), None, 0, 0, 0, 0, 0x13)
    time.sleep(.5)
    if not FRONT:
        say(f"choose {n}", "no", "covers")
        api.bring_forward(b)
        api.bring_forward(a)
    n = number("Read docs")
    api.bring_forward(b)
    time.sleep(.3)
    say(f"choose {n}", "no", "front")
    say("switch to JFix A", "done")
    # scrolling
    for text in ("scroll down", "scroll down a little", "scroll up", "scroll to the bottom", "scroll down",
                 "scroll to the top"):
        say(text, "done")
    # a stop in the middle: the turn is dead before the effect
    n = number("Read docs")
    with g.running(g.begin()):
        g.stop()
        try:
            c.do(f"choose {n}")
            print("BAD acted after stop")
            globals().__setitem__("bad", bad + 1)
        except turns.Stopped:
            print("ok            stopped: nothing was done")
    if FRONT:
        typing(say, api, a)
        for text in ("move this window left", "move this window right", "maximize this window", "restore this window",
                     "minimize this window"):
            say(text, "done")


def typing(say, api, a) -> None:
    """Real keys into the page's text box. What it holds is asked from the page: F9 is a shortcut of its own."""
    real, same, looks = keys._send, uia._same, []

    def noted(a, b):
        looks.append(a) if a not in looks[-1:] else None
        return same(a, b)
    uia._same = noted                                      # the test page's text, to see what an undo went through

    def ours(events):
        sent[0] = time.perf_counter()
        out = real(events)
        sent[0] = time.perf_counter()
        return out
    keys._send = ours

    def holds(want: str, there: bool = True):
        global bad
        time.sleep(.2)
        keys.chord(0x78)
        time.sleep(.3)
        got = next((w["title"] for w in api.windows() if w["hwnd"] == a), "")
        ok = "[" in got and (want in got) == there
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'}          the box {'holds' if there else 'does not hold'} {want!r}"
              + ("" if ok else f": {got!r}"))
    say("switch to JFix A", "done")
    say("scroll to the top", "done")
    say("find fell", "done")                               # puts the cursor in the box
    for text, state, has, want, there in (
            ("replace fell with dropped", "done", "dropped", "loss dropped to 3.5", True),
            ("undo that", "done", "Undone", "loss fell to 3.5", True),
            ("undo that", "no", "haven't", "loss fell to 3.5", True),
            ("replace training loss with accuracy", "no", "2 times", "accuracy", False),
            ("replace every training loss with accuracy", "done", "2 places", "Second line has accuracy again!", True),
            ("undo that", "done", "Undone", "Second line has training loss again!", True),
            ("find fell and delete this sentence", "done", "Deleted", "3.5 today", False),
            ("undo that", "done", "Undone", "loss fell to 3.5 today.", True),
            ("find fell and make that uppercase", "done", "FELL", "loss FELL to", True),
            ("undo that", "done", "Undone", "loss fell to", True)):
        looks.clear()
        was = bad
        say(text, state, has)
        if bad > was:
            print("     went through:", *(repr(x) for x in looks[-8:]), sep="\n       ")
        holds(want, there)
    say("press control a", "done")
    say("press enter", "no", "yourself")
    holds("First sentence here")
    say("new tab", "done"), time.sleep(.6)
    say("close tab", "done", "JFix A"), time.sleep(.6)


if __name__ == "__main__":
    if FRONT:
        wait(lambda: idle_s() > 60, "the laptop is in use: try again later", 5)
    sys.exit(main())
