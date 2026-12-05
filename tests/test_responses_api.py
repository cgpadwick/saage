"""OpenAI Responses API path (api="responses") — offline, stubbed client.

The openai SDK client is replaced by a fake exposing `responses.create(**kw)`
that records kwargs and returns SimpleNamespace-shaped response objects, so the
tests assert on saage's request/parse contract, not the SDK's internals.
"""
import json
from types import SimpleNamespace

import pytest

from saage.agent import run_agent
from saage.hydrate import make_provider
from saage.llm import (LLMResponse, OpenAIProvider, ToolCall,
                       EmptyResponseError)
from saage.retry import RetryPolicy
from saage.tools import Tool

FAST = RetryPolicy(max_attempts=3, base_delay=0.0, max_delay=0.0)


def _msg_item(text):
    return SimpleNamespace(
        type="message",
        content=[SimpleNamespace(type="output_text", text=text)])


def _fc_item(call_id="call_1", name="ping", arguments='{"x": 1}'):
    return SimpleNamespace(type="function_call", call_id=call_id, name=name,
                           arguments=arguments)


class _ReasoningItem(SimpleNamespace):
    def model_dump(self, exclude_none=True):
        d = dict(vars(self))
        if exclude_none:
            d = {k: v for k, v in d.items() if v is not None}
        return d


def _reasoning_item(rid="rs_1", enc="encrypted-blob"):
    return _ReasoningItem(type="reasoning", id=rid, summary=[],
                          encrypted_content=enc)


class _FakeResponses:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _provider(results, api="responses"):
    p = OpenAIProvider("m", api=api, retry_policy=FAST)
    p.client = SimpleNamespace(responses=_FakeResponses(results))
    return p


# --------------------------------------------------------------------------- #
# construction / validation
# --------------------------------------------------------------------------- #
def test_default_api_is_chat():
    assert OpenAIProvider("m").api == "chat"


def test_bad_api_rejected():
    with pytest.raises(ValueError, match="api"):
        OpenAIProvider("m", api="banana")


def test_api_rejected_on_anthropic():
    with pytest.raises(ValueError, match="anthropic"):
        make_provider({"type": "anthropic", "model": "claude-x", "api": "chat"})


@pytest.mark.parametrize("t", ["openai", "openrouter", "nvidia", "local"])
def test_api_passed_through_make_provider(t):
    p = make_provider({"type": t, "model": "m", "api": "responses"},
                      require_key=False)
    assert p.api == "responses"


def test_make_provider_defaults_to_chat():
    p = make_provider({"type": "openai", "model": "m"}, require_key=False)
    assert p.api == "chat"


# --------------------------------------------------------------------------- #
# request shape
# --------------------------------------------------------------------------- #
def test_request_shape():
    fake = _provider([SimpleNamespace(output=[_msg_item("hi")],
                                    usage=SimpleNamespace(input_tokens=3,
                                                          output_tokens=1))])
    fake.complete("be nice", [{"role": "user", "text": "hello"}],
                  [Tool("ping", "Ping.", {"type": "object"}, lambda: "pong")])
    kw = fake.client.responses.calls[0]
    assert kw["model"] == "m"
    assert kw["instructions"] == "be nice"
    assert kw["input"] == [{"role": "user", "content": "hello"}]
    assert kw["store"] is False
    assert kw["include"] == ["reasoning.encrypted_content"]
    assert kw["tools"] == [{"type": "function", "name": "ping",
                            "description": "Ping.",
                            "parameters": {"type": "object"},
                            "strict": False}]   # Responses defaults strict


def test_tools_key_omitted_when_empty():
    fake = _provider([SimpleNamespace(output=[_msg_item("hi")])])
    fake.complete("", [{"role": "user", "text": "hi"}], [])
    assert "tools" not in fake.client.responses.calls[0]


def test_input_mapping_full_history():
    items = [_reasoning_item("rs_9").model_dump(),
             {"type": "function_call", "call_id": "call_1", "name": "read",
              "arguments": "{\"p\": \"a\"}"}]
    history = [
        {"role": "user", "text": "task"},
        {"role": "assistant", "text": "on it",
         "tool_calls": [ToolCall("call_1", "read", {"p": "a"})],
         "provider_items": items},
        {"role": "tool", "results": [("call_1", "content-a"),
                                     ("call_2", "content-b")]},
        # a turn WITHOUT provider_items (e.g. from another provider) is
        # rebuilt from text + tool_calls instead
        {"role": "assistant", "text": "checking",
         "tool_calls": [ToolCall("call_9", "peek", {"q": 2})]},
        {"role": "assistant", "text": "", "tool_calls": []},
    ]
    fake = _provider([SimpleNamespace(output=[_msg_item("done")])])
    fake.complete("sys", history, [])
    assert fake.client.responses.calls[0]["input"] == [
        {"role": "user", "content": "task"},
        # provider_items replay verbatim, in order — nothing is rebuilt
        *items,
        {"type": "function_call_output", "call_id": "call_1",
         "output": "content-a"},
        {"type": "function_call_output", "call_id": "call_2",
         "output": "content-b"},
        # no-items turn rebuilt: text then function_call
        {"role": "assistant", "content": "checking"},
        {"type": "function_call", "call_id": "call_9", "name": "peek",
         "arguments": json.dumps({"q": 2})},
        # assistant turn with empty text and no calls contributes nothing
    ]


def test_replay_preserves_model_order():
    """Interleaved [reasoning, call, reasoning, call] replays verbatim —
    splitting into reasoning-first + text + calls would lose the order."""
    items = [_reasoning_item("rs_A").model_dump(),
             {"type": "function_call", "call_id": "c1", "name": "a",
              "arguments": "{}"},
             _reasoning_item("rs_B").model_dump(),
             {"type": "function_call", "call_id": "c2", "name": "b",
              "arguments": "{}"}]
    history = [{"role": "assistant", "text": "",
                "tool_calls": [ToolCall("c1", "a", {}),
                               ToolCall("c2", "b", {})],
                "provider_items": items}]
    fake = _provider([SimpleNamespace(output=[_msg_item("done")])])
    fake.complete("s", history, [])
    assert fake.client.responses.calls[0]["input"] == items


# --------------------------------------------------------------------------- #
# parsing
# --------------------------------------------------------------------------- #
def test_parse_text_tool_call_and_reasoning():
    r = SimpleNamespace(output=[
        _reasoning_item("rs_1"),
        _fc_item("call_9", "write", '{"path": "f", "content": "x"}'),
        _msg_item("done!"),
    ], usage=SimpleNamespace(input_tokens=10, output_tokens=4))
    resp = _provider([r]).complete("s", [{"role": "user", "text": "t"}], [])
    assert resp.text == "done!"
    assert resp.tool_calls == [ToolCall("call_9", "write",
                                        {"path": "f", "content": "x"})]
    assert resp.provider_items == [
        {"type": "reasoning", "id": "rs_1", "summary": [],
         "encrypted_content": "encrypted-blob"},
        {"type": "function_call", "call_id": "call_9", "name": "write",
         "arguments": '{"path": "f", "content": "x"}'},
        {"type": "message",
         "content": [{"type": "output_text", "text": "done!"}]}]


def test_malformed_tool_arguments_do_not_crash():
    r = SimpleNamespace(output=[_fc_item("c", "ping", "{not json")])
    resp = _provider([r]).complete("s", [{"role": "user", "text": "t"}], [])
    assert resp.tool_calls[0].args == {"_malformed_arguments": "{not json"}


def test_empty_output_retried_then_succeeds():
    good = SimpleNamespace(output=[_msg_item("ok")])
    fake = _provider([EmptyResponseError("nothing"),
                      SimpleNamespace(output=None), good])
    resp = fake.complete("s", [{"role": "user", "text": "t"}], [])
    assert resp.text == "ok"
    assert len(fake.client.responses.calls) == 3


def test_empty_output_exhaustion_raises():
    fake = _provider([SimpleNamespace(output=None)] * 3)
    with pytest.raises(EmptyResponseError):
        fake.complete("s", [{"role": "user", "text": "t"}], [])


def test_contentless_output_retried_then_succeeds():
    """A lone reasoning item (or empty message) is a valid-but-useless
    response — retried like an empty output."""
    good = SimpleNamespace(output=[_msg_item("ok")])
    fake = _provider([
        SimpleNamespace(output=[_reasoning_item("rs_1")]),
        SimpleNamespace(output=[SimpleNamespace(
            type="message",
            content=[SimpleNamespace(type="output_text", text="")])]),
        good])
    resp = fake.complete("s", [{"role": "user", "text": "t"}], [])
    assert resp.text == "ok"
    assert len(fake.client.responses.calls) == 3


def test_contentless_output_exhaustion_raises():
    fake = _provider(
        [SimpleNamespace(output=[_reasoning_item("rs_1")])] * 3)
    with pytest.raises(EmptyResponseError):
        fake.complete("s", [{"role": "user", "text": "t"}], [])


# --------------------------------------------------------------------------- #
# reasoning replay through a real 2-turn agent loop
# --------------------------------------------------------------------------- #
def test_reasoning_replayed_on_second_turn():
    seen = {}

    def poke(**kw):
        seen["ran"] = True
        return "poke-result"

    tool = Tool("poke", "Poke it.", {"type": "object", "properties": {}}, poke)
    turn1 = SimpleNamespace(output=[_reasoning_item("rs_A"), _fc_item("c1", "poke")])
    turn2 = SimpleNamespace(output=[_reasoning_item("rs_B"), _msg_item("final")])
    prov = _provider([turn1, turn2])

    out = run_agent(prov, "sys", "do it", [tool], max_steps=5)

    assert out == "final"
    assert seen["ran"]
    calls = prov.client.responses.calls
    assert len(calls) == 2
    second_input = calls[1]["input"]
    # turn 1's reasoning item came back verbatim, ahead of its function_call
    reasoning = [i for i in second_input
                 if i.get("type") == "reasoning"]
    assert reasoning == [{"type": "reasoning", "id": "rs_A", "summary": [],
                          "encrypted_content": "encrypted-blob"}]
    fcalls = [i for i in second_input if i.get("type") == "function_call"]
    assert fcalls == [{"type": "function_call", "call_id": "c1",
                       "name": "poke", "arguments": json.dumps({"x": 1})}]
    outs = [i for i in second_input if i.get("type") == "function_call_output"]
    assert outs == [{"type": "function_call_output", "call_id": "c1",
                     "output": "poke-result"}]


def test_empty_provider_items_not_stored_in_history():
    """agent.py must not add provider_items when the provider emitted none —
    keeps history byte-identical for chat/anthropic providers."""
    def spy(system, messages, tools):
        captured["messages"] = messages
        return LLMResponse("done", [], [])

    captured = {}
    run_agent(SimpleNamespace(complete=spy), "s", "t", [], max_steps=1)
    assert all("provider_items" not in m for m in captured["messages"])


# --------------------------------------------------------------------------- #
# chat path unchanged
# --------------------------------------------------------------------------- #
def test_chat_path_unchanged():
    calls = []

    def chat_create(**kw):
        calls.append(kw)
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="yo", tool_calls=None))],
            usage=None)

    p = OpenAIProvider("m", api="chat", retry_policy=FAST)
    p.client = SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=chat_create)))
    resp = p.complete("sys", [{"role": "user", "text": "hi"}], [])
    assert resp.text == "yo"
    assert resp.provider_items == []
    kw = calls[0]
    assert kw["model"] == "m"
    assert kw["messages"] == [{"role": "system", "content": "sys"},
                              {"role": "user", "content": "hi"}]
    assert kw["tools"] is None
    assert not hasattr(p.client, "responses") or not p.client.responses.calls


# --------------------------------------------------------------------------- #
# CLI --api wiring
# --------------------------------------------------------------------------- #
def test_cli_api_reaches_make_provider(tmp_path, monkeypatch):
    seen = {}
    real = make_provider

    def spy(spec, **kw):
        seen.update(spec)
        return real(spec, **kw)

    monkeypatch.setattr("saage.hydrate.make_provider", spy)
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    flow = tmp_path / "flow.yaml"
    flow.write_text(
        "provider: { type: openai, model: x }\n"
        "workflow:\n"
        '  - { id: say, type: command, run: "echo hi > out.txt" }\n')
    ws = tmp_path / "ws"
    from saage.cli import main
    rc = main(["run", str(flow), "--workspace", str(ws), "--api", "responses",
               "-q"])
    assert rc == 0
    assert seen.get("api") == "responses"


def test_llm_response_provider_items_default():
    assert LLMResponse("x").provider_items == []
