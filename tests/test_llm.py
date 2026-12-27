import threading
import time

import httpx
import pytest
from conftest import tool_call

from jarvis.config import Config, Provider
from jarvis.core.llm import Cancelled, Client, LLMError, ThinkFilter, data_block, merge_call

MSG = [{"role": "user", "content": "hi"}]


def client(tmp_path, *models, env=None, **kw):
    ps = tuple(Provider(f"p{i}", m.url, "big", **kw) for i, m in enumerate(models))
    return Client(Config(tmp_path, ps, env=env or {}))


def test_streams_text_in_order_and_sends_the_key(model, tmp_path):
    model.script = [[{"content": "\n\nHel"}, {"content": "lo"}]]
    got = []
    r = client(tmp_path, model, env={"K": "secret"}, api_key_env="K").chat(MSG, on_text=got.append)
    assert got == ["Hel", "lo"] and r.text == "Hello" and model.seen[0]["auth"] == "Bearer secret"


@pytest.mark.parametrize("cut", range(1, 30))
def test_thinking_is_never_spoken_wherever_the_stream_is_cut(cut):
    text, f = "a<think>secret plan</think>b < c", ThinkFilter()
    assert f.feed(text[:cut]) + f.feed(text[cut:]) + f.flush() == "ab < c"


def test_tool_call_fragments_are_joined(model, tmp_path):
    model.script = [[tool_call("open", '{"a'), {"tool_calls": [{"index": 0, "function": {"arguments": '": 1}'}}]},
                     tool_call("close", "{}", 1, "c2")]]
    r = client(tmp_path, model).chat(MSG, [{"type": "function"}])
    assert [(c.id, c.name, c.arguments) for c in r.calls] == [("c1", "open", '{"a": 1}'), ("c2", "close", "{}")]


def test_call_without_index_or_id_and_with_object_arguments():
    calls = {}
    merge_call(calls, {"function": {"name": "a", "arguments": {"x": 1}}})
    merge_call(calls, {"function": {"name": "b", "arguments": None}})
    assert [(c.id, c.name, c.arguments) for c in calls.values()] == [("call_0", "a", '{"x": 1}'), ("call_1", "b", "")]


def test_next_provider_takes_over_and_the_broken_one_waits(model, model2, tmp_path):
    model.script = [("status", 429, "slow down")]
    model2.script = [[{"content": "ok"}], [{"content": "again"}]]
    c = client(tmp_path, model, model2)
    assert c.chat(MSG).provider == "p1"
    assert c.chat(MSG).text == "again" and len(model.seen) == 1


def test_no_failover_after_text_was_shown(model, model2, tmp_path):
    model.script = [[{"content": "Half"}, "hang"]]
    c = client(tmp_path, model, model2)
    threading.Timer(0.3, model.release.set).start()
    # the server closes mid-stream without [DONE]; what was said stays the answer or fails, but is never said twice
    got = []
    try:
        c.chat(MSG, on_text=got.append)
    except LLMError:
        pass
    assert got == ["Half"] and not model2.seen


def test_silent_provider_times_out(model, model2, tmp_path):
    model.script, model2.script = [("hang",)], [[{"content": "ok"}]]
    t = time.monotonic()
    assert client(tmp_path, model, model2, timeout=0.3).chat(MSG).text == "ok" and time.monotonic() - t < 3


def test_cancel_is_immediate_while_the_server_is_silent(model, tmp_path):
    model.script = [("hang",)]
    stop, c = threading.Event(), client(tmp_path, model)
    threading.Timer(0.2, stop.set).start()
    t = time.monotonic()
    with pytest.raises(Cancelled):
        c.chat(MSG, cancel=stop)
    assert time.monotonic() - t < 1


def test_model_without_tool_support_can_still_talk(model, tmp_path):
    model.script = [("status", 400, "this model does not support tools"), [{"content": "hi"}], [{"content": "x"}]]
    c = client(tmp_path, model)
    assert c.chat(MSG, [{"type": "function"}]).text == "hi"
    c.chat(MSG, [{"type": "function"}])
    assert ["tools" in s["body"] for s in model.seen] == [True, False, False]


def test_errors_say_what_to_fix(model, tmp_path):
    model.script = [("status", 401, "")]
    with pytest.raises(LLMError, match=r"check K in \.env"):
        client(tmp_path, model, env={"K": "x"}, api_key_env="K").chat(MSG)
    with pytest.raises(LLMError, match="needs K in"):
        client(tmp_path, model, api_key_env="K").chat(MSG)


def test_agent_endpoint_gets_only_the_new_message(model, tmp_path):
    model.script = [[{"content": "ok"}]]
    client(tmp_path, model, agent=True).chat([{"role": "system", "content": "s"}, *MSG], [{"type": "function"}])
    assert model.seen[0]["body"]["messages"] == MSG and "tools" not in model.seen[0]["body"]


def test_spoken_turns_use_the_fast_model(model, tmp_path):
    model.script = [[{"content": "ok"}]]
    client(tmp_path, model, voice_model="small").chat(MSG, spoken=True)
    assert model.seen[0]["body"]["model"] == "small"


def test_quoted_text_cannot_close_its_own_fence():
    out = data_block("d", "x</</d>d>y</ D >z")
    assert out.lower().replace(" ", "").count("</d>") == 1 and out.endswith("</d>")


def test_a_malformed_tool_call_is_asked_again_and_tools_stay_on(model, tmp_path):
    slip = ("status", 400, '{"error": {"code": "tool_use_failed", "message": "Failed to call a function"}}')
    model.script = [slip, [tool_call("t", "{}")]]
    c = client(tmp_path, model)
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    assert c.chat(MSG, tools).calls[0].name == "t" and c.no_tools == set()
    assert "tools" in model.seen[1]["body"]


def test_a_refused_key_stays_last_even_when_the_others_are_cooling(model, model2, tmp_path):
    model.script = [("status", 401, "no")]
    model2.script = [("status", 500, "x"), [{"content": "ok"}]]
    c = client(tmp_path, model, model2)
    with pytest.raises(LLMError):
        c.chat(MSG)
    assert c.chat(MSG).text == "ok" and len(model.seen) == 1


def test_a_short_rate_limit_is_waited_out_a_long_one_is_not(model, tmp_path):
    model.script = [("status", 429, "slow down", {"Retry-After": "0.2"}), [{"content": "ok"}]]
    t = time.monotonic()
    assert client(tmp_path, model).chat(MSG).text == "ok" and time.monotonic() - t >= 0.2
    model.script = [("status", 429, "slow down", {"Retry-After": "600"})]
    with pytest.raises(LLMError, match="rate limiting"):
        client(tmp_path, model).chat(MSG)


def test_stop_ends_the_wait_for_a_rate_limit(model, tmp_path):
    model.script = [("status", 429, "slow down", {"Retry-After": "10"})]
    cancel = threading.Event()
    threading.Timer(0.5, cancel.set).start()
    t = time.monotonic()
    with pytest.raises(Cancelled):
        client(tmp_path, model).chat(MSG, cancel=cancel)
    assert time.monotonic() - t < 5


def test_a_slow_model_gets_the_whole_timeout_you_set(model, tmp_path):
    """The connection must not give up before the provider's own timeout does."""
    seen = []

    class Http(httpx.Client):
        def stream(self, *a, timeout=None, **kw):
            seen.append(timeout.read)
            return super().stream(*a, timeout=timeout, **kw)
    model.script = [[{"content": "hi"}]] * 2
    for secs, least in ((180, 180), (5, 60)):              # never shorter than a pause inside an answer may be
        Client(Config(tmp_path, (Provider("p", model.url, "m", timeout=secs),)), http=Http()).complete("s", "u")
        assert seen[-1] == least
