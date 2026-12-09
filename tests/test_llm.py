import json

import httpx
import pytest

from app.llm.client import OpenAICompatClient
from app.llm.errors import LLMError, LLMUnavailable
from app.llm.router import LLMRouter


def client(handler, name="t", key="k"):
    return OpenAICompatClient(name, "http://x/v1", "m1", key, 5, transport=httpx.MockTransport(handler))


OK = {"model": "m1", "choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}


def test_chat_parses_text_and_usage():
    seen = {}

    def h(req: httpx.Request):
        seen["auth"] = req.headers.get("authorization")
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json=OK)

    r = client(h).chat([{"role": "user", "content": "yo"}], json_mode=True)
    assert (r.text, r.total_tokens, r.provider) == ("hi", 7, "t")
    assert seen["url"] == "http://x/v1/chat/completions" and seen["auth"] == "Bearer k"
    assert seen["body"]["response_format"] == {"type": "json_object"}


def test_no_auth_header_without_key():
    seen = {}
    client(lambda req: (seen.update(a=req.headers.get("authorization")), httpx.Response(200, json=OK))[1], key=None).chat([])
    assert seen["a"] is None


def test_tool_calls_parsed_and_bad_arguments_tolerated():
    data = {"choices": [{"message": {"content": None, "tool_calls": [
        {"id": "a", "function": {"name": "get_quote", "arguments": '{"symbol": "AAPL"}'}},
        {"function": {"name": "broken", "arguments": "{not json"}},
    ]}}]}
    r = client(lambda req: httpx.Response(200, json=data)).chat([])
    assert r.text == "" and [(c.name, c.arguments) for c in r.tool_calls] == [("get_quote", {"symbol": "AAPL"}), ("broken", {})]


@pytest.mark.parametrize("status", [429, 500, 503])
def test_overload_is_unavailable(status):
    with pytest.raises(LLMUnavailable):
        client(lambda req: httpx.Response(status)).chat([])


def test_client_errors_are_not_unavailable_and_do_not_leak_key():
    with pytest.raises(LLMError) as e:
        client(lambda req: httpx.Response(401, text="bad key"), key="SECRET123").chat([])
    assert not isinstance(e.value, LLMUnavailable) and "SECRET123" not in str(e.value)


def test_network_failure_is_unavailable():
    def boom(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(LLMUnavailable):
        client(boom).chat([])


def test_bad_shape_is_error():
    with pytest.raises(LLMError):
        client(lambda req: httpx.Response(200, json={"nope": 1})).chat([])


def test_router_falls_back_only_when_unavailable():
    down = client(lambda req: httpx.Response(503), "gemini")
    up = client(lambda req: httpx.Response(200, json=OK), "local")
    assert LLMRouter([down, up]).chat([]).provider == "local"
    rejects = client(lambda req: httpx.Response(400, text="no"), "gemini")
    with pytest.raises(LLMError):
        LLMRouter([rejects, up]).chat([])


def test_router_with_no_providers():
    with pytest.raises(LLMUnavailable):
        LLMRouter([]).chat([])
