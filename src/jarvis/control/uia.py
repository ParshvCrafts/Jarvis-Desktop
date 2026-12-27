"""Controls and text in the window you are using, through Windows UI Automation (what screen readers use):
number the controls, act on one, scroll, change tab, find and select text.

All of it runs on one worker thread, so a stuck app blocks that thread and not the app: the call gives up after its
time limit and the next one gets a fresh worker. Keys are sent only to change text you named, after it was selected and
checked (edit, undo). What a control's name says comes from the app or the page, so it decides nothing except that
something is refused."""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass, field, replace

import comtypes.client  # here, so COM starts on the importing (main) thread first

from ..skills.screen import NEVER
from . import keys
from .turns import Stopped, Turns
from .windows import Receipt

log = logging.getLogger("desk.uia")
CALL_S = 4.0
MAX_TARGETS = 200
MAX_STUCK = 3                                              # workers left behind in hung apps before giving up

# control types: the ones worth a number
KINDS = {50000: "button", 50002: "check box", 50003: "drop-down", 50004: "text box", 50005: "link", 50007: "list item",
         50011: "menu item", 50013: "radio button", 50019: "tab", 50024: "tree item", 50031: "split button",
         50030: "document"}
SELECTS = {"tab", "list item", "tree item"}
FOCUSES = {"text box", "document"}
# property and pattern ids (UIAutomationClient.h)
P_RUNTIME, P_RECT, P_TYPE, P_NAME, P_ENABLED, P_PASSWORD, P_OFFSCREEN = 30000, 30001, 30003, 30005, 30010, 30019, 30022
HAS_EXPAND, HAS_INVOKE, HAS_SCROLL, HAS_SELECT, HAS_TOGGLE = 30028, 30031, 30034, 30036, 30041
CAN_SCROLL_V = 30058
P_READONLY, A_READONLY = 30046, 40015
INVOKE, SCROLL, EXPAND, SELECT, TEXT, TOGGLE, SCROLL_ITEM = 10000, 10004, 10005, 10010, 10014, 10015, 10017
SUBTREE, DESCENDANTS = 7, 4
CHAR, WORD, LINE, PARAGRAPH = 0, 2, 3, 4                    # TextUnit
START, END = 0, 1                                          # TextPatternRangeEndpoint
BIG, SMALL, STAY = 3, 4, 2                                 # ScrollAmount: LargeIncrement, SmallIncrement, NoAmount
BIG_BACK, SMALL_BACK = 0, 1

# You do these yourself: they reach other people, spend money, destroy something or change access.
NEVER_PRESS = re.compile(
    r"\b(sends?|submits?|post|publish|tweet|reply|share|invite|pays?|payments?|buys?|purchase|order|checkout|check out|"
    r"subscribe|donate|transfer|withdraw|deletes?|removes?|erase|discard|trash|bin|recycle|format|uninstall|reset|empty|"
    r"sign[ -]?out|log[ -]?out|sign[ -]?in|log[ -]?in|"
    r"approve|authorize|authorise|grant|allow|accept|agree|confirm|merge|deploy|push|commit|run|execute|install|"
    r"shut ?down|restart|block|report|unsubscribe|unfollow|leave|end call|join|call)\b", re.I)
# nor in these: password managers, and windows that hold another computer or its deepest settings
NEVER_IN = re.compile(NEVER.pattern + r"|credential|consent\.exe|regedit|mstsc|vmconnect", re.I)


TERMINALS = re.compile(r"windowsterminal|cmd\.exe|powershell|pwsh|conhost|mintty|putty|wezterm|alacritty|conemu|tabby|"
                       r"\b(?:wsl|ssh|bash|hyper|warp|kitty|ghostty|nu|python[\d.]*|node)\.exe|\[console\]", re.I)


@dataclass
class Edit:
    """The last text you changed by voice, so it can be taken back while nothing else has changed."""
    hwnd: int
    el: object
    before: str
    after: str
    places: list = field(default_factory=list)             # (text before it, what was typed, text after it), one per place
    texts: list = field(default_factory=list)              # the whole text after each place

    @property
    def most(self) -> int:
        """How often undo may be needed: an app takes a typed word back in one piece or in several."""
        return sum(len(new) + 1 for _, new, _ in self.places)

    def on_the_way(self, text: str) -> bool:
        """Undo may stop here: some places are back, one may be half gone ("ac" of "accuracy" in Chrome)."""
        text = _ends(text)
        for head, new, tail in self.places:
            head, tail = _ends(head, False), _ends(tail)
            if text.startswith(head) and text.endswith(tail) and len(text) >= len(head) + len(tail):
                middle = text[len(head):len(text) - len(tail)]
                if new.startswith(middle):
                    return True
        return any(text == _ends(t) for t in self.texts)


@dataclass
class Target:
    kind: str
    name: str
    rect: tuple
    can: frozenset                                         # select, expand, toggle, invoke
    password: bool = False
    key: tuple = ()                                        # runtime id: this very control
    el: object = field(default=None, repr=False, compare=False)
    n: int = 0

    @property
    def spoken(self) -> str:
        return f"the {self.kind} \u201c{self.name[:50]}\u201d" if self.name else f"the {self.kind}"


def ident(w: dict) -> str:
    """What the rules about apps look at: the program, the title, and whether it is a plain console window."""
    return f"{w['exe']} {w['title']}" + (" [console]" if w.get("console") else "")


def verdict(t: Target, app: str) -> str:
    """go: harmless and easy to undo. tap: you confirm with the key first. no: your own hands only."""
    if t.password or NEVER_IN.search(app):
        return "no"
    if t.kind in FOCUSES:
        return "go"
    if NEVER_PRESS.search(t.name):                         # selecting is a click to many pages. A long name is a title
        return "tap" if t.kind in SELECTS and "select" in t.can and len(t.name.split()) > 3 else "no"
    if t.kind in SELECTS and "select" in t.can:
        return "go"
    if t.kind == "drop-down" and "expand" in t.can:        # opening the list picks nothing
        return "go"
    if not t.name:                                         # you could not be told what it is
        return "no"
    if t.kind == "link" and "invoke" in t.can:
        return "go"                                        # Back undoes a wrong page
    if "expand" in t.can:
        return "go"
    return "tap" if t.can & {"invoke", "toggle"} or (t.kind == "radio button" and "select" in t.can) else "no"


def number_targets(found: list[Target], window: tuple, most: int = MAX_TARGETS) -> list[Target]:
    """Reading order, one number per place. A control inside another at the same spot (a link's text, a row's only
    button) would give two numbers on top of each other: the inner one, found later, is kept."""
    out: list[Target] = []
    for t in found:
        x1, y1, x2, y2 = t.rect
        inside = window[0] <= (x1 + x2) / 2 <= window[2] and window[1] <= (y1 + y2) / 2 <= window[3]
        if x2 - x1 < 4 or y2 - y1 < 4 or not inside:
            continue
        out = [o for o in out if max(abs(a - c) for a, c in zip(o.rect, t.rect, strict=True)) > 3]
        out.append(t)
    out.sort(key=lambda t: (round(t.rect[1] / 12), t.rect[0]))
    for i, t in enumerate(out[:most], 1):
        t.n = i
    return out[:most]


KIND_WORDS = {"button": {"button", "split button"}, "link": {"link"}, "tab": {"tab"},
              "menu": {"menu item", "button", "drop-down"},
              "menu item": {"menu item"}, "box": {"text box", "check box", "drop-down"}, "text box": {"text box"},
              "field": {"text box"},
              "checkbox": {"check box"}, "check box": {"check box"}, "option": {"radio button", "list item", "check box"},
              "list": {"drop-down"}, "icon": {"button", "link"}}


def by_name(found: list[Target], said: str, kind: str = "", loose: bool = True) -> list[Target]:
    """The controls you may mean by name: the whole name, else the start of it, else (loose) all your words in it. Numbered
    anew."""
    def norm(s):
        return " ".join(re.sub(r"[^\w+ ]", " ", s.lower()).split())
    want = norm(said)
    pool = [t for t in found if t.name and (not kind or t.kind in KIND_WORDS.get(kind, {t.kind}))]
    tests = (lambda n: n == want, lambda n: n.startswith(want + " "), lambda n: set(want.split()) <= set(n.split()))
    for test in tests if loose else tests[:2]:
        if want and (hits := [t for t in pool if test(norm(t.name))]):
            return [replace(t, n=i) for i, t in enumerate(hits, 1)]
    return by_name(found, said, loose=loose) if kind and want else []


class Worker:
    """Runs functions one at a time on its own COM thread."""

    def __init__(self):
        self.jobs: queue.Queue = queue.Queue()
        self.stuck = False
        self.thread = threading.Thread(target=self._run, daemon=True, name="uia")
        self.thread.start()

    def _run(self) -> None:
        import comtypes
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        while not self.stuck:
            fn, box, done = self.jobs.get()
            try:
                box["out"] = fn()
            except BaseException as e:  # noqa: BLE001  handed back to the caller
                box["error"] = e
            done.set()

    def call(self, fn: Callable, secs: float):
        box, done = {}, threading.Event()
        self.jobs.put((fn, box, done))
        if not done.wait(secs):
            self.stuck = True                              # when the app lets go, this thread ends
            raise TimeoutError
        if "error" in box:
            raise box["error"]
        return box["out"]


def sentence_at(before: str, after: str, how: str) -> tuple[int, int] | None:
    """Where a sentence lies around the caret, as (characters back from it, characters on from it) of its start and
    end: negative is back. how: this, previous, next."""
    text, caret = before + after, len(before)
    spans = [(m.start(), m.end()) for m in
             re.finditer(r"[^\s.!?][^.!?\n]*(?:[.!?]+(?=[\w%])[^.!?\n]*)*[.!?]*[\"')\u201d]*", text)]
    if how == "previous":
        hits = [s for s in spans if s[1] <= caret]
        hit = hits[-1] if hits else None
    elif how == "next":
        hit = next((s for s in spans if s[0] > caret), None)
    else:
        hit = next((s for s in spans if s[0] <= caret <= s[1]), None)
    return (hit[0] - caret, hit[1] - caret) if hit else None


class Uia:
    def __init__(self, turns: Turns, foreground: Callable[[], int]):
        self.turns, self.foreground = turns, foreground
        self.worker: Worker | None = None
        self.left_behind: list[Worker] = []
        self.ia = self.mod = None
        self.last: Edit | None = None
        self.popups: Callable[[int], list[int]] = popups
        self.lock = threading.Lock()

    # --- the worker ------------------------------------------------------------------------------
    def _call(self, fn: Callable, secs: float = CALL_S):
        """fn on the worker, still inside this thread's turn (so its effects can be stopped)."""
        turn = getattr(self.turns._here, "turn", None)

        def job():
            if self.ia is None:
                self._connect()
            if turn is None:
                return fn()
            with self.turns.running(turn):
                return fn()
        with self.lock:
            if self.worker is None or self.worker.stuck:
                self.left_behind = [w for w in self.left_behind if w.thread.is_alive()]
                if len(self.left_behind) >= MAX_STUCK:
                    raise TimeoutError
                self.worker, self.ia = Worker(), None
            worker = self.worker
            try:
                return worker.call(job, secs)
            except TimeoutError:
                if turn is not None:                       # when the app wakes up, that job must not act any more
                    turn.why = "the app did not answer"
                log.warning("an app did not answer in %.0fs", secs)
                self.left_behind.append(worker)
                raise

    def _connect(self) -> None:
        mod = self.mod = comtypes.client.GetModule("UIAutomationCore.dll")
        ia = comtypes.client.CreateObject("{e22ad333-b25f-460c-83d0-0581107395c9}", interface=mod.IUIAutomation2)
        ia.ConnectionTimeout, ia.TransactionTimeout = 1000, 2000      # one silent control must not cost the lot
        types = None
        for t in KINDS:
            c = ia.CreatePropertyCondition(P_TYPE, t)
            types = c if types is None else ia.CreateOrCondition(types, c)
        usable = ia.CreateAndCondition(ia.CreatePropertyCondition(P_OFFSCREEN, False),
                                       ia.CreatePropertyCondition(P_ENABLED, True))
        self.wanted = ia.CreateAndCondition(types, usable)
        self.details = ia.CreateCacheRequest()
        for p in (P_RUNTIME, P_RECT, P_TYPE, P_NAME, P_ENABLED, P_PASSWORD, P_OFFSCREEN,
                  HAS_EXPAND, HAS_INVOKE, HAS_SELECT, HAS_TOGGLE):
            self.details.AddProperty(p)
        self.ia = ia

    def _pattern(self, el, pid: int, name: str):
        p = el.GetCurrentPattern(pid)
        return p.QueryInterface(getattr(self.mod, f"IUIAutomation{name}Pattern")) if p else None

    # --- numbers ---------------------------------------------------------------------------------
    def _target(self, el) -> Target:
        r = el.CachedBoundingRectangle
        can = {word for word, pid in (("select", HAS_SELECT), ("expand", HAS_EXPAND), ("toggle", HAS_TOGGLE),
                                      ("invoke", HAS_INVOKE)) if el.GetCachedPropertyValue(pid)}
        kind, name = KINDS.get(el.CachedControlType, "control"), " ".join((el.CachedName or "").split())
        if kind == "tab":                                  # Chrome adds the tab's memory use, which changes by itself
            name = re.sub(r" - Memory usage - [\d.,]+ \w+$", "", name)
        return Target(kind, name[:120],
                      (r.left, r.top, r.right, r.bottom), frozenset(can), bool(el.CachedIsPassword),
                      tuple(el.GetCachedPropertyValue(P_RUNTIME) or ()), el)

    def _found(self, hwnd: int) -> list[Target]:
        got = self.ia.ElementFromHandle(wintypes.HWND(hwnd)).FindAllBuildCache(DESCENDANTS, self.wanted, self.details)
        return [self._target(got.GetElement(i)) for i in range(min(got.Length, 2000))]

    def targets(self, hwnd: int, window: tuple, menus: bool = False) -> list[Target]:
        """menus: also what the app opened as a window of its own next to this one, and all of it: nobody reads numbers."""
        def run():
            found = self._found(hwnd)
            for h in self.popups(hwnd) if menus else ():
                try:
                    found += self._found(h)
                except Exception:  # noqa: BLE001  a menu can close while it is being read
                    continue
            return [t for t in found if t.kind != "document" and not (t.kind == "button" and not t.name)]
        everywhere = (-1e9, -1e9, 1e9, 1e9)
        return self._call(lambda: number_targets(run(), everywhere, 2000) if menus else number_targets(run(), window))

    def in_terminal(self) -> bool:
        """The keyboard is in a terminal (also the one inside VS Code), where Ctrl+C ends the program that runs."""
        def run():
            el = self.ia.GetFocusedElement()
            return bool(el) and bool(re.search(r"terminal|xterm", f"{el.CurrentName} {el.CurrentClassName}", re.I))
        return self._call(run)

    def _changed(self, t: Target, hwnd: int) -> str:
        """Why this is no longer the control you saw, or "". Asked again right before acting."""
        if self.foreground() != hwnd:
            return "another window came to the front"
        try:
            now = self._target(t.el.BuildUpdatedCache(self.details))
            gone = not t.el.CurrentIsEnabled or t.el.CurrentIsOffscreen
        except Exception:  # noqa: BLE001  the app removed it
            return "it is gone"
        if gone:
            return "it is hidden or switched off now"
        if (now.key, now.kind, now.name) != (t.key, t.kind, t.name) or \
                max(abs(a - b) for a, b in zip(now.rect, t.rect, strict=True)) > 3:
            return "it moved or changed"
        x, y = (t.rect[0] + t.rect[2]) // 2, (t.rect[1] + t.rect[3]) // 2
        top = self.ia.ElementFromPoint(wintypes.POINT(x, y))
        walker = self.ia.RawViewWalker
        for start, goal in ((top, t.el), (t.el, top)):     # what is on top there: it, its content, or its frame
            node = start
            for _ in range(8):
                if node is None or not node:
                    break
                if self.ia.CompareElements(node, goal):
                    return ""
                node = walker.GetParentElement(node)
        return "something covers it"

    def act(self, t: Target, hwnd: int, app: str, confirmed: bool = False) -> Receipt:
        """Use one numbered control, if it is still the one you saw."""
        v = verdict(t, app)
        if v == "no":
            return Receipt("no", f"{t.spoken[0].upper()}{t.spoken[1:]} is one to press yourself.")
        if v == "tap" and not confirmed:
            return Receipt("ask", f"Press {t.spoken}? Tap {{key}}.")
        sent = threading.Event()

        def issue(fn, *a):
            sent.set()                                     # before it is issued: "did nothing" must never be wrong
            return self.turns.issue(fn, *a)

        def run() -> Receipt:
            if why := self._changed(t, hwnd):
                return Receipt("no", f"I didn't use {t.spoken}: {why}. Say \u201cshow numbers\u201d again.")
            if t.kind in FOCUSES:
                issue(t.el.SetFocus)
                return self._seen(lambda: t.el.CurrentHasKeyboardFocus, f"In {t.spoken}")
            if (t.kind in SELECTS or t.kind == "radio button") and "select" in t.can:
                p = self._pattern(t.el, SELECT, "SelectionItem")
                issue(p.Select)
                return self._seen(lambda: p.CurrentIsSelected, f"Selected {t.spoken}")
            if "expand" in t.can and t.kind != "link":
                p = self._pattern(t.el, EXPAND, "ExpandCollapse")
                was = p.CurrentExpandCollapseState
                issue(p.Collapse if was == 1 else p.Expand)
                return self._seen(lambda: p.CurrentExpandCollapseState != was,
                                  f"{'Closed' if was == 1 else 'Opened'} {t.spoken}")
            if "toggle" in t.can:
                p = self._pattern(t.el, TOGGLE, "Toggle")
                was = p.CurrentToggleState
                issue(p.Toggle)
                return self._seen(lambda: p.CurrentToggleState != was, f"Switched {t.spoken}")
            issue(self._pattern(t.el, INVOKE, "Invoke").Invoke)
            return Receipt("unconfirmed", f"Pressed {t.spoken}. Check the window for the result.")
        try:
            return self._call(run)
        except TimeoutError:
            if not sent.is_set():
                return Receipt("no", "That app is not answering, so I did nothing.")
            return Receipt("unconfirmed", f"I tried {t.spoken}, but the app has not answered. Check the window.")

    def _seen(self, test: Callable[[], bool], text: str, secs: float = 0.6) -> Receipt:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            try:
                if test():
                    return Receipt("done", text)
            except Exception:  # noqa: BLE001  the control went away: nothing to confirm with
                break
            time.sleep(0.03)
        return Receipt("unconfirmed", f"{text}? I asked the app, but could not see it happen.")

    # --- tabs and scrolling ------------------------------------------------------------------------
    def tab(self, hwnd: int, step: int) -> Receipt:
        def run() -> Receipt:
            rows: dict = {}
            for t in self._found(hwnd):
                if t.kind == "tab" and "select" in t.can:
                    rows.setdefault(round(t.rect[1] / 12), []).append(t)
            for y in sorted(rows):                         # the topmost row of tabs with one selected
                row = sorted(rows[y], key=lambda t: t.rect[0])
                on = next((i for i, t in enumerate(row)
                           if self._pattern(t.el, SELECT, "SelectionItem").CurrentIsSelected), None)
                if on is None or len(row) < 2:
                    continue
                if self.foreground() != hwnd:
                    return Receipt("no", "Another window came to the front, so I did nothing.")
                t = row[(on + step) % len(row)]
                p = self._pattern(t.el, SELECT, "SelectionItem")
                self.turns.issue(p.Select)
                return self._seen(lambda p=p: p.CurrentIsSelected, t.name[:60] or "Changed tab")
            return Receipt("no", "I can't see other tabs in this window.")
        return self._answered(run)

    def _answered(self, run: Callable[[], Receipt]) -> Receipt:
        try:
            return self._call(run)
        except TimeoutError:
            return Receipt("unconfirmed", "That app is not answering.")

    def scroll(self, hwnd: int, window: tuple, how: str, n: int) -> Receipt:
        def run() -> Receipt:
            p = self._scroller(hwnd, window)
            if p is None:
                return Receipt("no", "This window doesn't let me scroll it.")
            was = p.CurrentVerticalScrollPercent
            if how in ("top", "bottom"):
                goal = 0.0 if how == "top" else 100.0
                if abs(was - goal) < 0.5:
                    return Receipt("done", f"Already at the {how}")
                self.turns.issue(p.SetScrollPercent, -1.0, goal)
            else:
                down, little = how.startswith("down"), how.endswith("little")
                if was >= 99.9 if down else was <= 0.1:
                    return Receipt("done", f"Already at the {'bottom' if down else 'top'}")
                amount = (SMALL if little else BIG) if down else (SMALL_BACK if little else BIG_BACK)
                for _ in range(min(n, 10)):
                    self.turns.issue(p.Scroll, STAY, amount)
            return self._seen(lambda: abs(p.CurrentVerticalScrollPercent - was) > 0.001, "Scrolled")
        return self._answered(run)

    def _scroller(self, hwnd: int, window: tuple):
        """The scrolling area in the middle of the window, else the biggest one."""
        def usable(el):
            p = self._pattern(el, SCROLL, "Scroll")
            return p if p and p.CurrentVerticallyScrollable else None
        root, walker = self.ia.ElementFromHandle(wintypes.HWND(hwnd)), self.ia.RawViewWalker
        if self.foreground() == hwnd:                      # otherwise another window may be on top there
            node = self.ia.ElementFromPoint(wintypes.POINT((window[0] + window[2]) // 2, (window[1] + window[3]) // 2))
            for _ in range(25):
                if not node or self.ia.CompareElements(node, root):
                    break
                if (p := usable(node)) is not None:
                    return p
                node = walker.GetParentElement(node)
        cond = self.ia.CreateAndCondition(self.ia.CreatePropertyCondition(CAN_SCROLL_V, True),
                                          self.ia.CreatePropertyCondition(P_OFFSCREEN, False))
        got = root.FindAll(SUBTREE, cond)
        areas = [got.GetElement(i) for i in range(min(got.Length, 50))]

        def area(el):
            r = el.CurrentBoundingRectangle
            return (r.right - r.left) * (r.bottom - r.top)
        return next((p for el in sorted(areas, key=area, reverse=True) if (p := usable(el))), None)

    # --- text ------------------------------------------------------------------------------------
    def _texts(self, hwnd: int, caret: bool = False) -> list:
        """The text you may mean: where the caret is, then the documents and text boxes of the window. caret: only
        where a caret can be, so not a text box you are not in (the address bar)."""
        root = self.ia.ElementFromHandle(wintypes.HWND(hwnd))
        els = []
        focus = self.ia.GetFocusedElement()
        node, inside = focus, False
        for _ in range(60):
            if not node:
                break
            if self.ia.CompareElements(node, root):
                inside = True
                break
            node = self.ia.RawViewWalker.GetParentElement(node)
        if inside and focus.CurrentControlType in (50004, 50030):
            els.append(focus)
        cond = self.ia.CreatePropertyCondition(P_TYPE, 50030)
        if not caret:
            cond = self.ia.CreateOrCondition(cond, self.ia.CreatePropertyCondition(P_TYPE, 50004))
        got = root.FindAll(SUBTREE, self.ia.CreateAndCondition(cond, self.ia.CreatePropertyCondition(P_OFFSCREEN, False)))
        els += [got.GetElement(i) for i in range(min(got.Length, 12))]
        out = []
        for el in els:
            if not el.CurrentIsPassword and (p := self._pattern(el, TEXT, "Text")) is not None:
                out.append(p)
        return out

    def _select(self, p, r, text: str, said: str) -> Receipt:
        """Select range r and check that the app now reports exactly that text as selected."""
        self.turns.issue(r.Select)
        try:
            if not r.GetBoundingRectangles():              # none of it is on the screen
                r.ScrollIntoView(True)
        except Exception:  # noqa: BLE001  a view change only; some apps do not offer it
            pass

        def same():
            sel = p.GetSelection()
            if not sel.Length:
                return False
            got = sel.GetElement(0).GetText(len(text) + 50)
            # one line end too many at the start means it reaches into the text before: Chrome then selects nothing
            return _plain(got) == _plain(text) and got[:1].isspace() == text[:1].isspace()
        out = self._seen(same, said)
        return out if out.state == "done" else Receipt("no", "This app doesn't let me select text in it.")

    def find(self, hwnd: int, words: str, n: int = 1, side: str = "") -> Receipt:
        """Select the nth place these words appear, or everything after/before it."""
        def run() -> Receipt:
            seen = 0
            for p in self._texts(hwnd):
                places = [m.span() for m in _words(words).finditer(p.DocumentRange.GetText(-1))]
                seen = max(seen, len(places))
                if len(places) < n:
                    continue
                if (hit := self._range(p, words, n, *places[n - 1])) is None:
                    return Receipt("no", "I see those words, but this app won't tell me exactly where they are.")
                text = hit.GetText(-1)
                if side:
                    r = p.DocumentRange.Clone()
                    r.MoveEndpointByRange(*((START, hit, END) if side == "after" else (END, hit, START)))
                    hit, text = r, r.GetText(-1)
                    if not text.strip():
                        return Receipt("no", f"There is nothing {side} it.")
                which = f"\u201c{words[:40]}\u201d" + (f" (number {n})" if n > 1 else "")
                return self._select(p, hit, text, f"Selected everything {side} {which}" if side else f"Found {which}")
            return Receipt("no", f"I found \u201c{words[:40]}\u201d only {seen} time{'s' * (seen != 1)} here." if seen
                           else f"I can't find \u201c{words[:40]}\u201d in this window.")
        return self._answered(run)

    def _range(self, p, words: str, n: int, start: int, end: int):
        """The range of characters start..end of the text. Chrome's own FindText is off by the lines and controls
        before the match ("training loss" gave "oss appears h"), so it only brings us near; then the start is
        moved until the text before it is as long as it should be, and the range must read as the words asked for."""
        r = p.DocumentRange.Clone()
        for _ in range(n):
            if not (got := r.FindText(words, False, True)):
                break
            r.MoveEndpointByRange(START, got, END)
            near = got
        else:
            r = near
        r = self._at(p, r, start, end)
        return r if _words(words).fullmatch(r.GetText(-1)) else None

    def _at(self, p, r, start: int, end: int):
        """r, moved to the characters start..end of p's text. Counted from the text itself, because an app may count
        line ends and pictures differently when it moves. The caller checks what the range then reads."""
        r = r.Clone()
        r.MoveEndpointByRange(END, r, START)
        for _ in range(6):
            before = p.DocumentRange.Clone()
            before.MoveEndpointByRange(END, r, START)
            if not (off := start - len(before.GetText(-1))):
                break
            r.MoveEndpointByUnit(START, CHAR, off)
            r.MoveEndpointByRange(END, r, START)
        for _ in range(4):
            if not (off := end - start - len(r.GetText(-1))):
                break
            r.MoveEndpointByUnit(END, CHAR, off)
        return r

    def unit(self, hwnd: int, how: str, what: str) -> Receipt:
        """Select this/previous/next word, sentence, line or paragraph around the caret, or all."""
        def run() -> Receipt:
            for p in self._texts(hwnd, caret=True):
                sel = p.GetSelection()
                if what == "all":
                    r = p.DocumentRange
                elif not sel or not sel.Length:
                    continue
                else:
                    r = sel.GetElement(0).Clone()
                    if what == "sentence":
                        if (r := self._sentence(p, r, how)) is None:
                            return Receipt("no", f"I can't see a {how} sentence here.")
                    else:
                        u = {"word": WORD, "line": LINE, "paragraph": PARAGRAPH}[what]
                        r.MoveEndpointByRange(END, r, START)
                        r.ExpandToEnclosingUnit(u)
                        if how != "this" and not r.Move(u, -1 if how == "previous" else 1):
                            return Receipt("no", f"There is no {how} {what}.")
                text = r.GetText(-1)
                if not text.strip():
                    return Receipt("no", f"There is no text in {how} {what}." if what != "all" else "There is no text here.")
                return self._select(p, r, text, f"Selected {'all' if what == 'all' else how + ' ' + what}")
            return Receipt("no", "Put the cursor in some text first.")
        return self._answered(run)

    # --- changing text -------------------------------------------------------------------------------
    def _writable(self, hwnd: int, app: str):
        """(control, its text pattern) you are typing in, or the reason there is none."""
        if NEVER_IN.search(app) or TERMINALS.search(app):
            return "I don't change text in this app."
        el = self.ia.GetFocusedElement()
        p = self._pattern(el, TEXT, "Text") if el and not el.CurrentIsPassword else None
        if self.foreground() != hwnd or p is None or el.CurrentControlType not in (50004, 50030):
            return "Put the cursor in the text first."
        fixed = el.GetCurrentPropertyValue(P_READONLY) is True
        if fixed or p.DocumentRange.GetAttributeValue(A_READONLY) is True:
            return "This text can't be changed."
        return el, p

    def edit(self, hwnd: int, app: str, words: str, n: int, by: str | Callable[[str], str], every: bool = False) -> Receipt:
        """Put `by` (or by(old)) in place of these words, or of the selection when there are none. n: which one, 0 when you
        did not say."""
        def run() -> Receipt:
            where = self._writable(hwnd, app)
            if isinstance(where, str):
                return Receipt("no", where)
            el, p = where
            if not words:
                sel = p.GetSelection()
                r = sel.GetElement(0) if sel and sel.Length else None
                old = r.GetText(-1) if r else ""
                if not old:
                    return Receipt("no", "Nothing is selected.")
                return self._put(hwnd, el, p, r, old, by(old) if callable(by) else by)
            text = p.DocumentRange.GetText(-1)
            every_place = [m.span() for m in _words(words).finditer(text)]
            # whole words only: "cat" must not change "category"
            found = [(i, *s) for i, s in enumerate(every_place, 1) if _whole(text, *s)]
            if every_place and not found:
                return Receipt("no", f"\u201c{words[:40]}\u201d is only inside other words here, so I left it alone.")
            if not found or n > len(found):
                return Receipt("no", f"\u201c{words[:40]}\u201d is here only {len(found)} time{'s' * (len(found) != 1)}."
                               if found else f"I can't find \u201c{words[:40]}\u201d in this text.")
            if len(found) > 1 and not n and not every:
                return Receipt("no", f"\u201c{words[:40]}\u201d is here {len(found)} times. Say \u201cthe second "
                                     f"{words[:40]}\u201d or \u201cevery {words[:40]}\u201d.")
            whole, done = None, 0                          # all of it as one edit, for undo
            for at in reversed(found if every else [found[(n or 1) - 1]]):     # from the end: earlier places keep still
                if (hit := self._range(p, words, *at)) is None:
                    out = Receipt("no", "I see those words, but this app won't tell me exactly where they are.")
                else:
                    old = hit.GetText(-1)
                    out = self._put(hwnd, el, p, hit, old, by(old) if callable(by) else by)
                if out.state != "done":
                    return out if not done else \
                        Receipt("unconfirmed", f"I changed {done} of {len(found)} places, then stopped. {out.text}")
                done += 1
                if whole is not None:
                    self.last = Edit(hwnd, el, whole.before, self.last.after, [*whole.places, *self.last.places],
                                     [*whole.texts, whole.after])
                whole = self.last
            return Receipt("done", f"Changed {done} place{'s' * (done != 1)}") if every else out
        return self._answered(run)

    def _put(self, hwnd: int, el, p, r, old: str, new: str) -> Receipt:
        """Select r, type over it, and compare the whole text with what it should be now."""
        if new and not keys.PRINTABLE.match(new):
            return Receipt("no", "I only type plain text on one line.")
        if new == old:
            return Receipt("no", "That changes nothing.")
        head = p.DocumentRange.Clone()
        head.MoveEndpointByRange(END, r, START)
        before, at = p.DocumentRange.GetText(-1), len(head.GetText(-1))
        if before[at:at + len(old)] != old:
            return Receipt("no", "This app won't tell me exactly where that is.")
        if (picked := self._select(p, r, old, "")).state != "done":
            return picked
        want = before[:at] + new + before[at + len(old):]
        if not keys.hands_off():
            return Receipt("no", "A Ctrl, Shift, Alt or Windows key is down, so I did nothing.")
        if self.foreground() != hwnd or not el.CurrentHasKeyboardFocus:
            return Receipt("no", "The cursor left that text, so I did nothing.")
        self.turns.issue(keys.write, new) if new else self.turns.issue(keys.chord, keys.BACK)
        out = self._seen(lambda: _same(p.DocumentRange.GetText(-1), want),
                         f"\u201c{old[:40]}\u201d is now \u201c{new[:40]}\u201d" if new else
                         f"Deleted \u201c{old[:40]}\u201d", 1.0)
        if out.state != "done":
            return Receipt("unconfirmed", "I typed it, but the text is not what I expected. "
                                          "Check it (Ctrl+Z takes it back).")
        self.last = Edit(hwnd, el, before, p.DocumentRange.GetText(-1), [(before[:at], new, before[at + len(old):])])
        return out

    def undo(self, hwnd: int) -> Receipt:
        """Take back the last edit made by voice, if nothing else has changed since."""
        def run() -> Receipt:
            last = self.last
            if last is None or last.hwnd != hwnd:
                return Receipt("no", "I haven't changed anything here.")
            p = self._pattern(last.el, TEXT, "Text")
            if p is None or p.DocumentRange.GetText(-1) != last.after:
                return Receipt("no", "The text changed after my edit, so I left it alone. Ctrl+Z steps back one by one.")
            if not last.el.CurrentHasKeyboardFocus or self.foreground() != hwnd:
                return Receipt("no", "Put the cursor back in that text first.")
            if not keys.hands_off():
                return Receipt("no", "A Ctrl, Shift, Alt or Windows key is down, so I did nothing.")
            self.last, now, took = None, last.after, 0

            def text():
                return p.DocumentRange.GetText(-1)

            def press(key: int) -> bool:
                """Into this very text, or not at all: you may have clicked elsewhere meanwhile."""
                was = text()
                if self.foreground() != hwnd or not last.el.CurrentHasKeyboardFocus:
                    return False
                self.turns.issue(keys.chord, key, keys.CTRL)
                return self._seen(lambda: not _same(text(), was), "", 1.0).state == "done"
            while took < last.most and press(ord("Z")):    # one press may take back all of it, one place, or a few letters
                took, now = took + 1, text()
                if _same(now, last.before):
                    return Receipt("done", "Undone")
                if not last.on_the_way(now):               # the app took back more than my edit
                    break
            for _ in range(took):                          # all of it or nothing
                if _same(text(), last.after) or not press(ord("Y")):
                    break
            if _same(text(), last.after):
                return Receipt("no", "This app doesn't let me undo only my edit, so I left it. Ctrl+Z is yours.")
            return Receipt("unconfirmed", "Undo stopped halfway. Check the text (Ctrl+Y brings the edit back).")
        return self._answered(run)

    def _sentence(self, p, r, how: str):
        before = p.DocumentRange.Clone()
        before.MoveEndpointByRange(END, r, START)
        text, caret = p.DocumentRange.GetText(-1), len(before.GetText(-1))
        span = sentence_at(text[max(0, caret - 3000):caret], text[caret:caret + 3000], how)
        if span is None:
            return None
        start, end = caret + span[0], caret + span[1]
        r = self._at(p, r, start, end)
        return r if r.GetText(-1) == text[start:end] else None      # refuse, never guess


def popups(hwnd: int) -> list[int]:
    """The visible menus and drop-downs of the app this window belongs to: windows without a title, same program. The
    taskbar is one too: it belongs to File Explorer."""
    import ctypes
    u, out = ctypes.windll.user32, []

    def pid(h):
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(wintypes.HWND(h), ctypes.byref(p))
        return p.value

    def shell(h):
        name = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(wintypes.HWND(h), name, 64)
        return name.value.startswith("Shell_") or name.value in ("Progman", "WorkerW", "DummyDWMListenerWindow",
                                                                 "ThumbnailDeviceHelperWnd")
    mine = pid(hwnd)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(h, _):
        if h != hwnd and u.IsWindowVisible(wintypes.HWND(h)) and not u.GetWindowTextLengthW(wintypes.HWND(h)) \
                and pid(h) == mine and not shell(h):
            out.append(h)
        return True
    u.EnumWindows(each, 0)
    return out[:5]


def _words(words: str) -> re.Pattern:
    """These words in any case, also when a line ends between them."""
    return re.compile(r"\s+".join(map(re.escape, words.split())), re.I)


def _whole(text: str, start: int, end: int) -> bool:
    return not re.search(r"\w\w$", text[max(0, start - 1):start + 1]) and not re.match(r"\w\w", text[end - 1:end + 1])


def _same(a: str, b: str) -> bool:
    """The same text, whatever the app does to line ends and to the space at the end of a line."""
    return _ends(a) == _ends(b)


def _ends(s: str, last: bool = True) -> str:
    """One kind of line end and space. last: this is where the text ends."""
    s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    return s.rstrip("\n") if last else s


def _plain(s: str) -> str:
    return " ".join((s or "").replace("\ufffc", " ").split())


__all__ = ["Uia", "Target", "verdict", "number_targets", "sentence_at", "Stopped"]
