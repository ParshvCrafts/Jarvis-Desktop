"""From the held key to a receipt: listen, understand one command, do it inside its turn, say what was
seen. Words spoken with the key never reach the model, except what follows "show me how to": a command that is not
understood ends here."""
from __future__ import annotations

import logging
import re
import threading
import time
import traceback
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass

from ..skills.fastpath import Quiet
from ..skills.hands import ALIASES, BROWSERS, match_app, norm
from . import intents, keys
from .turns import Stopped, Turn, Turns
from .uia import FOCUSES, NEVER_IN, TERMINALS, by_name, ident, verdict
from .vscode import VSCode
from .windows import Receipt, Windows, app_name, match_windows, names_of

log = logging.getLogger("desk.control")
CONFIRM_S = 10.0             # a question you have not answered by then is void
CHOICE_S = 30.0
AGAIN_S = 30.0               # after that "again" means something else
# what works after the wake word, without the key: things that change nothing but the view. A video or somebody else in the
# room can say these words too
FREE = {"switch", "open", "move", "size", "scroll", "tab", "numbers", "pick", "again", "stop", "where", "guide"}
REPEATS = {"scroll", "tab", "find", "problem"}
# without the key these are about the assistant's answer, not the window
FOR_THE_MODEL = re.compile(r"\b(?:say|repeat|give me)\b", re.I)
EDITS = {"replace", "style", "undo", "rename", "comment"}          # in VS Code: only while the cursor is in the file
STYLES = {"upper": str.upper, "lower": str.lower, "capital": lambda s: s[:1].upper() + s[1:],
          "title": lambda s: re.sub(r"[^\W\d_][\w']*", lambda m: m[0][0].upper() + m[0][1:].lower(), s),
          "snake": lambda s: "_".join(_parts(s)), "kebab": lambda s: "-".join(_parts(s)),
          "pascal": lambda s: "".join(w.capitalize() for w in _parts(s)),
          "camel": lambda s: "".join(w.capitalize() if i else w for i, w in enumerate(_parts(s)))}


# what these words mean in a browser: the keys, and whether the window's title shows that it worked
_C, _S, _A = keys.CTRL, keys.SHIFT, keys.ALT
BROWSER = {"new tab": ((ord("T"), _C), True), "close tab": ((ord("W"), _C), True), "reopen tab": ((ord("T"), _C, _S), True),
           "reload": ((ord("R"), _C), False), "page back": ((0x25, _A), True), "page forward": ((0x27, _A), True),
           "zoom in": ((0xBB, _C), False), "zoom out": ((0xBD, _C), False), "zoom reset": ((0x30, _C), False),
           "address bar": ((ord("L"), _C), False)}
CLIPBOARD = {"copy": "ctrl+c", "cut": "ctrl+x", "paste": "ctrl+v", "redo": "ctrl+y"}
# keys you may ask for by name: they move, find, or are undone with Ctrl+Z. Not Enter (it sends), not Delete, not Win or F5
ALLOWED = ({"escape", "tab", "shift+tab", "up", "down", "left", "right", "home", "end", "page up", "page down",
            "f2", "f3", "f11", "f12",
            "alt+left", "alt+right", "alt+up", "alt+down", "ctrl+home", "ctrl+end", "ctrl+plus", "ctrl+minus", "ctrl+zero",
            "ctrl+0", "ctrl+slash", "ctrl+tab", "ctrl+shift+tab", "ctrl+left", "ctrl+right"}
           | {f"ctrl+{k}" for k in "abcfglkpstuvxyz"} | {f"ctrl+shift+{k}" for k in "efgopt"})


def _parts(s: str) -> list[str]:
    """training loss, trainingLoss, training_loss -> training, loss"""
    return [w.lower() for w in re.split(r"[\W_]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)) if w]


@dataclass
class Choice:
    """What the numbers on the screen stand for."""
    kind: str                                              # windows, targets or files
    items: list
    until: float
    hwnd: int = 0
    app: str = ""
    stops: int = 0


class Control:
    def __init__(self, turns: Turns, windows: Windows, uia, hands, screen, voice,
                 clock: Callable[[], float] = time.monotonic, code: VSCode | None = None, guide=None,
                 spawn=lambda fn: threading.Thread(target=fn, daemon=True, name="command").start(),
                 record: Callable[..., None] = lambda *a: None):
        self.turns, self.windows, self.uia, self.hands = turns, windows, uia, hands
        self.screen, self.voice, self.clock, self.spawn = screen, voice, clock, spawn
        self.code = code or VSCode(turns)
        self.guide = guide                                 # guide.Guide, or None: then you are told
        self.record = record                               # (verbs, how it was given, worked, start, why not): the audit
        self.did: list[str] = []                           # the verbs of the command being done
        self.turn: Turn | None = None
        self.choice: Choice | None = None
        self.question: tuple | None = None                 # (what to do, until): waits for a tap
        self.lock = threading.Lock()                       # one command at a time
        self.typed_at = -1.0
        self.by_key = True                                 # the command being done came with the key or was typed
        self.last: intents.Cmd | None = None               # for "again"
        self.last_at = 0.0
        self.found: tuple[str, int] | None = None          # for "find next"
        # set by the app: the key's name, whether a tap starts listening, the stop key, the wake word's commands
        self.key, self.tap_talks, self.stop_name, self.hands_free = "Right Ctrl", False, "Ctrl+Alt+Backspace", True
        voice.on_command, voice.command_vocab = self.heard, self.vocab

    # --- the key (keyboard thread: quick, never raising) ---------------------------------------------
    def key_down(self) -> None:
        self._listen(hold=True)

    def _listen(self, hold: bool) -> None:
        self.turn = self.turns.begin()
        self.question = None
        why = self.voice.command_down(hold, self.turn)
        self.screen.say("no" if why else "listening", why or "Listening")

    def key_up(self) -> None:
        if self.voice.phase == "command":
            self.screen.say("busy", "\u2026")
            self.voice.command_up()

    def key_abort(self) -> None:
        """The key was part of a normal shortcut."""
        self.voice.command_cancel()
        if self.turn is not None:
            self.turn.why = "a shortcut"
        self.screen.say("done", "Cancelled")

    def key_tap(self) -> None:
        """A quick press answers the question on the strip. Otherwise (tap_talks) it listens until you stop talking:
        some laptops send their Copilot key as a quick press however long it is held."""
        q, self.question = self.question, None
        if q is None or self.clock() > q[1] or q[2] != self.turns.stops:
            if self.tap_talks and self.voice.phase == "command" and self.turn is not None and self.turn.by_key:
                self.key_up()
            elif self.tap_talks:                           # also over the listening that follows the wake word
                self._listen(hold=False)
            return
        self._start(q[0], "confirm")

    def other_key(self, vk: int) -> None:
        """You are typing: your hands win over a command still working, and Esc puts the numbers away."""
        if vk != 0x0D or self.clock() - self.typed_at > 0.5:       # not the Enter that sent "> command"
            self.turns.take_over()
        if vk == 0x1B:
            if self.guide is not None and self.guide.on:
                self.screen.say("no", "I stopped showing you.")
            self.forget()

    # --- a command -------------------------------------------------------------------------------
    def vocab(self) -> str:
        """Names on your screen, so that they are recognised. Only for speech recognition on this computer."""
        apps = [app_name(w) or w["title"].rsplit(" - ", 1)[-1][:30] for w in self.windows.list()[:12]]
        said = [*self._examples(), "scroll down 2", *(f"switch to {a}" for a in apps if a)]
        return " ".join(s[0].upper() + s[1:] + "." for s in dict.fromkeys(said))     # a "Commands:" list leaks into the text

    def heard(self, text: str, turn: Turn | None) -> None:
        """turn: the one that was listening. You may have pressed the key again while these words were worked out."""
        if turn is None or not turn.live:
            if turn is None or self.turns.current is turn:
                self.screen.say("done", "Cancelled")
            return
        if not turn.by_key and not self._free(text):       # listening for a number after the wake word
            if not isinstance(intents.parse_all(text), intents.Miss):
                self.screen.say("no", f"Hold {self.key} for that one.")
            return                                         # silence or other talk in the room: nothing to say
        self._start(lambda: self.do(text), "voice", turn)

    def _free(self, text: str) -> list[intents.Cmd] | None:
        """The commands in this text, if all of them may run without the key and can be done here. "Open the door"
        or "switch to a cheaper plan" name nothing on this computer: those are for the model."""
        steps = intents.parse_all(text)
        if isinstance(steps, intents.Miss) or \
                any(s.verb not in FREE and s.how not in ("new tab", "reopen tab") for s in steps):
            return None
        open_choice = self._chosen() is not None
        for i, s in enumerate(steps):
            if s.verb in ("pick", "stop") and not open_choice or s.verb == "again" and not self._again():
                return None
            if s.verb == "switch" and s.arg and not match_windows(s.arg, self.windows.list()) and \
                    not any(b.verb == "open" and norm(b.arg) == norm(s.arg) for b in steps[:i]):
                return None
            if s.verb == "guide" and not (s.how == "here" or s.how == "next" and self.guide and self.guide.on):
                return None                                # "show me how to cook pasta" is not about this window
            if s.verb == "open" and not self._is_app(s.arg):
                return None
        return steps

    def _is_app(self, name: str) -> bool:
        """The name of an app here, or the start of one. "Start recording" is not about Business Recording Manager."""
        app, want = match_app(name, self.hands.app_list())[0], norm(name)
        return app is not None and (norm(ALIASES.get(want, "")) == norm(app) or f"{norm(app)} ".startswith(want + " "))

    def _again(self) -> bool:
        return self.last is not None and self.clock() - self.last_at <= AGAIN_S

    def _chosen(self) -> Choice | None:
        """What the numbers stand for, while they still hold."""
        ch = self.choice
        return ch if ch is not None and self.clock() <= ch.until and ch.stops == self.turns.stops else None

    def _offer(self, kind: str, items: list, hwnd: int = 0, app: str = "") -> None:
        self.turns.check()                                  # a Stop in between: offer nothing
        self.choice = Choice(kind, items, self.clock() + CHOICE_S, hwnd, app, self.turns.stops)

    def asked(self, text: str, stops: int | None = None) -> str | None:
        """A message (after the wake word, or typed in the panel) that is really a harmless command for this computer: done
        here at once, without the model. None: not one. stops: the count of Stops when it was given."""
        stops = self.turns.stops if stops is None else stops
        steps = None if not self.hands_free or FOR_THE_MODEL.search(text) else self._free(text)
        if steps is None or any(s.verb == "where" and not self._in_sight(s) for s in steps):
            self.last = None                               # "again" is now about the model's answer
            return None                                    # "where is Austin" is not about this window
        if stops != self.turns.stops:                      # Stop, after you said it
            return Quiet("Stopped")
        if self.voice.phase == "command" and self.turn is not None and self.turn.by_key:
            return Quiet("Cancelled")                      # you are holding the key by now: that command counts
        self.typed_at = self.clock()
        turn = self.turns.begin(by_key=False, stops=stops)
        r = self._run(lambda: self.do(text), "asked", turn)
        if r is None:
            return Quiet("Stopped")
        said = r.text.replace("{key}", self.key)
        if r.state not in ("done", "ask", "busy"):
            return said                                    # you may not be looking: say what went wrong
        out = Quiet(said)
        if self.choice is not None:                        # numbers on the screen: the next word is one of them
            out.then = lambda: self._follow(turn)
        return out

    def _follow(self, turn: Turn) -> None:
        if turn.live:
            self.turn = turn
            self.voice.follow(turn)

    def _in_sight(self, c) -> bool:
        """The window you are in shows something with this name. Any trouble finding out means no."""
        try:
            w = self.windows.target()
            return bool(w and not NEVER_IN.search(ident(w)) and
                        by_name(self.uia.targets(w["hwnd"], w["rect"]), c.arg, c.how, loose=False))
        except Exception as e:  # noqa: BLE001  the model answers instead
            log.info("could not look for a name: %s", type(e).__name__)
            return False

    def typed(self, text: str) -> None:
        self.typed_at = self.clock()
        self._start(lambda: self.do(text), "typed")

    def _start(self, work: Callable[[], Receipt], source: str, turn: Turn | None = None) -> None:
        turn = turn or self.turns.begin()
        self.spawn(lambda: self._run(work, source, turn))

    def _run(self, work: Callable[[], Receipt], source: str, turn: Turn) -> Receipt | None:
        """Do it, show what came of it. None: Stop or a newer command came in between."""
        t, started = time.perf_counter(), self.clock()
        with self.lock, self.turns.running(turn):
            self.by_key, self.did = turn.by_key, []
            try:
                self.turns.check()
                r = work()
            except Stopped as e:
                r = Receipt("no", "Stopped: you took over." if "took over" in str(e) else "Stopped")
            except NoWindow:
                r = Receipt("no", "No window is in front.")
            except OffLimits:
                r = Receipt("no", "I do nothing inside this window. It looks like a password manager or something similar.")
            except Exception as e:  # noqa: BLE001  you get an answer; the log gets no text, it may be yours
                log.error("command failed: %s\n%s", type(e).__name__, "".join(traceback.format_tb(e.__traceback__)))
                r = Receipt("no", f"That went wrong ({type(e).__name__}). Check the window before trying again.")
            if self.did:                                   # what was said and what is on the screen stay out of both logs
                ok = r.state in ("done", "busy")                 # busy: it started, and goes on by itself
                self.record(self.did, source, ok, started, "" if ok else r.state)
        log.info("command (%s): %s in %.0f ms", source, r.state, (time.perf_counter() - t) * 1000)
        if turn.stops != self.turns.stops or self.turns.current is not turn:
            return None                                    # the strip already belongs to Stop or to a newer command
        if r.text:                                         # "next step" has none: the guide itself speaks
            w = self.windows.target()
            self.screen.say(r.state, r.text.replace("{key}", self.key), w and w["rect"])
        return r

    def forget(self) -> None:
        self.choice = self.question = None
        if self.guide is not None:
            self.guide.end()
        self.screen.hide_labels()

    def do(self, text: str) -> Receipt:
        steps = intents.parse_all(text)
        if isinstance(steps, intents.Miss):
            return Receipt("no", steps.why + (" Say \u201chelp\u201d for the list." if steps.help else ""))
        for i, c in enumerate(steps, 1):
            self.turns.check()
            r = self._step(c)
            if r.state != "done" and i < len(steps):       # the rest was meant for what this step should have done
                return Receipt(r.state, f"Stopped at step {i} of {len(steps)}. {r.text}")
        return r

    def _step(self, c: intents.Cmd) -> Receipt:
        log.info("command: %s", c.verb)
        self.did.append(c.verb)
        if c.verb == "again":
            if not self._again():
                return Receipt("no", "There is nothing to repeat. Scrolling, tabs and finding can be repeated.")
            for _ in range(min(c.n, 10)):
                self.turns.check()
                if (r := self._step(self.last)).state != "done":
                    break
            self.last_at = self.clock()
            return r
        if c.verb == "pick":
            return self._pick(c.n)
        if c.verb == "guide" and c.how == "next":
            return self._next_step()
        self.forget()                                      # any other command: the numbers no longer hold
        r = getattr(self, "_" + c.verb)(c)
        self.last = (intents.Cmd("find", how="next") if c.verb == "find" else c) if c.verb in REPEATS else None
        self.last_at = self.clock()
        return r

    # --- the verbs -------------------------------------------------------------------------------
    def _stop(self, c) -> Receipt:
        return Receipt("done", "Cancelled")

    def _help(self, c) -> Receipt:
        return Receipt("help", "Hold {key} and say:\n" + "\n".join(f"\u2022  {e}" for e in self._examples())
                       + f"\n\n{self.stop_name} stops everything.")

    def _examples(self) -> tuple:
        w = self.windows.target()
        return intents.EXAMPLES + intents.CODE_EXAMPLES if w and self.code.is_front(w) else intents.EXAMPLES

    def _switch(self, c) -> Receipt:
        if c.how == "back":
            w = self.windows.previous()
            return self.windows.switch(w) if w else Receipt("no", "There is no other window open.")
        found = match_windows(c.arg, self.windows.list())
        if not found:
            return Receipt("no", f"No open window matches \u201c{c.arg[:40]}\u201d. "
                                 f"Say \u201copen {c.arg[:40]}\u201d to start it.")
        if len(found) == 1:
            return self.windows.switch(found[0])
        found = found[:9]
        self._offer("windows", found)
        return Receipt("ask", "Which one? Hold {key} and say the number.\n"
                       + "\n".join(f"{i}  {self.windows.label(w)}" for i, w in enumerate(found, 1)))

    def _open(self, c) -> Receipt:
        """Bring the app forward if it is open; start it if not, or when you say "new"."""
        want = {norm(c.arg), norm(ALIASES.get(norm(c.arg), ""))} - {""}
        if c.how != "new":
            if w := next((w for w in self.windows.list() if names_of(w) & want), None):
                return self.windows.switch(w)
        out = self.hands.open_app({"app": c.arg})
        if not out.get("ok"):
            return Receipt("no", f"{str(out.get('error', 'It did not open'))[:150]}.")
        return Receipt("done", f"Opened {out['app']}") if out.get("verified") else \
            Receipt("unconfirmed", f"I started {out['app']}, but no window has shown up yet.")

    def _here(self, reads: bool = True) -> dict:
        """The window you are in. reads: the command looks into it or acts inside it."""
        w = self.windows.target()
        if w is None:
            raise NoWindow
        if reads and NEVER_IN.search(ident(w)):
            raise OffLimits
        return w

    def _move(self, c) -> Receipt:
        return self.windows.move(self._here(reads=False), c.how, c.n)

    def _size(self, c) -> Receipt:
        return self.windows.size(self._here(reads=False), c.how)

    def _scroll(self, c) -> Receipt:
        w = self._here()
        return self.uia.scroll(w["hwnd"], w["rect"], c.how, c.n)

    def _tab(self, c) -> Receipt:
        return self.uia.tab(self._front(self._here()), c.n if c.how == "next" else -c.n)

    def _find(self, c) -> Receipt:
        w = self._here()
        if self.code.is_front(w):
            if c.how and self.found is None:
                return Receipt("no", "Say what to find first, like \u201cfind training loss\u201d.")
            words = c.arg or self.found[0]
            self.found = (words, 1)
            # without a number: the next one from the cursor
            return self._in_code("find", words=words, n=c.n if c.n > 1 else 0, step=-1 if c.how == "previous" else 1)
        words, n = c.arg, c.n
        if c.how:
            if self.found is None:
                return Receipt("no", "Say what to find first, like \u201cfind training loss\u201d.")
            words, n = self.found[0], self.found[1] + (1 if c.how == "next" else -1)
            if n < 1:
                return Receipt("no", "That was the first one.")
        r = self.uia.find(self._front(w), words, n)
        if r.state == "done":
            self.found = (words, n)
        return r

    def _select(self, c) -> Receipt:
        w = self._here()
        how, _, what = c.how.partition(" ")
        if self.code.is_front(w):
            return self._in_code("find", words=c.arg, n=c.n, side=c.how) if c.arg else \
                self._in_code("unit", how=how, what=what or "all")
        if c.arg:
            return self.uia.find(self._front(w), c.arg, c.n, c.how)
        if what == "function":
            return Receipt("no", "I can select functions only in VS Code.")
        return self.uia.unit(self._front(w), how, what or "all")

    def _named(self, c, verb: str) -> tuple[dict, list] | Receipt:
        """The controls you named in the window you are in."""
        w = self._here()
        self._front(w)
        try:
            found = self.uia.targets(w["hwnd"], w["rect"])
        except TimeoutError:
            return Receipt("no", "That app is not answering.")
        hits = by_name(found, c.arg, c.how)
        self.turns.check()
        return (w, hits) if hits else Receipt("no", f"I can't see \u201c{c.arg[:40]}\u201d here. "
                                                    f"Say \u201cshow numbers\u201d to {verb} by number.")

    def _press(self, c) -> Receipt:
        """A control by its name, with the same rules as by its number."""
        got = self._named(c, "choose")
        if isinstance(got, Receipt):
            return got
        w, hits = got
        self._offer("targets", hits, w["hwnd"], ident(w))
        if len(hits) == 1:
            return self._pick(1)
        self.screen.labels([(t.n, t.rect) for t in hits], w["hwnd"])
        return Receipt("ask", f"There are {len(hits)}. Hold {{key}} and say the number.")

    def _where(self, c) -> Receipt:
        """Points at it and does nothing."""
        got = self._named(c, "look")
        if isinstance(got, Receipt):
            return got
        w, hits = got
        self.screen.point([t.rect for t in hits[:9]], w["hwnd"])
        return Receipt("done", f"Here: {hits[0].spoken}" if len(hits) == 1 else f"{len(hits)} places")

    def _guide(self, c) -> Receipt:
        """Points at one step after the other; you do them."""
        w = self._here()
        if self.guide is None:
            return Receipt("no", "I can't show you around in this app.")
        self._front(w)
        app = app_name(w) or "this app"
        self.turns.check()
        self.guide.start(c.arg, w, app)
        return Receipt("busy", f"Working out how, in {app} \u2026")

    def _next_step(self) -> Receipt:
        if self.guide is None or not self.guide.on:
            return Receipt("no", "I'm not showing you anything right now.")
        return Receipt("busy", "" if self.guide.next() else "Still working out the steps \u2026")

    def _web(self, c) -> Receipt:
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(c.arg) if c.how == "search" else \
            c.arg if "://" in c.arg else "https://" + c.arg
        out = self.hands.open_url({"url": url})
        if not out.get("ok"):
            return Receipt("no", f"{str(out.get('error', 'It did not open'))[:150]}.")
        return Receipt("done" if out.get("verified") else "unconfirmed",
                       str(out.get("page") or out.get("message", ""))[:100])

    def _key(self, c) -> Receipt:
        """One of a short list of keys, into the window you are in."""
        w = self._here()
        app, code = ident(w), self.code.is_front(w)
        chord, by_title = BROWSER.get(c.how, (None, False))
        name = CLIPBOARD.get(c.how, c.how)
        if chord is None and name not in ALLOWED:
            return Receipt("no", f"{name[0].upper()}{name[1:]} is one to press yourself.")
        if TERMINALS.search(app):
            return Receipt("no", "I don't press keys in this app.")
        if chord is not None and w["exe"].lower() not in BROWSERS and not (code and c.how in ("close tab", "reopen tab")):
            return Receipt("no", "That works in a browser. Switch to one first.")
        hwnd = self._front(w)
        if chord is None:
            *mods, key = name.split("+")
            vk = keys.NAMED.get(key) or (0x6F + int(key[1:]) if re.fullmatch(r"f\d+", key) else ord(key.upper()))
            chord = (vk, *({"ctrl": _C, "shift": _S, "alt": _A}[m] for m in mods))
        # in a terminal Ctrl+C ends a program and Ctrl+W deletes a word
        if code and (at := self.code.cursor()) not in ("file", "other"):
            return Receipt("no", at)
        if not code and c.how not in BROWSER and self.uia.in_terminal():
            return Receipt("no", "The cursor is in a terminal, so I pressed nothing.")
        if not keys.hands_off():
            return Receipt("no", "A Ctrl, Shift, Alt or Windows key is down, so I did nothing.")
        if self.windows.api.foreground() != hwnd:
            return Receipt("no", "Another window came to the front, so I did nothing.")
        copies = keys.clipboard_count()
        if not self.turns.issue(keys.chord, *chord):
            return Receipt("no", "Windows did not take the key.")
        if c.how in ("copy", "cut"):
            if self.windows._until(lambda: keys.clipboard_count() != copies, 1.0):
                return Receipt("done", "Copied" if c.how == "copy" else "Cut")
            return Receipt("no", f"Nothing was {'copied' if c.how == 'copy' else 'cut'}. Select something first.")
        if not by_title:                                   # what the app did with it cannot be seen
            return Receipt("done", f"Pressed the keys for {c.how}" if c.how in BROWSER else f"Pressed {name}")
        def now():
            return next((x["title"] for x in self.windows.list() if x["hwnd"] == hwnd), None)
        if self.windows._until(lambda: now() != w["title"], 1.5):
            return Receipt("done", (now() or "Closed")[:60])
        return Receipt("unconfirmed", f"I asked for {c.how}, but the window looks the same.")

    # --- changing text -----------------------------------------------------------------------------
    def _edit(self, c) -> Receipt:
        # first: selecting moves the cursor into the file
        if c.how and self.code.is_front(self._here()) and (why := self._not_typing()):
            return Receipt("no", why)
        if c.how and (r := self._select(intents.Cmd("select", how=c.how))).state != "done":
            return r
        w = self._here()
        if self.code.is_front(w):
            return self._in_code("replace", words=c.arg, n=max(c.n, 0), every=c.n < 0, by=c.to)
        return self.uia.edit(self._front(w), ident(w), c.arg, max(c.n, 0), c.to, c.n < 0)

    def _style(self, c) -> Receipt:
        w = self._here()
        if self.code.is_front(w):
            return self._in_code("style", how=c.how)
        hwnd, app = self._front(w), ident(w)
        r = self.uia.edit(hwnd, app, "", 0, STYLES[c.how])
        if r.text.startswith("Nothing is selected") and self.uia.unit(hwnd, "this", "word").state == "done":
            r = self.uia.edit(hwnd, app, "", 0, STYLES[c.how])
        return r

    def _undo(self, c) -> Receipt:
        w = self._here()
        return self._in_code("undo") if self.code.is_front(w) else self.uia.undo(self._front(w))

    # --- VS Code -------------------------------------------------------------------------------------
    def _not_typing(self) -> str:
        """Why an edit must not go to the file: your cursor is in the terminal, a search box or a chat."""
        self._front(self._here())
        return self.code.not_typing()

    def _in_code(self, verb: str, **args) -> Receipt:
        w = self._here()
        if not self.code.is_front(w):
            return Receipt("no", "That works in VS Code only. Switch to it first.")
        self._front(w)
        if verb in EDITS and (why := self._not_typing()):
            return Receipt("no", why)
        out = self.code.do(verb, **args)
        state, text = str(out.get("state", "no")), str(out.get("text", ""))[:300]
        if state == "choose":
            items = [str(i) for i in out.get("items", [])][:9]
            self._offer("files", items)
            return Receipt("ask", "Which one? Hold {key} and say the number.\n"
                           + "\n".join(f"{i}  {p}" for i, p in enumerate(items, 1)))
        if state == "ask":
            self._ask(lambda: self._in_code(verb, **args, sure=out.get("at")))      # what you were shown, nothing else
            return Receipt("ask", text + " Tap {key}.")
        return Receipt(state, text)

    def _line(self, c) -> Receipt:
        return self._in_code("line", n=c.n, to=int(c.how or 0))

    def _problem(self, c) -> Receipt:
        return self._in_code("problem", step={"previous": -1, "this": 0, "next": 1}[c.how])

    def _file(self, c) -> Receipt:
        return self._in_code("open", words=c.arg)

    def _symbol(self, c) -> Receipt:
        return self._in_code("symbol", words=c.arg)

    def _rename(self, c) -> Receipt:
        return self._in_code("rename", to=c.arg)

    def _comment(self, c) -> Receipt:
        return self._in_code("comment")

    def _save(self, c) -> Receipt:
        return self._in_code("save")

    def _view(self, c) -> Receipt:
        if self.code.is_front(self._here()):
            return self._in_code("view", which=c.how)
        return self._open(intents.Cmd("open", c.arg))      # "open terminal" outside VS Code means the app

    def _numbers(self, c) -> Receipt:
        if c.how == "hide":
            return Receipt("done", "Numbers off")
        w = self._here()
        hwnd = self._front(w)
        try:
            found = self.uia.targets(hwnd, w["rect"])
        except TimeoutError:
            return Receipt("no", "That app is not answering.")
        if not found:
            return Receipt("no", "This window doesn't show me its controls.")
        self._offer("targets", found, hwnd, ident(w))
        self.screen.labels([(t.n, t.rect) for t in found], hwnd)
        return Receipt("done", "Hold {key} and say a number")

    def _front(self, w: dict) -> int:
        """A typed command leaves the assistant's panel in front: give your window the focus back first."""
        if self.windows.api.foreground() != w["hwnd"]:
            self.windows.switch(w)
        return w["hwnd"]

    def _use(self, item, hwnd: int, app: str, confirmed: bool = False) -> Receipt:
        if self.windows.api.ours(self.windows.api.foreground()):       # you typed the number in the panel
            if w := next((w for w in self.windows.list() if w["hwnd"] == hwnd), None):
                self.windows.switch(w)
        if not self.by_key and not confirmed and verdict(item, app) == "go" and item.kind not in FOCUSES | {"tab"}:
            # anyone in the room can say a number, and a list item can be a setting
            return Receipt("ask", f"Press {item.spoken}? Tap {{key}}.")
        return self.uia.act(item, hwnd, app, confirmed)

    def _ask(self, work: Callable[[], Receipt]) -> None:
        self.turns.check()                                  # a Stop in between: ask nothing
        self.question = (work, self.clock() + CONFIRM_S, self.turns.stops)

    def _pick(self, n: int) -> Receipt:
        ch = self._chosen()
        if ch is None:
            self.forget()
            return Receipt("no", "Say \u201cshow numbers\u201d first.")
        if not 1 <= n <= len(ch.items):
            return Receipt("no", f"There is no {n}. The numbers go up to {len(ch.items)}.")
        item = ch.items[n - 1]
        self.forget()                                      # one use: the next pick needs a fresh look
        if ch.kind == "files":
            return self._in_code("open", path=item)
        if ch.kind == "windows":
            if not any(w["hwnd"] == item["hwnd"] for w in self.windows.list()):
                return Receipt("no", "That window is closed now.")
            return self.windows.switch(item)
        r = self._use(item, ch.hwnd, ch.app)
        if r.state == "ask":
            self._ask(lambda: self._use(item, ch.hwnd, ch.app, confirmed=True))
        elif r.state == "done" and item.kind == "drop-down" and r.text.startswith("Opened"):
            self._numbers(intents.Cmd("numbers", how="show"))          # its options, so you can say the next number
        return r


class NoWindow(Exception):
    """You are in no window."""


class OffLimits(Exception):
    """You are in a window that is never read or touched."""

