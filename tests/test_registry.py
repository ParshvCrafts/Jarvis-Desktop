"""The tool list itself: what may leave the computer, what is private, what is fenced."""
from types import SimpleNamespace

import pytest

from desk_assistant.core.gate import Gate
from desk_assistant.core.schema import SchemaError, validate
from desk_assistant.skills import registry


class Any:
    def __getattr__(self, name):
        return lambda *a, **k: {"ok": True}


TOOLS = {t.name: t for t in registry.build(Any(), Any(), Any(), Any(), Any(), SimpleNamespace(finish=lambda: None))}


def test_every_tool_is_marked_for_what_it_touches():
    assert {n for n, t in TOOLS.items() if t.private} == {"active_window", "screen_text", "clipboard_text"}
    assert {n for n, t in TOOLS.items() if t.outgoing} == {"open_url", "browse"}
    assert {n for n, t in TOOLS.items() if t.untrusted} == {"web_search", "browse"}


def test_after_reading_the_screen_only_outgoing_tools_ask():
    gate = Gate(list(TOOLS.values()))
    assert {n for n, t in TOOLS.items() if gate.needs_approval(t, private_seen=True)} == {"open_url", "browse"}
    assert not any(gate.needs_approval(t, private_seen=False) for t in TOOLS.values())


@pytest.mark.parametrize("url", ["file:///C:/x", "javascript:alert(1)", "https://user@evil.example/", "https://a b"])
def test_urls_are_plain_web_addresses(url):
    with pytest.raises(SchemaError):
        validate(TOOLS["open_url"].parameters, {"url": url})
