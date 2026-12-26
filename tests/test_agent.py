import threading

import pytest
from conftest import tool_call

from desk_assistant.config import Assistant, Config, Provider
from desk_assistant.core.agent import MAX_STEPS, Agent
from desk_assistant.core.gate import Gate, Tool
from desk_assistant.core.llm import Client, LLMError

P = {"type": "object", "properties": {"x": {"type": "string"}}}


def agent(model, tmp_path, *tools, show=None, **a):
    cfg = Config(tmp_path, (Provider("p", model.url, "m"),), Assistant(**a))
    return Agent(cfg, Client(cfg), Gate(list(tools), show=show))


def ask(a, text="hi", **kw):
    got = []
    return a.ask(text, got.append, kw.pop("cancel", threading.Event()), **kw), "".join(got)


def valid(messages):
    """Every tool call is answered, every answer belongs to a call: what servers insist on."""
    asked = [c["id"] for m in messages for c in m.get("tool_calls", [])]
    return asked == [m["tool_call_id"] for m in messages if m["role"] == "tool"]


def test_tool_result_goes_back_and_the_answer_comes_out(model, tmp_path):
    t = Tool("clock", "d", P, lambda a: "it is noon")
    model.script = [[{"content": "Checking."}, tool_call("clock", "{}")], [{"content": "Noon."}], [{"content": "ok"}]]
    a = agent(model, tmp_path, t)
    reply, streamed = ask(a)
    assert reply == streamed == "Checking.\n\nNoon."
    assert model.seen[1]["body"]["messages"][-1] == {"role": "tool", "tool_call_id": "c1", "content": "it is noon"}
    ask(a, "and now?")
    assert valid(model.seen[2]["body"]["messages"]) and len(model.seen[2]["body"]["messages"]) == 6


def test_reading_private_text_makes_a_later_outgoing_call_ask(model, tmp_path):
    asked = []
    screen = Tool("screen", "d", P, lambda a: "password 123", private=True)
    web = Tool("web", "d", P, lambda a: "page", outgoing=True)
    model.script = [[tool_call("web", "{}")], [{"content": "a"}], [tool_call("screen", "{}")], [{"content": "b"}],
                    [tool_call("web", '{"x": "123"}')], [{"content": "c"}]]
    a = agent(model, tmp_path, screen, web, show=lambda c: (asked.append(c.text), c.settle("deny")))
    ask(a)
    assert not asked
    ask(a)
    ask(a)                                                  # a later turn: the text is still in the conversation
    assert len(asked) == 1
    a.reset()
    model.script = [[tool_call("web", "{}")], [{"content": "a"}]]
    ask(a)
    assert len(asked) == 1


def test_going_in_circles_is_stopped(model, tmp_path):
    n = []
    model.script = [[tool_call("t", "{}")] for _ in range(MAX_STEPS)] + [[{"content": "I give up."}]]
    a = agent(model, tmp_path, Tool("t", "d", P, lambda a: n.append(1) or "same"))
    assert ask(a)[0] == "I give up." and len(n) == 2
    assert "tools" not in model.seen[-1]["body"]            # the last step can only answer


def test_stop_during_a_tool_leaves_a_valid_history(model, tmp_path):
    stop = threading.Event()
    model.script = [[tool_call("t", "{}"), tool_call("t", '{"x":"2"}', 1, "c2")], [{"content": "fresh"}]]
    a = agent(model, tmp_path, Tool("t", "d", P, lambda a: stop.set() or "x"))
    assert ask(a, cancel=stop)[0] == ""
    assert ask(a, "next")[0] == "fresh" and valid(model.seen[-1]["body"]["messages"])


def test_failed_turn_is_forgotten(model, tmp_path):
    model.script = [("status", 500, "x"), [{"content": "ok"}]]
    a = agent(model, tmp_path)
    with pytest.raises(LLMError):
        ask(a, "lost")
    ask(a, "again")
    assert [m["content"] for m in model.seen[-1]["body"]["messages"]][1:] == ["again"]


def test_history_drops_whole_old_turns_and_shortens_old_results(model, tmp_path):
    t = Tool("t", "d", P, lambda a: "y" * 5000)
    model.script = [s for _ in range(6) for s in ([tool_call("t", "{}")], [{"content": "z" * 500}])]
    a = agent(model, tmp_path, t, context_chars=4000)
    for _ in range(6):
        ask(a)
    last = model.seen[-2]["body"]["messages"]
    assert valid(last) and last[1]["role"] == "user" and sum(len(m["content"]) for m in last) < 8000


def test_spoken_turns_ask_for_a_short_answer_and_the_home_is_known(model, tmp_path):
    model.script = [[{"content": "ok"}]]
    ask(agent(model, tmp_path, home="Lisbon", name="Friday"), spoken=True)
    system, user = model.seen[0]["body"]["messages"]
    assert "Friday" in system["content"] and "Lisbon" in system["content"] and "out loud" in user["content"]
