"""Words in and out. Pure functions, no models and no devices."""
from __future__ import annotations

import difflib
import re

# whisper's stock phrases for breath and noise; never sent on as a request
HALLUCINATIONS = {"", "you", "thank you", "thanks for watching", "bye", "okay", "so", "uh", "um", "hmm"}
LEAD_INS = {"hey", "hi", "ok", "okay"}
WAKE_HEAD_S = 0.12            # measured: the wake fragment starts at 0.00 s, the command at 0.24 s or later

_MD = [(re.compile(r"```.*?```", re.S), " "), (re.compile(r"`([^`]*)`"), r"\1"),
       (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1"), (re.compile(r"https?://\S+"), "the link"),
       (re.compile(r"\s*(?:\[\d+(?:[,-]\s*\d+)*\]|【\d+[^】]*】)"), ""),       # citations [1] 【3】
       (re.compile(r"[*_#>|~]+"), " "), (re.compile(r"^\s*[-•]\s+", re.M), ""),
       (re.compile(r"[\U0001F000-\U0001FAFF☀-➿\uFE0F]"), "")]


def speakable(text: str) -> str:
    """What the mouth says for a reply written for the screen: no Markdown, links or emoji."""
    for pat, rep in _MD:
        text = pat.sub(rep, text)
    text = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2011", "-").replace(";", ",")
    return re.sub(r"\s+", " ", text).strip()


def sentences(text: str, max_len: int = 220) -> list[str]:
    """Split for streaming speech: the first sentence plays while the next is synthesised."""
    out = []
    for part in re.split(r"(?<=[.!?:])\s+|\n+", text):
        part = part.strip()
        while len(part) > max_len:                         # Kokoro degrades on very long inputs
            at = part.rfind(",", 0, max_len)
            at = at if at > 40 else part.rfind(" ", 0, max_len)
            at = at if at > 0 else max_len
            out.append(part[:at + 1].strip())
            part = part[at + 1:].strip()
        if part:
            out.append(part)
    return out


class Chunker:
    """Cuts a streamed reply into speakable pieces as it arrives, so speech starts before the reply ends.
    A piece ends at a sentence end (. ! ? : or a newline, followed by more text); the first piece may also end
    at a clause comma once it is long enough, which gets the first word out sooner."""
    END = re.compile(r"[.!?:](?=\s)|\n")
    CLAUSE = re.compile(r"[,;](?=\s)| [-\u2013\u2014] ")

    def __init__(self, first_min: int = 24, max_len: int = 220):
        self.buf, self.first_min, self.max_len, self.emitted = "", first_min, max_len, 0

    def feed(self, piece: str) -> list[str]:
        self.buf += piece
        out = []
        while True:
            m = self.END.search(self.buf)
            if m is None and self.emitted == 0 and len(self.buf) >= self.first_min:
                m = next((c for c in self.CLAUSE.finditer(self.buf) if c.end() >= self.first_min), None)
            if m is None:
                return out
            out += self._take(m.end())

    def flush(self) -> list[str]:
        return self._take(len(self.buf))

    def _take(self, n: int) -> list[str]:
        head, self.buf = self.buf[:n], self.buf[n:]
        parts = sentences(speakable(head), self.max_len)
        self.emitted += len(parts)
        return parts


TRAILING = re.compile(r"\b(and|or|but|so|because|um+|uh+|the|a|to|of|with|then|like|if)[\s,.]*$", re.I)


def sounds_unfinished(text: str) -> bool:
    """A transcript that stops on a connector or filler ("open YouTube and") was cut mid-thought."""
    return bool(TRAILING.search(text.strip())) or text.rstrip().endswith(",")


# --- the assistant's name, as speech recognition spells it ---------------------------------------------------
def _letters(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())


def sounds_like(word: str, name: str) -> bool:
    """Loose: a cut-off name at the start of a clip ("Harvest", "Davis" or "vis" for "Jarvis")."""
    w = _letters(word)
    return len(w) >= 3 and difflib.SequenceMatcher(None, w, name.lower()).ratio() >= 0.55


def is_name(word: str, name: str) -> bool:
    """Strict: the whole name with a small spelling slip ("Jarvus", "Javid"). Used to decide whether someone called,
    where "Harvest" or "Davis" must not count."""
    w, n = _letters(word), name.lower()
    if len(w) < max(3, len(n) - 1):
        return False
    r = difflib.SequenceMatcher(None, w, n).ratio()
    return r >= 0.75 or (r >= 0.7 and (w[0] == n[0] or {w[0], n[0]} == {"j", "g"}))


CALLS = LEAD_INS | {"hello", "so", "yo", "well", "now", "oh", "um", "uh", "alright", "please", "yes", "no"}


def calls_name(text: str, name: str) -> bool:
    """Is somebody calling, not only naming? "Hey Jarvis", "Jarvis" and "... done. Jarvis, play" are calls; in "having
    named it Jarvis" an ordinary word runs straight into the name."""
    before = ""
    for m in re.finditer(r"[^\W\d_']+|[,.!?;:]", text):
        if is_name(m[0], name) and (not before[:1].isalpha() or before.lower() in CALLS):
            return True
        before = m[0]
    return False


def cut_wake_head(words: list[tuple[float, str]], name: str) -> str:
    """The transcript without the tail of the wake phrase: the first word (after an optional "hey") when it starts
    at the clip's start AND sounds like the name. By sound, not time alone: whisper stamps the first word at 0.00 s
    even when the fragment was not transcribed, so a time rule alone would drop "Play" from "Play lofi"."""
    i = 1 if words and _letters(words[0][1]) in LEAD_INS else 0
    if len(words) > 1 and words[1][0] < WAKE_HEAD_S + 0.3 and is_name(words[1][1], name):
        i = 1                                              # "Hey" misheard as "The", then the name itself
    if i < len(words) and words[i][0] < WAKE_HEAD_S + 0.3 * i and sounds_like(words[i][1], name):
        return "".join(w for _, w in words[i + 1:]).strip()
    return "".join(w for _, w in words).strip()


# whisper joins "play lofi" into "Playlofi". Real words that start with "play" stay whole
GLUED = re.compile(r"^play(?!(?:s|ed|er|ers|ing|list|lists|ground|back|ful|fully|off|offs|book|room|time|station|wright|"
                   r"able|mate|pen|house|date)\b)(?=[a-z]{3})", re.I)


def clean_transcript(text: str, name: str) -> str:
    """Without the wake phrase, if recognition caught it, and empty for whisper's filler hallucinations."""
    text = re.sub(rf"^\s*(hey|hi|okay|ok)?[\s,]*{re.escape(name)}\b[\s,.!?]*", "", text.strip(), flags=re.I).strip()
    text = GLUED.sub("play ", text)
    return "" if re.sub(r"[^a-z0-9 ]", "", text.lower()).strip() in HALLUCINATIONS and text.isascii() else text
