"""What you said with the command key -> one command, or nothing. English only. Pure: no Windows, no model. A command is the WHOLE utterance; anything else is a Miss, which does nothing and goes nowhere."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Cmd:
    verb: str                 # what to do: a method of Control with the same name
    arg: str = ""             # what: an app, a window, the words to find
    n: int = 1                # which one, or how many (editing: 0 when you did not say which)
    how: str = ""             # direction, side, unit, style
    to: str = ""              # the new words


@dataclass(frozen=True)
class Miss:
    why: str
    help: bool = True         # would the list of commands help? Not when it was understood and refused


ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                   "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
ORDINALS = {w: i for i, w in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth".split(), 1)}
_NUM = (r"(?:\d{1,3}|(?:" + "|".join(TENS) + r")(?:[ -](?:" + "|".join(list(ONES)[1:10]) + r"))?|"
        + "|".join(sorted(ONES, key=len, reverse=True)) + r")")
_HEARD = {"to": 2, "too": 2, "for": 4}                     # whisper writes "scroll down two" as "scroll down too"
MAX_STEPS = 5                 # "next tab, then scroll down, then ...": more than this is a task, not a command
_COUNT = "(?:" + _NUM + "|" + "|".join(_HEARD) + ")"       # only where a number follows a verb, never on its own
_ORD = r"(?:" + "|".join(ORDINALS) + r"|\d{1,2}(?:st|nd|rd|th))"
_THIS = r"(?:(?:this|that|the|my|the current|it)(?: (?:window|app|one))?|window)"

EXAMPLES = ("switch to Code", "open Calculator", "show numbers", "choose 12", "scroll down", "next tab",
            "find training loss", "select previous sentence", "replace loss with accuracy", "delete this line",
            "undo that", "click Sign up", "where is the search box", "show me how to change the font", "new tab", "search for cheap flights",
            "move this window left", "go back")
CODE_EXAMPLES = ("go to line 40", "next error", "open file control.py", "go to function load", "rename this to batch size",
                 "comment this", "show terminal", "save")

LITERAL = re.compile(r"^(?:please )?(?:type|dictate|write)\b\s*(?P<x>.+)$", re.I)
# a correction starts a new instruction. In "find ..." the words are yours, so only a spoken pause (whisper's
# punctuation) counts there
FIX = r"(?:actually|no wait|wait no|i mean|i meant|scratch that|sorry|no)"
FIX_LOOSE = re.compile(r"[\s,.;!?-]+" + FIX.replace("|no)", ")") + r"\b[\s,.:;-]*|[,.;!?-]\s*no\b[\s,.:;-]+", re.I)
FIX_PAUSED = re.compile(r"[,.;!?-]\s*" + FIX + r"\b[\s,.:;-]*", re.I)
WORDY = re.compile(r"^(?:find|select|highlight|replace|change|delete|rename)\b", re.I)
NOT = re.compile(r"\b(?:don'?t|do not|never|not)\b", re.I)
FILLER = re.compile(r"^(?:(?:um+|uh+|okay|ok|so|now|hey|jarvis|please|just|then|actually|"
                    r"(?:can|could|would|will) you(?: please)?)\b[\s,.]*)+", re.I)
TAIL = re.compile(r"(?:[\s,]+(?:please|thanks|thank you|instead|for me|now))+$", re.I)
SPLIT = re.compile(r"\b(everything|all)[.,] (after|before)\b", re.I)      # whisper: "Select everything. After the ..."
TWICE = re.compile(r" twice$", re.I)
NEXT_STEP = re.compile(r"[,.;]?\s+(?:and then|then|and)\s+|\s*[,.;]\s+", re.I)
SCHOOL = re.compile(r"^school(?:ed)?(?= (?:up|down)\b)", re.I)          # whisper writes "scroll down" as "school down"
GIVE_UP = re.compile(r"^(?:stop|cancel|wait|never ?mind|nothing|forget it|escape)$", re.I)


def number(s: str) -> int | None:
    s = s.lower().replace("-", " ").strip()
    if m := re.fullmatch(r"(\d+)(?:st|nd|rd|th)?", s):
        return int(m.group(1))
    if s in ORDINALS:
        return ORDINALS[s]
    if s in _HEARD:
        return _HEARD[s]
    parts = s.split()
    if len(parts) == 2 and parts[0] in TENS and 1 <= ONES.get(parts[1], 0) <= 9:
        return TENS[parts[0]] + ONES[parts[1]]
    return ONES.get(s, TENS.get(s)) if len(parts) == 1 else None


def _rx(p: str) -> re.Pattern:
    return re.compile("^(?:" + p.replace("BIG", r"(?:\d[\d,]{0,6}|" + _NUM + ")").replace("UNIT", _UNIT).replace("NUM", _NUM).replace("COUNT", _COUNT).replace("ORD", _ORD).replace("THIS", _THIS) + ")$", re.I)


def _big(s: str) -> int:
    return number(s.replace(",", "")) or 1


def _count(m, default: int = 1) -> int:
    return number(m["n"]) if m["n"] else default


_UNIT = r"(?:word|sentence|line|paragraph|function|method)"
_SEL = r"(?:this|that|it|the selection|(?:the |this |that )?selected text)"
_STYLES = {"uppercase": "upper", "upper case": "upper", "all caps": "upper", "lowercase": "lower", "lower case": "lower",
           "title case": "title", "snake case": "snake", "camel case": "camel", "pascal case": "pascal", "kebab case": "kebab"}
_STYLE = "(?P<s>" + "|".join(_STYLES) + ")"


def _view(word: str) -> Cmd:
    """A part of VS Code; elsewhere the same word may be an app ("open terminal")."""
    return Cmd("view", word, how={"side bar": "sidebar", "source control": "git", "files": "explorer"}.get(word, word))


def _which(m, h: str = "h") -> str:
    return {"last": "previous", "previous": "previous", "next": "next"}.get((m[h] or "").lower(), "this")


def _edit(m, by: str = "") -> Cmd:
    """replace / delete [the second | every] <words>"""
    which = (m["n"] or "").lower()
    return Cmd("edit", m["x"], -1 if which in ("every", "all", "each") else number(which) if which else 0, to=by)


_KIND = r"(?P<k>button|link|tab|menu|menu item|box|text box|field|check ?box|option|list|icon)"
_MODS = {"control": "ctrl", "ctrl": "ctrl", "shift": "shift", "alt": "alt", "option": "alt"}
_CHORD = r"(?P<m>(?:(?:" + "|".join(_MODS) + r")(?:[ +-]+| and ))*)(?P<x>[a-z0-9]|f\d{1,2}|escape|esc|tab|up|down|left|right|home|" \
         r"end|page up|page down|space|plus|minus|slash|zero|enter|return|delete|backspace|windows)(?: key)?"
_PAGE = {"back": "page back", "forward": "page forward"}


def _chord(m) -> Cmd | Miss:
    """The keys, spelled one way: "ctrl+shift+p". Which of them may be pressed is up to Control."""
    mods = {_MODS[w] for w in re.findall(r"[a-z]+", (m["m"] or "").lower()) if w in _MODS}
    key = {"esc": "escape", "return": "enter"}.get(m["x"].lower(), m["x"].lower())
    return Cmd("key", how="+".join([w for w in ("ctrl", "shift", "alt") if w in mods] + [key]))


_SIDE = r"(?:the )?(?P<side>left|right)(?: (?:half|side))?(?: of (?:the|my) screen)?"
# Order matters: the specific reading of "go to ..." and "select ..." comes before the general one.
RULES = [(_rx(p), make) for p, make in [
    # changing text. The words are yours, so these come first
    (r"(?:replace|change) " + _SEL + r" (?:with|to|by) (?P<y>.+)", lambda m: Cmd("edit", n=0, to=m["y"])),
    (r"(?:replace|change) (?:(?:the )?(?P<n>ORD|every|all|each) )?(?:the )?(?P<x>.+?) (?:with|to|by) (?P<y>.+)",
     lambda m: _edit(m, m["y"])),
    (r"(?:delete|remove) " + _SEL, lambda m: Cmd("edit", n=0)),
    (r"delete (?:everything|all(?: of (?:it|this|that))?)", lambda m: Miss("Select what should go first, then say \u201cdelete that\u201d.")),
    (r"(?:delete|remove) (?:(?:the )?(?P<h>this|that|current|previous|last|next) |the )?(?P<u>UNIT)",
     lambda m: Cmd("edit", n=0, how=_which(m) + " " + m["u"].lower())),
    (r"(?:delete|remove) (?:this|that|these|those) .+", lambda m: Miss("I delete only text. For anything else use your own hands.")),
    (r"delete (?:(?:the )?(?P<n>ORD|every|all|each) )?(?:the (?:word|words) )?(?P<x>.+)", _edit),
    (r"(?:make|turn) " + _SEL + r" (?:into |to )?" + _STYLE + "|" + _STYLE.replace("<s>", "<t>") + r"(?: (?:this|that|it))",
     lambda m: Cmd("style", how=_STYLES[(m["s"] or m["t"]).lower()])),
    (r"capitali[sz]e(?: " + _SEL + ")?", lambda m: Cmd("style", how="capital")),
    (r"undo(?: (?:that|it|this))?|take (?:that|it) back", lambda m: Cmd("undo")),
    # the editor
    (r"(?:go to |jump to |select )?lines (?P<n>BIG)(?: (?:to|through|until|and) | ?- ?)(?P<b>BIG)",
     lambda m: Cmd("line", n=_big(m["n"]), how=str(_big(m["b"])))),
    (r"(?:go to |jump to )?line (?:number )?(?P<n>BIG)", lambda m: Cmd("line", n=_big(m["n"]))),
    (r"(?:go to |jump to |show )?(?:the )?(?P<h>next|previous|last|first) (?:error|problem|warning)",
     lambda m: Cmd("problem", how=_which(m))),
    (r"(?:what(?:'s| is) (?:the (?:error|problem)|wrong)(?: here)?|(?:read|show)(?: me)? (?:the |this )?(?:error|problem))",
     lambda m: Cmd("problem", how="this")),
    (r"(?:open|go to|show)(?: the)? file (?P<x>.+)|(?:open|go to) (?P<y>[\w .-]+(?:\.| dot )(?:py|js|mjs|ts|tsx|jsx|md|json|"
     r"html|css|txt|toml|yaml|yml|ps1|sh|ipynb|csv|sql|java|c|cpp|h|rs|go))", lambda m: Cmd("file", m["x"] or m["y"])),
    (r"(?:open|go to|jump to|show|find)(?: the)? (?:function|method|class|symbol) (?P<x>.+)", lambda m: Cmd("symbol", m["x"])),
    (r"rename (?:this|that|it|the (?:variable|function|symbol|class))(?: \w+)? (?:to|as) (?P<x>.+)", lambda m: Cmd("rename", m["x"])),
    (r"(?:un)?comment(?: (?:out )?(?:this|that|it|the selection)(?: line)?| out)?|toggle(?: the)? comment", lambda m: Cmd("comment")),
    (r"save(?: (?:this|it|the file|this file))?", lambda m: Cmd("save")),
    (r"(?:show|open|toggle|hide|go to|focus)(?: on)?(?: the)? (?P<v>terminal|explorer|files|search|problems|source control|git|side ?bar|"
     r"panel|editor)|(?P<w>split)(?: the)? editor", lambda m: _view((m["v"] or m["w"]).lower())),
    # the browser, and keys
    (r"(?:open )?(?:a )?new tab", lambda m: Cmd("key", how="new tab")),
    (r"close (?:this |the )?tab", lambda m: Cmd("key", how="close tab")),
    (r"(?:reopen|restore|bring back) (?:the |that |my )?(?:(?:closed|last) )?tab", lambda m: Cmd("key", how="reopen tab")),
    (r"(?:reload|refresh)(?: (?:the |this )?page)?", lambda m: Cmd("key", how="reload")),
    (r"(?:go )?(?P<d>back|forward) (?:a|one) page|page (?P<e>back|forward)|(?:the )?(?P<f>previous) page",
     lambda m: Cmd("key", how=_PAGE.get((m["d"] or m["e"] or "back").lower()))),
    (r"zoom (?P<d>in|out)|(?P<e>reset)(?: the)? zoom", lambda m: Cmd("key", how="zoom " + (m["d"] or m["e"]).lower())),
    (r"(?:go to )?(?:the )?address bar", lambda m: Cmd("key", how="address bar")),
    (r"(?P<v>copy|cut|paste)(?: (?:that|this|it|here))?", lambda m: Cmd("key", how=m["v"].lower())),
    (r"redo(?: that)?", lambda m: Cmd("key", how="redo")),
    (r"(?:open|go to|visit) (?P<x>(?:https?://)?(?:[\w-]+(?:\.| dot ))+(?:com|org|net|edu|gov|io|ai|dev|app|co|me|tv|us|uk|in)"
     r"(?:/\S*)?)", lambda m: Cmd("web", m["x"].lower().replace(" dot ", "."))),
    (r"(?:search|google)(?: (?:the web|google|online))?(?: for)? (?P<x>.+)", lambda m: Cmd("web", m["x"], how="search")),
    (r"(?:press|hit|tap) " + _CHORD, _chord),
    (r"(?:show me|teach me|guide me on|help me see) how (?:to|i|you)(?: can)? (?P<x>.+?)(?P<h> (?:in here|here|in this (?:app|window|program)|on (?:this|my|the) screen))?"
     r"|(?:walk|guide) me through (?P<y>.+?)(?P<i> (?:in here|here|in this (?:app|window|program)|on (?:this|my|the) screen))?",
     lambda m: Cmd("guide", m["x"] or m["y"], how="here" if m["h"] or m["i"] else "")),
    (r"(?:next|go to the next) step|(?:i did that|did it|done)", lambda m: Cmd("guide", how="next")),
    (r"(?:where(?:'s| is)|show me(?: where)?|point (?:to|at)|highlight) (?:the )?(?P<x>.+?)(?: " + _KIND + r")(?: is)?",
     lambda m: Cmd("where", m["x"], how=m["k"].lower())),
    (r"where(?:'s| is) (?:the )?(?P<x>.+)|show me where (?:the )?(?P<y>.+?) is|point (?:to|at) (?:the )?(?P<z>.+)",
     lambda m: Cmd("where", m["x"] or m["y"] or m["z"])),
    (r"(?:help|what can i say(?: here)?|show (?:me )?(?:the )?commands)", lambda m: Cmd("help")),
    (r"(?:show|display|give me) (?:the )?(?:numbers|labels|hints)|(?:label|number) (?:everything|the buttons)",
     lambda m: Cmd("numbers", how="show")),
    (r"(?:hide|clear|remove) (?:the )?(?:numbers|labels|hints)", lambda m: Cmd("numbers", how="hide")),
    (r"(?:(?:do|say) (?:that|it) again|again|once more|repeat(?: that| it)?)(?: (?P<n>NUM) times)?",
     lambda m: Cmd("again", n=_count(m))),
    (r"(?:choose|pick|click|press|tap|select|hit|open|use|take)(?: on)?(?: the)?(?: number| option)? (?P<n>COUNT)",
     lambda m: Cmd("pick", n=number(m["n"]))),
    (r"(?:choose|pick|click|press|tap|select|take) the (?P<n>ORD)(?: one| option)?",
     lambda m: Cmd("pick", n=number(m["n"]))),
    (r"(?:number |option )?(?P<n>NUM)", lambda m: Cmd("pick", n=number(m["n"]))),
    (r"(?:click|press|tap|hit|choose|pick)(?: on)?(?: the)? (?P<x>.+?)(?: " + _KIND + ")?",
     lambda m: Cmd("press", m["x"], how=(m["k"] or "").lower())),
    (r"(?:go to |switch to )?(?:the )?(?P<d>next|previous|last) tab(?: (?P<n>NUM) times)?",
     lambda m: Cmd("tab", n=_count(m), how="next" if m["d"].lower() == "next" else "previous")),
    (r"(?:(?:scroll|page|go|jump)(?: (?:back|all the way))?(?: to)? (?:the )?|scroll (?:up|down) to (?:the )?)"
     r"(?P<d>top|bottom|end|beginning|start)(?: of (?:the |this )?(?:page|file|document))?",
     lambda m: Cmd("scroll", how="top" if m["d"].lower() in ("top", "beginning", "start") else "bottom")),
    (r"(?:scroll|page) (?P<d>up|down)(?: (?:(?P<n>COUNT)(?: (?:times|pages?|screens?))?|a (?P<amt>little|bit|page|lot)))?",
     lambda m: Cmd("scroll", n=3 if (m["amt"] or "").lower() == "lot" else _count(m),
                   how=m["d"].lower() + (" a little" if (m["amt"] or "").lower() in ("little", "bit") else ""))),
    (r"(?:move|put|snap|send) THIS (?:over )?(?:to )?" + _SIDE, lambda m: Cmd("move", how=m["side"].lower())),
    (r"(?:move|put|send) THIS (?:over )?(?:to|on) (?:the |my )?(?:other|next|second) (?:monitor|screen|display)",
     lambda m: Cmd("move", how="display", n=0)),
    (r"(?:move|put|send) THIS (?:over )?(?:to|on) (?:monitor|screen|display) (?P<n>NUM)",
     lambda m: Cmd("move", how="display", n=number(m["n"]))),
    (r"(?P<v>minimi[sz]e|maximi[sz]e|restore)(?: THIS)?",
     lambda m: Cmd("size", how=m["v"].lower().replace("ise", "ize"))),
    (r"(?:find|go to|jump to)(?: the)? (?:next|next one|next match)", lambda m: Cmd("find", how="next")),
    (r"(?:find|go to)(?: the)? (?:previous|last)(?: one| match)?", lambda m: Cmd("find", how="previous")),
    (r"(?:select|highlight) (?:the )?ORD (?:UNIT)",
     lambda m: Miss("I can only select this, the next or the previous one, like \u201cselect next sentence\u201d.")),
    (r"(?:find|select|highlight) (?:the )?(?P<n>ORD) (?:(?:occurrence|instance|mention) of )?(?P<x>.+)",
     lambda m: Cmd("find", m["x"], number(m["n"]))),
    (r"(?:select|highlight) (?:everything|all(?: the)?(?: text)?) (?P<h>after|before) (?:the )?"
     r"(?:(?P<n>ORD) )?(?:(?:occurrence|instance|mention) of )?(?P<x>.+)",
     lambda m: Cmd("select", m["x"], _count(m), m["h"].lower())),
    (r"(?:select|highlight) (?:(?:the )?(?P<h>this|that|current|previous|last|next) |the )?"
     r"(?P<u>UNIT)", lambda m: Cmd("select", how=_which(m) + " " + m["u"].lower().replace("method", "function"))),
    (r"(?:select|highlight) (?:all|everything)", lambda m: Cmd("select", how="all")),
    (r"(?:find|highlight|select)(?: the (?:word|words|text|phrase))? (?P<x>.+)", lambda m: Cmd("find", m["x"])),
    (r"(?:go|switch|jump) back|(?:go to |switch to )?(?:the )?(?:previous|last|other) window",
     lambda m: Cmd("switch", how="back")),
    (r"(?:open|launch|start) (?:a |another )?new (?P<x>.+?)(?: window)?", lambda m: Cmd("open", m["x"], how="new")),
    (r"(?:open|launch|start)(?: up)? (?P<x>.+)", lambda m: Cmd("open", m["x"])),
    (r"(?:switch|go|jump|change|swap)(?: back)?(?: over)? to (?P<x>.+)|(?:focus(?: on)?|bring up) (?P<y>.+)",
     lambda m: Cmd("switch", m["x"] or m["y"])),
]]
_ARTICLES = re.compile(r"^(?:the|my|a|an) |(?: (?:app|application|window|program))+$", re.I)


def _match(text: str) -> Cmd | Miss | None:
    for rx, make in RULES:
        if m := rx.match(text):
            c = make(m)
            if isinstance(c, Cmd) and c.verb in ("open", "switch") and c.arg:
                c = Cmd(c.verb, _ARTICLES.sub("", c.arg).strip(), c.n, c.how)
            return c
    return None


# --- said in your own words --------------------------------------------------------------------------------
# "Could you maybe scroll a little further down on this page so I can read the rest": words that carry nothing are taken
# out, and what is left must be one of these, whole. Only for what does no harm and is easily taken back. Any word it does
# not know means no. After the wake word a match here keeps the sentence from the model, so what is moved or sent has to be
# named: "move up so we can meet earlier" and "send the document to the left" are not about scrolling or windows.
_PAGE = r"(?:page|screen|website|site|web ?page|document|article|file|list|chat)"
_WHY = re.compile(r"\s+(?:so (?:that )?(?:i|we) can|(?:for me )?to) (?:see|read|look at)(?: (?!(?:and|then|or|but)\b)[\w']+){1,5}[\s.!?]*$", re.I)
_EMPTY = re.compile(r"\b(?:please|kindly|alright|yeah|well|um+|uh+|like|maybe|perhaps|just|now|then|here|there|okay|ok|hey|jarvis|thanks|thank you|again|actually|"
                    r"(?:(?:would|do) )?you mind|^mind|(?:can|could|would|will) you|(?:can|could) we|go ahead and|try to|help me(?: to)?|let'?s|let me|let us|"
                    r"i(?:'d| would) (?:like|love|want)(?: you)?(?: to)?|i (?:want|need|wanna)(?: you)?(?: to)?|i(?:'m| am) trying to|for me|"
                    r"(?:on|in|of|through|within) (?:the|this|my) (?:" + _PAGE + r"|window|browser)|a|the|this|my|more|further|some|"
                    r"somewhat|bit by bit|quickly|slowly|real quick|quick|all the way)\b", re.I)
_LITTLE, _LOT = r"(?:(?:tiny |little )?bit|little|slightly|touch|tad|smidge|half page)", r"(?:lot|way|much|far|bunch|ton)"
_COUNT = r"(?:NUM|couple(?: of)?|few|another)"
_AMT = rf"{_LITTLE}|{_LOT}|{_COUNT}(?: (?:times?|pages?|screens?))?"
_SCROLL = rf"(?:(?:keep|continue|start) (?:on )?)?scroll(?:ing)?(?: {_PAGE})?"
_GO = r"(?:go(?:ing)?|move|moving|jump)"
_DOWN, _UP = r"(?:down(?:wards?)?|lower)", r"(?:up(?:wards?)?|higher)"


def _far(m, way: str) -> Cmd:
    said = m.groupdict()
    amount = (said.get("x") or said.get("y") or "").lower()
    if re.fullmatch(_LITTLE, amount):
        return Cmd("scroll", how=way + " a little")
    if re.fullmatch(_LOT, amount) or amount.startswith(("few", "couple")):
        return Cmd("scroll", n=2 if amount.startswith("couple") else 3, how=way)
    return Cmd("scroll", n=number(re.sub(r" (?:time|page|screen)s?$", "", amount)) or 1 if amount else 1, how=way)


def _ways(rx: str, how: str) -> list:
    """Scrolling, said with "scroll", or with "go" and how far on the page."""
    make = lambda m: _far(m, how)  # noqa: E731
    return [(rf"{_SCROLL}(?: back)?(?: (?P<x>{_AMT}))? {rx}(?: (?P<y>{_AMT})| {_PAGE})?", make),
            (rf"{_GO}(?: back)? {rx} (?:(?P<y>{_LITTLE}|{_COUNT} (?:pages?|screens?))|page)", make)]


def _end(m) -> Cmd:
    return Cmd("scroll", how="top" if m["d"].lower() in ("top", "beginning", "start") else "bottom")


LOOSE = [(_rx(p), make) for p, make in [
    *_ways(_DOWN, "down"), *_ways(_UP, "up"),
    (_SCROLL + r"(?: back)?(?: (?:up|down))?(?: right)?(?: to)? (?:very )?(?P<d>top|bottom|end|beginning|start)", _end),
    (rf"(?:{_GO}|(?:take|bring|get) me)(?: back)?(?: (?:up|down))? to (?:very )?(?P<d>top|bottom)", _end),
    (r"(?:(?:go|switch|move|change|jump|take me|bring me|flip)(?: back| over)?(?: to)? )?(?P<d>next|previous|last|other) (?:browser )?tab(?: over)?",
     lambda m: Cmd("tab", how="next" if m["d"].lower() in ("next", "other") else "previous")),
    (r"(?:go|switch|move|jump)(?: over)? (?:to tab (?:on|to)|(?:one|1) tab (?:to|on)) (?:the )?(?P<d>left|right)",
     lambda m: Cmd("tab", how="next" if m["d"].lower() == "right" else "previous")),
    (r"(?:(?:open|start|give me|make|create|pull|can i (?:get|have))(?: up)? )?(?:new|another|fresh|blank|empty)(?: (?:new|blank|empty))? (?:browser )?tab",
     lambda m: Cmd("key", how="new tab")),
    (r"(?:go|take me|bring me|get)(?: back)? to previous page|(?:go|take me) back (?:(?:one|1) )?page", lambda m: Cmd("key", how="page back")),
    (r"(?:reload|refresh)(?: (?:it|page|website|site|web ?page))?", lambda m: Cmd("key", how="reload")),
    (r"zoom(?: it)?(?: " + _LITTLE + r")? (?P<d>in|out)(?: " + _LITTLE + r")?|make (?:it|page|text|everything|letters|font)(?: " + _LITTLE + r")? (?P<e>bigger|larger|smaller)",
     lambda m: Cmd("key", how="zoom " + ((m["d"] or "").lower() or ("out" if m["e"].lower() == "smaller" else "in")))),
    (r"(?:show|give|display|put)(?: me)? (?:(?:up|on) )?(?:numbers|labels)(?: (?:on|over|for|next to) (?:everything|buttons|links|all buttons))?",
     lambda m: Cmd("numbers", how="show")),
    (r"make (?:(?:it|window|app) )?(?:full ?screen|as big as possible|fill(?: whole)? screen)|full ?screen(?: (?:window|app))?|maximi[sz]e(?: (?:it|window|app))?",
     lambda m: Cmd("size", how="maximize")),
    (r"hide (?:window|app)|minimi[sz]e (?:it|window|app)", lambda m: Cmd("size", how="minimize")),
    (r"(?:(?:move|put|place|send) (?:window|app)|snap(?: (?:it|window|app))?) (?:over )?(?:to |on |onto )?(?P<side>left|right)(?: (?:hand )?(?:side|half))?",
     lambda m: Cmd("move", how=m["side"].lower())),
]]


def _in_your_words(text: str) -> Cmd | None:
    left = " ".join(re.sub(r"[,.;:!?-]", " ", _EMPTY.sub(" ", _WHY.sub("", text))).split())
    return next((make(m) for rx, make in LOOSE if (m := rx.match(left))), None) if left else None


def _tidy(text: str) -> str:
    text = " ".join(text.replace("\u2019", "'").split()).strip(" ,.!?;:-")
    text = SPLIT.sub(r"\1 \2", TWICE.sub(" 2 times", text))
    return SCHOOL.sub("scroll", TAIL.sub("", FILLER.sub("", text)).strip(" ,.!?;:-"))


def parse(text: str) -> Cmd | Miss:
    """One command for the whole utterance. The last instruction wins ("open Chrome, actually Firefox"); an
    unresolved "don't" or a trailing "wait" means nothing happens."""
    said = _tidy(text)
    if not said:
        return Miss("I didn't catch anything.")
    if LITERAL.match(said):
        return Miss("I don't type what you dictate. Windows does: press Win+H.", help=False)
    parts = [_tidy(p) for p in (FIX_PAUSED if WORDY.match(said) else FIX_LOOSE).split(said)]
    parts = [p for p in parts if p]
    if not parts:
        return Miss("I didn't catch a command.")
    last = parts[-1]
    # "don't open Chrome. Open Firefox": whole sentences you took back are dropped, the last one left counts
    if len(parts) > 1 or NOT.search(last):
        clauses = [c for c in (_tidy(c) for c in re.split(r"[.;!?]\s+|,\s+(?:but )?", last)) if c]
        keep = [c for c in clauses if not NOT.search(c)]
        if len(clauses) > 1 and keep and keep[-1] == clauses[-1]:
            last = keep[-1]
    if GIVE_UP.match(last) or re.search(r"[,.;!?-]\s*(?:wait|stop|cancel|never ?mind)$", last, re.I):
        return Cmd("stop")
    if not WORDY.match(last) and NOT.search(last):
        return Miss("I heard a \u201cdon't\u201d, so I did nothing.", help=False)
    c = _match(last)
    if (c is None or isinstance(c, Cmd) and c.verb in ("switch", "open", "press")) and (own := _in_your_words(last)):
        return own                                         # "go to the next tab over", which reads like an app's name
    if c is not None:
        return c
    # "open Chrome, actually Firefox": only a new object, so the verb before it still counts
    if len(parts) > 1 and isinstance(before := _match(parts[-2]), Cmd) and before.verb in ("open", "switch", "find"):
        return Cmd(before.verb, _ARTICLES.sub("", last).strip() if before.verb != "find" else last, 1, "")
    return Miss(f"I don't have a command for \u201c{said[:60]}\u201d.")


def parse_all(text: str) -> list[Cmd] | Miss:
    """One command, or a few in a row ("next tab twice, then find validation"). It is a row only when every part is a
    command by itself; otherwise the "and" was part of your words ("find loss and accuracy") and the whole is read."""
    whole, said = parse(text), _tidy(text)
    if isinstance(whole, Cmd) and whole.verb == "guide":  # "how to copy and paste" is one question
        return [whole]
    parts = [p for p in NEXT_STEP.split(said) if p.strip()]
    # "find copy and paste": words you look for, not a second command. With "then" it is one
    joins = NEXT_STEP.findall(said)
    if len(parts) > 1 and len(joins) == len(parts) - 1 and any(
            j.split()[-1:] == ["and"] and re.fullmatch(r"(?:copy|cut|paste)\W*", b, re.I)
            and isinstance(first := parse(a), Cmd) and first.verb in ("find", "web", "edit")
            for a, j, b in zip(parts, joins, parts[1:], strict=False)):
        return whole if isinstance(whole, Miss) else [whole]
    if len(parts) > 1 and not FIX_LOOSE.search(said) and not LITERAL.match(said):
        steps = [parse(p) if number(_tidy(p)) is None else Miss("a number alone") for p in parts]
        if any(isinstance(s, Cmd) and s.verb == "stop" for s in steps):
            return [Cmd("stop")]
        if all(isinstance(s, Cmd) for s in steps):
            return steps if len(steps) <= MAX_STEPS else Miss(f"That is {len(steps)} steps. I do at most {MAX_STEPS} at once.", help=False)
    return whole if isinstance(whole, Miss) else [whole]
