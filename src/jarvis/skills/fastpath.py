"""Understanding simple requests without the model: "pause", "set a timer for ten minutes", "how's my battery".

Whole-utterance matches only. Anything that does not match completely ("what time is it in Tokyo", "remind me to call
Mom tomorrow") goes to the model, so this file can only make things faster, never wrong. English only."""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable


class Quiet(str):
    """An answer to show, not to speak: what you asked for is already on your screen. then: what follows once it is shown,
    unless you have said something else by then."""
    then: Callable[[], None] | None = None


# Polite wrappers ("can you", "could you please", "I want you to") lead any request; "please", "for me" may close it.
_LEAD = (r"^\s*"
         r"(?:(?:can|could|would|will) you\s+(?:please\s+)?|please\s+|i (?:want|need) you to\s+|i'?d like you to\s+|"
         r"go ahead and\s+)?(?:can you tell me\s+|tell me\s+)?")
_TAIL = r"(?:[\s,]+(?:now|right now|please|today|outside|for me|thanks|thank you))*\s*[?.!]*\s*$"
TIME = re.compile(_LEAD + r"(?:what(?:'s| is) the time|what time is it|the time)" + _TAIL, re.I)
DATE = re.compile(_LEAD + r"(?:what(?:'s| is) (?:the date|today's date)|what day is (?:it|today)|"
                          r"what(?:'s| is) today|today's date)" + _TAIL, re.I)
WEATHER = re.compile(_LEAD + r"(?:what(?:'s| is) the weather(?: like)?|how(?:'s| is) the weather|the weather|"
                             r"weather|is it (?:going to|gonna) rain|will it rain)" + _TAIL, re.I)
# A bare "stop" is not here: it stops the assistant itself.
_IT = r"(?:\s+(?:it|this|that|the (?:music|video|song|track|stream)|music|playback))?"
MEDIA = [
    (re.compile(_LEAD + r"(?:pause|stop the (?:music|video|song|stream)|stop playing)" + _IT + _TAIL, re.I), "pause", 1),
    (re.compile(_LEAD + r"(?:resume|unpause|continue playing|keep playing|play)" + _IT + r"(?:\s+again)?" + _TAIL, re.I),
     "play", 1),
    (re.compile(_LEAD + r"(?:next|skip)(?:\s+(?:song|track|video))?" + _IT + _TAIL, re.I), "next", 1),
    (re.compile(_LEAD + r"(?:previous|last|go back)(?:\s+(?:song|track|video))?" + _TAIL, re.I), "previous", 1),
    (re.compile(_LEAD + r"(?:un)?mute" + _IT + _TAIL, re.I), "mute", 1),
    (re.compile(_LEAD + r"(?:volume up|louder|turn (?:it|the volume) up)" + _TAIL, re.I), "volume_up", 5),
    (re.compile(_LEAD + r"(?:volume down|quieter|softer|turn (?:it|the volume) down)" + _TAIL, re.I), "volume_down", 5),
]


# "play <words>" plays the top YouTube result. Only plain requests: another service, a game, or a bare "play it" (the
# media key above) go elsewhere.
PLAY = re.compile(_LEAD + r"(?:please\s+)?play[\s,]+(?:me\s+)?(?:some\s+)?(?P<q>[^?!]{2,100}?)"
                  r"(?:\s+on\s+youtube)?(?:\s+(?:on|from)\s+(?:my|the)\s+(?:laptop|computer|pc))?" + _TAIL, re.I)
NOT_PLAY = re.compile(r"\b(spotify|apple music|netflix|prime|hulu|disney|twitch|soundcloud|pandora|game|games|chess|"
                      r"cards|poker|with|for me later|tomorrow)\b|\bon\s+(my|the)\s+(phone|tv|speaker)", re.I)


def strip_name(text: str, name: str) -> str:
    """The request without "hey <name>," in front."""
    return re.sub(rf"^\s*(?:(?:hey|hi|ok|okay)\b[\s,]*)?(?:{re.escape(name)}\b[\s,.!]*)?", "", text, flags=re.I)


def play_query(text: str) -> str | None:
    """The search words of a whole-utterance "play ..." request, else None."""
    if media_command(text) is not None:                   # "play", "play it", "play again": the media key
        return None
    m = PLAY.match(text)
    if not m or NOT_PLAY.search(text):
        return None
    q = m.group("q").strip(" .,")
    return q if len(q) >= 2 and q.lower() not in ("it", "this", "that", "music", "something") else None


def play_reply(out: dict) -> str:
    """A short spoken line from hands.Hands.play_youtube's receipt."""
    if not out.get("ok"):
        return f"I couldn't play that: {out.get('error', 'no answer')}."
    video = out.get("video") or "it"
    if out.get("playing"):
        return f"Playing {video}."
    return f"I opened {video} on YouTube, but I can't see it playing yet."


def media_command(text: str) -> tuple[str, int] | None:
    """(media key, presses) for a whole-utterance media command, else None."""
    for pattern, key, times in MEDIA:
        if pattern.match(text):
            return key, times
    return None


def media_reply(key: str, out: dict) -> str:
    """A short spoken line from the media action's receipt (hands.Hands.media_key)."""
    if not out.get("ok"):
        return f"I couldn't do that: {out.get('error', 'no answer')}."
    msg, state, now = out.get("message", ""), out.get("state", ""), out.get("now", "")
    if msg == "nothing is playing" or msg.startswith("already playing"):
        return msg[0].upper() + msg[1:] + "."
    if key.startswith("volume"):
        return "Louder." if key == "volume_up" else "Quieter."
    if key == "mute":
        return "Mute toggled."
    if not out.get("verified"):
        return "I pressed it, but I can't see the player change."
    if key in ("next", "previous") and now:
        return f"Now {state}: {now}."
    return {"paused": "Paused.", "playing": "Playing."}.get(state, f"Done, it's {state}.")


# --- timers and reminders ------------------------------------------------------------------------------------
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
          "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
          "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "couple": 2, "few": 3}
_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60,
          "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}
_NUM = r"(?:\d+(?:\.\d+)?|(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[\s-]+)?(?:" + \
       "|".join(sorted((w for w in _WORDS if w not in ("couple", "few")), key=len, reverse=True)) + r")|a couple of|a few)"
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|[smh])"
_PART = re.compile(r"(?P<n>" + _NUM + r")(?P<half>\s+and\s+a\s+half)?\s*-?\s*(?P<u>" + _UNIT + r")\b(?P<half2>\s+and\s+a\s+half)?")


def _number(s: str) -> float | None:
    s = s.strip().lower().replace("-", " ")
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    s = re.sub(r"^a\s+(couple|few)(\s+of)?$", r"\1", s)
    total = 0
    for w in s.split():
        if w not in _WORDS:
            return None
        total += _WORDS[w]
    return float(total) if total else None


def parse_duration(text: str) -> float | None:
    """Seconds in "10 minutes", "an hour and a half", "1 hour 30 minutes", "half an hour", "90 seconds", "5 and a
    half minutes"; None unless the whole text is a duration."""
    t = text.strip().lower().rstrip(".!?")
    if re.fullmatch(r"(?:a\s+)?half\s+(?:an\s+)?hour", t):
        return 1800.0
    pos, total = 0, 0.0
    for m in _PART.finditer(t):
        if t[pos:m.start()].strip(" ,") not in ("", "and"):
            return None
        n = _number(m.group("n"))
        if n is None:
            return None
        unit = _UNITS[m.group("u")]
        total += n * unit + (unit / 2 if (m.group("half") or m.group("half2")) else 0)
        pos = m.end()
    return total if total > 0 and t[pos:].strip() == "" else None


_AT = re.compile(r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap]\.?\s?m\.?)?|(?P<noon>noon|midday|midnight)", re.I)


def seconds_until(at: str, now: dt.datetime) -> float | None:
    """Seconds from now to the next "3", "3:30 pm", "15:00", "noon" (within a day)."""
    m = _AT.fullmatch(at.strip())
    if not m:
        return None
    if m.group("noon"):
        h, mi, ap = (0 if m.group("noon").lower() == "midnight" else 12), 0, None
    else:
        h, mi, ap = int(m.group("h")), int(m.group("m") or 0), (m.group("ap") or "").lower()[:1] or None
    if h > 23 or mi > 59 or (ap and not 1 <= h <= 12):
        return None
    hours = [h % 12 + (12 if ap == "p" else 0)] if ap else ([h] if h > 12 or h == 0 else [h, h + 12])
    best = None
    for hh in hours:
        cand = now.replace(hour=hh % 24, minute=mi, second=0, microsecond=0)
        if cand <= now:
            cand += dt.timedelta(days=1)
        best = cand if best is None or cand < best else best
    secs = best.timestamp() - now.timestamp()             # local wall times: right across a DST change
    return secs if secs >= 1 else None


_LABEL = r"(?:\s+(?:for|called|named|labell?ed|to)\s+(?P<label>[^?!]+?))??"      # lazy: "... for me" is no label
TIMERS = [
    re.compile(_LEAD + r"(?:please\s+)?(?:set|start|make)\s+(?:me\s+)?(?:a|an|the)?\s*(?:timer|countdown)\s+(?:for\s+)?"
               r"(?P<d>[\w\s.,-]+?)" + _LABEL + _TAIL, re.I),
    re.compile(_LEAD + r"(?:please\s+)?(?:set|start)\s+(?:me\s+)?(?:a|an)?\s*(?P<d>[\w\s.,-]+?)\s+timer" + _LABEL + _TAIL, re.I),
    re.compile(_LEAD + r"(?:timer|countdown)\s+(?:for\s+)?(?P<d>[\w\s.,-]+?)" + _LABEL + _TAIL, re.I),
    re.compile(_LEAD + r"(?P<d>[\w\s.,-]+?)\s+timer" + _LABEL + _TAIL, re.I),
]
REMINDERS = [
    re.compile(_LEAD + r"(?:please\s+)?remind me\s+in\s+(?P<d>[\w\s.,-]+?)\s+to\s+(?P<label>[^?!]+?)" + _TAIL, re.I),
    re.compile(_LEAD + r"(?:please\s+)?remind me\s+to\s+(?P<label>[^?!]+?)\s+in\s+(?P<d>[\w\s.,-]+?)" + _TAIL, re.I),
    re.compile(_LEAD + r"in\s+(?P<d>[\w\s.,-]+?),?\s+remind me\s+to\s+(?P<label>[^?!]+?)" + _TAIL, re.I),
    re.compile(_LEAD + r"(?:please\s+)?remind me\s+at\s+(?P<at>[\w:. ]+?)\s+to\s+(?P<label>[^?!]+?)" + _TAIL, re.I),
    re.compile(_LEAD + r"(?:please\s+)?remind me\s+to\s+(?P<label>[^?!]+?)\s+at\s+(?P<at>[\w:. ]+?)" + _TAIL, re.I),
]
# "alarm" is not ours (no alarm clock here): "turn off the alarm" must not cancel every timer
CANCEL = re.compile(_LEAD + r"(?:please\s+)?(?:cancel|stop|delete|clear|remove|turn off)\s+(?P<all>all\s+(?:of\s+)?)?"
                    r"(?:the\s+|my\s+)?(?:timers?\s+and\s+reminders|(?P<k>timers?|reminders?|countdowns?))" + _TAIL, re.I)
QUERY = re.compile(_LEAD + r"(?:how (?:much time|long)(?: is)? (?:left|remaining|is left) on (?:the|my) (?:timer|reminder)s?|"
                   r"(?:what|which|any) (?:timers|reminders)(?: do i have| are (?:set|running|on))?|"
                   r"(?:list|show)(?: me)? (?:my |the |all )?(?:timers|reminders)|do i have any (?:timers|reminders)(?: set)?|"
                   r"(?:what are|check) my (?:timers|reminders))" + _TAIL, re.I)


def timer_request(text: str, now: dt.datetime | None = None) -> tuple[str, float, str] | None:
    """("timer" | "reminder", seconds, label) for a whole-utterance timer or reminder, else None."""
    now = now or dt.datetime.now()
    for kind, patterns in (("reminder", REMINDERS), ("timer", TIMERS)):
        for p in patterns:
            m = p.match(text)
            if not m:
                continue
            g = m.groupdict()
            secs = seconds_until(g["at"], now) if g.get("at") else parse_duration(g.get("d") or "")
            if secs:
                return kind, secs, (g.get("label") or "").strip(" .,")
    return None


def timer_cancel(text: str) -> tuple[str, bool] | None:
    """(kind "timer" / "reminder" / "all", every) to cancel, else None. A singular "cancel the timer" cancels the
    one due soonest; "cancel my timers" / "all" cancels every one of that kind."""
    m = CANCEL.match(text)
    if not m:
        return None
    k = (m.group("k") or "").lower()
    if not k:
        return "all", True
    kind = "reminder" if k.startswith("reminder") else "timer"
    return kind, bool(m.group("all")) or k.endswith("s")


def timer_query(text: str) -> bool:
    return bool(QUERY.match(text))


_SESSION = r"(?:focus (?:session|mode|time|block)|pomodoro|deep work(?: session| mode)?|study (?:session|mode))"
FOCUS_START = [
    re.compile(_LEAD + r"(?:please\s+)?(?:start|begin|set|turn on|enter|go into)\s+(?:a\s+|an\s+|the\s+|my\s+)?"
               r"(?:(?P<d1>[\w\s.,-]+?)\s+)?" + _SESSION + r"(?:\s+(?:for\s+)?(?P<d>[\w\s.,-]+?))??" + _TAIL, re.I),
    re.compile(_LEAD + _SESSION + r"(?:\s+on)?(?:\s+(?:for\s+)?(?P<d>[\w\s.,-]+?))??" + _TAIL, re.I),
    re.compile(_LEAD + r"let'?s\s+focus(?:\s+for\s+(?P<d>[\w\s.,-]+?))??" + _TAIL, re.I),   # not "I need to focus"
]
FOCUS_STOP = re.compile(_LEAD + r"(?:please\s+)?(?:stop|end|cancel|finish|turn off|exit|quit)\s+(?:the\s+|my\s+|this\s+)?"
                        + _SESSION + _TAIL, re.I)


def focus_request(text: str) -> tuple[str, float] | None:
    """("start", seconds) / ("stop", 0) for a whole-utterance focus-session request, else None."""
    if FOCUS_STOP.match(text):
        return "stop", 0.0
    if re.search(r"\b(?:timer|remind\w*|alarm)\b", text, re.I):   # "set a reminder for my pomodoro in 10 min"
        return None
    for p in FOCUS_START:
        m = p.match(text)
        if not m:
            continue
        spoken = next((g for g in (m.groupdict().get("d"), m.groupdict().get("d1")) if g), None)
        if spoken is None:
            return "start", 25 * 60.0
        secs = parse_duration(spoken)
        return ("start", secs) if secs else None             # "start my study session tomorrow": the model's
    return None


_WHAT = r"(?:(?:what(?:'s| is)|check|tell me|show me)\s+(?:my |the )?)?"
STATS = [
    (re.compile(_LEAD + r"(?:" + _WHAT + r"battery(?: level| percentage| life| status)?|how much battery(?: do i have)?"
                r"(?: left)?|am i (?:charging|plugged in)|is (?:it|the laptop|my laptop) (?:charging|plugged in))" + _TAIL,
                re.I), "battery"),
    (re.compile(_LEAD + r"(?:" + _WHAT + r"(?:cpu|processor)(?: usage| load| use)?|how busy is (?:my |the )?(?:cpu|processor))"
                + _TAIL, re.I), "cpu"),
    (re.compile(_LEAD + r"(?:" + _WHAT + r"(?:ram(?: usage)?|memory usage)|how much (?:ram|memory) (?:am i using|is "
                r"(?:used|free|in use)|do i have (?:left|free)))" + _TAIL, re.I), "ram"),
    (re.compile(_LEAD + r"(?:" + _WHAT + r"(?:gpu|graphics card|vram)(?: temp(?:erature)?| usage| load| memory| status)?|"
                r"how hot is (?:my |the )?(?:gpu|graphics card))" + _TAIL, re.I), "gpu"),
    (re.compile(_LEAD + r"(?:" + _WHAT + r"(?:system|computer|laptop|pc) (?:stats|status|health)|how(?:'s| is) (?:my |the )?"
                r"(?:laptop|computer|pc|system) doing)" + _TAIL, re.I), "all"),
]


def stats_query(text: str) -> str | None:
    for pattern, what in STATS:
        if pattern.match(text):
            return what
    return None


# Looser questions about the computer and the clock ("what's the current battery of my laptop"): every word must be one
# of these, so "my battery died, what do I do" or "what time is my meeting" still go to the model.
_ASKING = set("""what what's whats is are the my current currently right now please tell me check show how how's
much of on in this laptop laptop's computer computer's pc level status at it do i am have left hey can you
could give get any there doing""".split())                # no "a": "what is a gpu" is a question for the model
# (name, words that make it this question, extra words allowed, words that make it someone else's question)
VOCAB = [("battery", {"battery", "charge", "charged", "charging", "plugged"},
          {"percentage", "percent", "life", "remaining", "power", "still"}, set()),
         ("time", {"time"}, {"local", "here"}, {"left", "much", "do", "have", "spend", "spent"}),   # "how much time is left"
         ("date", {"date", "day"}, {"today", "today's", "of", "week"}, {"my", "how's", "how"}),     # "how's my day": calendar
         ("cpu", {"cpu", "processor"}, {"usage", "load", "use", "busy"}, set()),
         ("ram", {"ram", "memory"}, {"usage", "use", "used", "free", "using", "much"}, set()),
         ("gpu", {"gpu", "vram", "graphics"}, {"card", "temperature", "temp", "usage", "load", "hot", "memory"}, set())]
# a reading, not a definition: "what is a gpu" / "what is RAM" / "check my memory" go to the model
READING = {"my", "current", "currently", "how", "how's", "laptop", "laptop's", "computer", "computer's", "pc", "left",
           "using", "usage", "used", "level", "status", "right", "now", "still", "much", "hot", "temperature", "temp",
           "busy", "load", "charging", "plugged", "percentage", "percent", "remaining", "free"}
MEMORY_READING = {"using", "usage", "used", "free", "much", "left"}


def vocab_query(text: str) -> str | None:
    """"battery" / "time" / "date" / "cpu" / "ram" / "gpu" when the question uses only words about that, else None."""
    words = re.findall(r"[a-z']+", text.lower().replace("\u2019", "'"))
    if not words or len(words) > 14:
        return None
    for what, need, extra, veto in VOCAB:
        if not any(w in need for w in words) or any(w in veto for w in words):
            continue
        if not all(w in need or w in extra or w in _ASKING for w in words):
            continue
        if what in ("battery", "cpu", "ram", "gpu") and not any(w in READING for w in words if w not in need):
            continue
        if what == "ram" and "ram" not in words and not any(w in MEMORY_READING for w in words):
            continue                                       # "what's in my memory" is not about RAM
        return what
    return None


# A request with several parts ("what's my battery and what time is it? answer briefly"): split, and drop the
# parts that only say how to answer. Used only when every part has a local answer (reflexes.Reflexes.fast).
_SPLIT = re.compile(r"\s*[?.!;]+\s*|,?\s+(?:and|also|plus)\s+(?:also\s+)?(?=(?:what|how|set|start|cancel|stop|"
                    r"remind|check|tell|is|are|do|give|pause|play|turn)\b)", re.I)
# whole style phrases only: "reply to Mom that I'll be late" is a task, never dropped
STYLE = re.compile(r"^(?:please\s+)?(?:(?:answer|reply|respond|say it|keep it|make it|be)\s+(?:(?:in\s+)?(?:a\s+)?"
                   r"(?:really\s+|very\s+|super\s+)?(?:short|brief|briefly|quick|quickly|concise|few words|one sentence|"
                   r"one word|one line)|concise)|briefly|quickly|(?:in\s+)?short|thanks|thank you)$", re.I)


def split_requests(text: str) -> list[str]:
    parts = [p.strip(" ,") for p in _SPLIT.split(text) if p and p.strip(" ,")]
    return [p for p in parts if not STYLE.match(p)]


def answer(text: str, now: dt.datetime | None = None, weather: Callable[[], str] | None = None) -> str | None:
    """The time, the date or the weather at home; None when the model should answer. A failed weather look-up also
    returns None (the model has its own tool for it), so this is never a dead end."""
    now = now or dt.datetime.now()
    if TIME.match(text):
        return f"It's {now.strftime('%I:%M %p').lstrip('0')}."
    if DATE.match(text):
        return f"It's {now.strftime('%A, %B')} {now.day}."
    if weather is not None and WEATHER.match(text):
        try:
            return weather()
        except Exception:  # noqa: BLE001  any failure: let the model answer
            return None
    return None
