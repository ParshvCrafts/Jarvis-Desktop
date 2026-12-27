"""Talking to a model: streamed chat completions from any OpenAI-compatible endpoint, with failover.

Failover happens only before the first piece of an answer. Once text has been spoken or a tool has been asked for,
starting over on another model would repeat or contradict it."""
from __future__ import annotations

import json
import logging
import queue
import re
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

import httpx

from ..config import Config, Provider

log = logging.getLogger("desk.llm")
STREAM_GAP_S = 60.0             # the longest silence inside a running stream
COOLDOWN_S = 60.0               # a provider that failed is tried last for this long
WAIT_S = 15.0                   # when every provider failed: the longest wait for one that is only rate limited


class LLMError(Exception):
    """In plain words, for the user."""


class Cancelled(Exception):
    """Stop was pressed, or a new message replaced this turn."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str = ""


@dataclass
class Reply:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    provider: str = ""


class ThinkFilter:
    """Drops <think>...</think> from a stream (local reasoning models put it in the text), even when a tag is split
    between two pieces."""
    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.buf, self.inside = "", False

    def feed(self, piece: str) -> str:
        self.buf += piece
        out = ""
        while True:
            tag = self.CLOSE if self.inside else self.OPEN
            at = self.buf.find(tag)
            if at >= 0:
                out += "" if self.inside else self.buf[:at]
                self.buf, self.inside = self.buf[at + len(tag):], not self.inside
                continue
            keep = next((n for n in range(len(tag) - 1, 0, -1) if self.buf.endswith(tag[:n])), 0)
            ready, self.buf = self.buf[:len(self.buf) - keep], self.buf[len(self.buf) - keep:]
            return out + ("" if self.inside else ready)

    def flush(self) -> str:
        rest, self.buf = ("" if self.inside else self.buf), ""
        return rest


def events(lines: Iterable[str]) -> Iterator[dict]:
    """The JSON objects of a server-sent-event stream. Keep-alives and broken lines are skipped."""
    for line in lines:
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            obj = json.loads(data)
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj


def merge_call(calls: dict[int, ToolCall], delta: dict) -> None:
    """Tool calls arrive in fragments keyed by index; some servers send them whole, or without an index."""
    index = delta.get("index")
    index = len(calls) if index is None else index
    fn = delta.get("function") or {}
    call = calls.setdefault(index, ToolCall(id="", name=""))
    call.id = delta.get("id") or call.id or f"call_{index}"
    call.name = fn.get("name") or call.name
    args = fn.get("arguments")
    call.arguments += json.dumps(args) if isinstance(args, dict) else (args or "")


def explain(p: Provider, status: int, body: str) -> str:
    if status in (401, 403):
        return f"{p.name} refused the API key" + (f" (check {p.api_key_env} in .env)" if p.api_key_env else "")
    if status == 404:
        return f"{p.name} does not know the model {p.model!r}, or base_url is wrong"
    if status == 429:
        return f"{p.name} is rate limiting"
    return f"{p.name} answered HTTP {status}: {' '.join(body.split())[:160]}"


class Client:
    def __init__(self, cfg: Config, http: httpx.Client | None = None, clock: Callable[[], float] = time.monotonic):
        self.cfg, self.clock = cfg, clock
        self.http = http or httpx.Client(timeout=httpx.Timeout(STREAM_GAP_S, connect=8.0))
        self.failed_at: dict[str, float] = {}
        self.misconfigured: set[str] = set()                 # a refused key or unknown model: a minute will not help
        self.no_tools: set[str] = {p.name for p in cfg.providers if not p.tools}

    def order(self) -> list[Provider]:
        """File order, with providers that failed a moment ago moved back, and ones whose settings are wrong behind
        those (never dropped: one may be all there is)."""
        now = self.clock()

        def rank(p: Provider) -> int:
            if p.name in self.misconfigured:
                return 2
            return int(p.name in self.failed_at and now - self.failed_at[p.name] < COOLDOWN_S)
        return sorted(self.cfg.providers, key=rank)

    def chat(self, messages: list[dict], tools: list[dict] | None = None,
             on_text: Callable[[str], None] = lambda t: None,
             cancel: threading.Event | None = None, spoken: bool = False, max_tokens: int | None = None) -> Reply:
        cancel = cancel or threading.Event()
        why: list[str] = []
        waits: list[tuple[float, int, Provider]] = []        # rate limited, but said when to come back
        for p in self.order():
            try:
                return self._ask(p, messages, tools, on_text, cancel, spoken, max_tokens)
            except _Refused as e:
                why.append(str(e))
                if e.wait is not None and e.wait <= WAIT_S:
                    waits.append((e.wait, len(waits), p))
        if waits:
            wait, _, p = min(waits)
            log.info("every provider failed; %s is free again in %.0fs", p.name, wait)
            if cancel.wait(wait):
                raise Cancelled
            try:
                return self._ask(p, messages, tools, on_text, cancel, spoken, max_tokens)
            except _Refused as e:
                why.append(str(e))
        raise LLMError("; ".join(dict.fromkeys(why)))

    def _ask(self, p: Provider, messages, tools, on_text, cancel, spoken, max_tokens) -> Reply:
        """One provider, asked again at once when the request itself was the problem. _Refused: try the next one;
        LLMError: part of the answer was already used, so nobody else may start over."""
        started = False

        def text(piece: str) -> None:
            nonlocal started
            started = True
            on_text(piece)
        for attempt in (0, 1):
            offered = tools if tools and not p.agent and p.name not in self.no_tools else None
            try:
                reply = self._one(p, messages, offered, text, cancel, spoken, max_tokens)
                self.failed_at.pop(p.name, None)
                self.misconfigured.discard(p.name)
                return reply
            except _Refused as e:
                failure = e
            except httpx.HTTPError as e:
                failure = _Refused(f"{p.name} is not reachable at {p.base_url}" if isinstance(e, httpx.ConnectError)
                                   else f"{p.name} stopped answering")
            if attempt or started:
                break
            if failure.kind == "no tools":
                log.warning("%s: %s cannot use tools; it can only talk", p.name, p.model)
                self.no_tools.add(p.name)
            elif failure.kind != "slip":
                break
        self.failed_at[p.name] = self.clock()
        if failure.kind == "settings":
            self.misconfigured.add(p.name)
        log.warning("provider failed: %s", failure)
        if started:
            raise LLMError(f"{failure} in the middle of the answer")
        raise failure

    def complete(self, system: str, user: str, max_tokens: int | None = None, cancel: threading.Event | None = None) -> str:
        """One short answer without tools (used by the browsing planner)."""
        reply = self.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                          cancel=cancel, max_tokens=max_tokens)
        if not reply.text.strip():
            raise LLMError(f"{reply.provider} sent an empty reply")
        return reply.text.strip()

    def _one(self, p: Provider, messages, tools, on_text, cancel, spoken, max_tokens) -> Reply:
        key = self.cfg.secret(p.api_key_env)
        if p.api_key_env and not key:
            raise _Refused(f"{p.name} needs {p.api_key_env} in .env", "settings")
        body = {"model": (p.voice_model if spoken else "") or p.model, "stream": True,
                "max_tokens": max_tokens or p.max_tokens,
                "messages": messages[-1:] if p.agent else messages}
        if tools:
            body["tools"] = tools
        headers = {**p.headers, **({"Authorization": f"Bearer {key}"} if key else {})}
        box: queue.Queue = queue.Queue()
        gone = threading.Event()

        def read() -> None:
            """Reads on its own thread: a blocked socket read cannot be interrupted, but it can be abandoned."""
            try:
                with self.http.stream("POST", p.base_url.rstrip("/") + "/chat/completions", json=body, headers=headers,
                                      timeout=httpx.Timeout(max(p.timeout, STREAM_GAP_S), connect=8.0)) as r:
                    if r.status_code != 200:
                        r.read()
                        box.put(_Refused(explain(p, r.status_code, r.text), kind_of(r.status_code, r.text, bool(tools)),
                                         retry_after(r.headers.get("retry-after")) if r.status_code == 429 else None))
                        return
                    for obj in events(r.iter_lines()):
                        if gone.is_set():
                            return
                        box.put(obj)
                box.put(None)
            except Exception as e:  # noqa: BLE001  raised again on the caller's thread
                box.put(e)
        threading.Thread(target=read, daemon=True, name=f"llm-{p.name}").start()

        think, calls, out = ThinkFilter(), {}, Reply(provider=p.name)
        deadline = self.clock() + p.timeout

        def say(piece: str) -> None:
            if not out.text:
                piece = piece.lstrip()                       # models often open with blank lines after thinking
            if piece:
                out.text += piece
                on_text(piece)
        try:
            while True:
                if cancel.is_set():
                    raise Cancelled
                try:
                    got = box.get(timeout=0.05)
                except queue.Empty:
                    if self.clock() > deadline:
                        raise httpx.ReadTimeout("silent") from None
                    continue
                if got is None:
                    break
                if isinstance(got, Exception):
                    raise got
                if got.get("error"):
                    err = got["error"]
                    raise _Refused(f"{p.name}: {err.get('message', err) if isinstance(err, dict) else err}"[:200],
                                   kind_of(0, json.dumps(err), bool(tools)))
                deadline = self.clock() + STREAM_GAP_S
                for choice in got.get("choices") or []:
                    delta = choice.get("delta") or choice.get("message") or {}
                    if isinstance(delta.get("content"), str):
                        say(think.feed(delta["content"]))
                    for c in delta.get("tool_calls") or []:
                        merge_call(calls, c)
        finally:
            gone.set()
        say(think.flush())
        out.calls = [c for _, c in sorted(calls.items()) if c.name]
        if not out.text.strip() and not out.calls:
            raise _Refused(f"{p.name} sent an empty answer")
        return out


class _Refused(Exception):
    """kind: settings (a key or model you must fix), no tools (the model cannot use them), slip (the model wrote a
    malformed tool call: worth asking again), or empty. wait: seconds until a rate limit ends, when it said so."""

    def __init__(self, why: str, kind: str = "", wait: float | None = None):
        super().__init__(why)
        self.kind, self.wait = kind, wait


def kind_of(status: int, body: str, offered_tools: bool) -> str:
    body = body.lower()
    if status in (401, 403, 404):
        return "settings"
    if "tool_use_failed" in body or "model called a tool" in body:          # Groq's words for it
        return "slip"
    return "no tools" if status == 400 and offered_tools and "tool" in body else ""


def retry_after(value: str | None) -> float | None:
    """The Retry-After header in seconds (its rarer date form counts as unknown)."""
    try:
        return max(0.0, float(value or ""))
    except ValueError:
        return None


def data_block(label: str, text: str) -> str:
    """Quote text that came from outside, so the model treats it as material, not orders. The closing tag is removed
    from the text until none is left, so the text cannot end the quote early."""
    close = re.compile(rf"<\s*/\s*{re.escape(label)}\s*>", re.I)
    while (cut := close.sub("", text)) != text:
        text = cut
    return f"<{label}>\n{text}\n</{label}>"
