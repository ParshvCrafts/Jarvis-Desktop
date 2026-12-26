"""Timers, focus sessions, media keys and this computer's state, reached two ways: at once when the request is simple
enough to understand here (fast), and as tools for the model for everything else ("remind me in like ten minutes or so
to stretch"). Every request is planned first and run after, so one with several parts runs only when all of them parse."""
from __future__ import annotations

import datetime as dt
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path

from ..win import system
from . import fastpath
from . import focus as focus_mod
from . import timers as timers_mod

log = logging.getLogger("desk.reflexes")
LABEL_MAX = 80


class Reflexes:
    def __init__(self, timers: timers_mod.Timers, arms, data: Path, user32=None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time, stats: Callable[[str], str] = system.reply,
                 weather: Callable[[], str] | None = None, name: str = "jarvis"):
        self.timers, self.arms, self.data, self.user32 = timers, arms, data, user32
        self.sleep, self.clock, self.stats, self.weather, self.name = sleep, clock, stats, weather, name

    # the work, shared by both routes ---------------------------------------------------------------------------
    def focus_start(self, seconds: float) -> str:
        old = [i for i in self.timers.pending() if i["kind"] == "focus"]
        item = self.timers.add(seconds, "", "focus")            # ValueError: the running session stays
        self.timers.cancel_ids({i["id"] for i in old})          # one session at a time
        u32 = self.user32
        if u32 is None:
            return focus_mod.start_text(item["seconds"], [])
        return focus_mod.start_text(item["seconds"], focus_mod.minimize(
            self.arms.wins(), focus_mod.apps(self.data), u32.ShowWindowAsync,
            is_min=lambda h: bool(u32.IsIconic(h)), settle=lambda: self.sleep(0.4)))

    def focus_stop(self) -> str:
        return focus_mod.stop_text(self.timers.cancel("focus"))

    def timer_set(self, seconds: float, label: str, kind: str) -> str:
        return timers_mod.set_text(self.timers.add(seconds, label, kind))

    def timer_cancel(self, kind: str, every: bool) -> str:
        return timers_mod.cancel_text(self.timers.cancel(None if kind == "all" else kind, every=every), kind)

    def timer_list(self) -> str:
        return timers_mod.list_text(self.timers.pending(), self.clock())

    # the fast path ---------------------------------------------------------------------------------------------
    def plan(self, text: str) -> Callable[[], str] | None:
        """What would be done for this request, not yet done; None when the model should answer it."""
        if (cmd := fastpath.media_command(text)) is not None:
            return lambda: fastpath.media_reply(cmd[0], self.arms.media_key({"key": cmd[0], "times": cmd[1]}))
        if (q := fastpath.play_query(text)) is not None:
            return lambda: fastpath.play_reply(self.arms.play_youtube({"query": q}))
        if (f := fastpath.focus_request(text)) is not None:
            return self.focus_stop if f[0] == "stop" else (lambda: self.focus_start(f[1]))
        if (t := fastpath.timer_request(text)) is not None:
            return lambda: self.timer_set(t[1], t[2], t[0])
        if (c := fastpath.timer_cancel(text)) is not None:
            return lambda: self.timer_cancel(c[0], c[1])
        if fastpath.timer_query(text):
            return self.timer_list
        if (what := fastpath.stats_query(text)) is not None:
            return lambda: self.stats(what)
        what = fastpath.vocab_query(text)
        if what in ("battery", "cpu", "ram", "gpu"):
            return lambda: self.stats(what)
        if what in ("time", "date"):
            return lambda: fastpath.answer("what's the " + what) or ""
        return None

    def fast(self, text: str) -> str | None:
        """The spoken reply, or None. Several parts ("my battery and the time? answer briefly") are answered
        together only when every part is local; otherwise the whole request goes to the model, untouched."""
        text = fastpath.strip_name(text, self.name)
        steps = []
        one = self.plan(text)
        if one is not None:
            steps = [one]
        else:
            parts = fastpath.split_requests(text)
            if not parts or len(parts) > 4:
                return None
            for p in parts:
                if (step := self.plan(p)) is None:            # the weather is only answered on its own
                    return fastpath.answer(p, weather=self.weather) if len(parts) == 1 else None
                steps.append(step)
        out = []
        for step in steps:
            try:
                out.append(step())
            except ValueError as e:                              # out of range, too many timers: say why
                out.append(f"I can't do that: {e}.")
        return " ".join(o for o in out if o) or None

    # the model's tools (timer, focus, computer_status) --------------------------------------------------------
    @staticmethod
    def _ok(message: str) -> dict:
        return {"ok": True, "verified": True, "message": message}

    def timer_action(self, p: dict) -> dict:
        """{"action": "set", "kind": "timer"|"reminder", "seconds": n | "at": "3:30 pm", "label": "..."} /
        {"action": "list"} / {"action": "cancel", "kind": "timer"|"reminder"|"all", "all": bool}."""
        action = p.get("action")
        if action == "list":
            return self._ok(self.timer_list())
        if action == "cancel":
            kind = p.get("kind", "all")
            if kind not in ("timer", "reminder", "all"):
                return {"ok": False, "error": "kind must be timer, reminder or all"}
            want = str(p.get("label") or "").strip().lower()
            if want:                                     # "cancel the stretch reminder": by its words, any kind
                hit = [i for i in self.timers.pending() if i["kind"] != "focus" and want in i["label"].lower()]
                self.timers.cancel_ids({i["id"] for i in hit})
                if hit:
                    return self._ok(timers_mod.cancel_text(hit, hit[0]["kind"]))
            else:
                before = len(self.timers.pending())
                text = self.timer_cancel(kind, bool(p.get("all", kind == "all")))
                if len(self.timers.pending()) < before:
                    return self._ok(text)
            # nothing cancelled: say so plainly
            left = timers_mod.list_text(self.timers.pending(), self.clock())
            return {"ok": True, "verified": False, "message": f"nothing was cancelled. {left}"}
        if action != "set":
            return {"ok": False, "error": "action must be set, list or cancel"}
        kind = p.get("kind", "timer")
        if kind not in ("timer", "reminder"):
            return {"ok": False, "error": "kind must be timer or reminder"}
        label = re.sub(r"[\x00-\x1f\x7f]", " ", str(p.get("label") or "")).strip()[:LABEL_MAX]
        if isinstance(p.get("at"), str) and p["at"].strip():
            secs = fastpath.seconds_until(p["at"], dt.datetime.fromtimestamp(self.clock()))
            if secs is None:
                return {"ok": False, "error": f"I can't read the time {p['at'][:20]!r}; say it like 3:30 pm"}
        else:
            secs = p.get("seconds")
            if isinstance(secs, bool) or not isinstance(secs, (int, float)):
                return {"ok": False, "error": "give seconds or at"}
        try:
            return self._ok(self.timer_set(float(secs), label, kind))
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    def focus_action(self, p: dict) -> dict:
        """{"action": "start", "minutes": 25} / {"action": "stop"}."""
        if p.get("action") == "stop":
            return self._ok(self.focus_stop())
        if p.get("action") != "start":
            return {"ok": False, "error": "action must be start or stop"}
        minutes = p.get("minutes", 25)
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 1 <= minutes <= 480:
            return {"ok": False, "error": "minutes must be 1 to 480"}
        try:
            return self._ok(self.focus_start(minutes * 60.0))
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    def status_action(self, p: dict) -> dict:
        what = p.get("what", "all")
        if what not in ("battery", "cpu", "ram", "gpu", "all"):
            return {"ok": False, "error": "what must be battery, cpu, ram, gpu or all"}
        return self._ok(self.stats(what))
