"""Every tool the model can call, in one list. To add one: write a function that takes the arguments and returns a dict
(say honestly whether it worked) or a string, and describe it here. The gate does the rest."""
from __future__ import annotations

import threading

from ..core.gate import Tool
from ..core.llm import Client
from .browse import Browse
from .browse_task import run_task
from .hands import MEDIA_KEYS, Hands
from .reflexes import Reflexes
from .screen import Screen
from .web import LookupFailed, Web

PLACE = {"type": "string", "maxLength": 80, "description": "city, e.g. 'Tokyo' or 'Austin, Texas'; omit for home"}
WORDS = {"type": "string", "maxLength": 300, "pattern": r"[\s\S]*\S[\s\S]*"}      # not blank
URL = {"type": "string", "maxLength": 2000, "pattern": r"^https?://[^\s/@]+(/\S*)?$"}      # no user@host


def obj(required: tuple[str, ...] = (), **props) -> dict:
    return {"type": "object", "properties": props, "required": list(required)}


def build(client: Client, hands: Hands, reflex: Reflexes, screen: Screen, web: Web, surfer: Browse) -> list[Tool]:
    def lookup(fn):
        """A look-up that failed is an answer, not a crash."""
        def run(args: dict) -> dict:
            try:
                return fn(args)
            except LookupFailed as e:
                return {"ok": False, "error": str(e)}
        return run

    def browse(args: dict, cancel: threading.Event) -> dict:
        try:
            return run_task(surfer, lambda system, user, stop: client.complete(system, user, cancel=stop),
                            args["goal"], args.get("url", ""), cancel)
        finally:
            surfer.finish()

    return [
        Tool("open_app", "Open an installed app by name (Chrome, VS Code, Word, Spotify, Settings...). Terminals and "
             "installers are refused. The result says whether its window appeared.",
             obj(("app",), app={"type": "string", "maxLength": 40}), hands.open_app, effect="act"),
        Tool("open_url", "Open a web page in the user's browser. Not for music or videos: use play_youtube.",
             obj(("url",), url=URL), hands.open_url, effect="act", outgoing=True),
        Tool("play_youtube", "Play music or a video: give search words; it opens the top YouTube result and starts it. "
             "Use it for any 'play ...' request.",
             obj(("query",), query={"type": "string", "maxLength": 120}), hands.play_youtube, effect="act"),
        Tool("media", "Media keys for whatever player is running: pause, play, next, previous, mute, volume_up, "
             "volume_down (times 1-10, each step is 2%). The result says what is playing now.",
             obj(("key",), key={"type": "string", "enum": sorted([*MEDIA_KEYS, "pause", "play"])},
                 times={"type": "integer", "minimum": 1, "maximum": 10}), hands.media_key, effect="act"),
        Tool("timer", "Timers and reminders, said out loud when due. action set: kind timer or reminder, with either "
             "seconds ('five minutes' = 300) or at, a clock time ('3:30 pm', 'noon'), and label for what to remind "
             "about. action list: what is set. action cancel: label for one of them, or kind (all: true for every "
             "one of that kind). Up to 7 days ahead.",
             obj(("action",), action={"type": "string", "enum": ["set", "list", "cancel"]},
                 kind={"type": "string", "enum": ["timer", "reminder", "all"]},
                 seconds={"type": "integer", "minimum": 1, "maximum": 604800}, at={"type": "string", "maxLength": 20},
                 label={"type": "string", "maxLength": 80}, all={"type": "boolean"}), reflex.timer_action, effect="act"),
        Tool("focus", "A focus session (pomodoro): start with minutes (default 25) sets a timer and minimizes chat and "
             "game apps, never closes them; stop ends it.",
             obj(("action",), action={"type": "string", "enum": ["start", "stop"]},
                 minutes={"type": "integer", "minimum": 1, "maximum": 480}), reflex.focus_action, effect="act"),
        Tool("computer_status", "This computer's battery, CPU, memory and GPU.",
             obj(what={"type": "string", "enum": ["battery", "cpu", "ram", "gpu", "all"]}), reflex.status_action),
        Tool("active_window", "The app and window title in front, and the other open windows. Use it when the user says "
             "'this' or asks what is open.", obj(), hands.active_window, private=True),
        Tool("screen_text", "The text in the window in front, and what is selected in it. Use it when the user means "
             "what is on their screen: 'explain this error', 'summarize this page'.",
             obj(), screen.screen_text, private=True),
        Tool("clipboard_text", "The text the user copied ('explain what I copied'). Never passwords.",
             obj(), screen.clipboard_text, private=True),
        Tool("weather", "Current weather and the forecast, up to 7 days.",
             obj(place=PLACE, days={"type": "integer", "minimum": 1, "maximum": 7}),
             lookup(lambda a: web.weather(a.get("place", ""), a.get("days", 1)))),
        Tool("world_time", "The current time and date in another city.", obj(("place",), place=PLACE),
             lookup(lambda a: web.world_time(a["place"]))),
        Tool("web_search", "Search the web: titles, links and short excerpts. For news, facts, prices, scores and "
             "anything recent.", obj(("query",), query=WORDS),
             lookup(lambda a: {"results": web.search(a["query"])}), untrusted=True, daily_limit=200),
        Tool("browse", "Look something up by clicking through a website while the user watches. Give the goal in the "
             "user's words, and a start url if you know the site. It only reads and navigates; it never sends, buys or "
             "signs in. Slower than web_search: use it when the answer is inside a site.",
             obj(("goal",), goal=WORDS, url=URL), browse, effect="act", outgoing=True, untrusted=True,
             cancellable=True, daily_limit=60),
    ]
