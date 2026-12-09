import pytest
from fastapi import HTTPException

from app.core.config import get_settings
from app.llm.types import LLMResult
from app.llm.usage import check_budget, record, tokens_used_today
from tests.conftest import auth, register


def _token(client):
    return register(client).json()["access_token"]


def test_status_requires_auth(client):
    assert client.get("/api/v1/ai/status").status_code == 401


def test_status_reports_budget_and_no_secrets(client):
    r = client.get("/api/v1/ai/status", headers=auth(_token(client)))
    assert r.status_code == 200
    body = r.json()
    assert body["tokens_today"] == 0 and body["daily_budget"] == get_settings().llm_daily_token_budget
    assert "key" not in str(body).lower()


def test_usage_recorded_and_budget_enforced(client, engine_session, monkeypatch):
    _token(client)
    uid = engine_session.execute(__import__("sqlalchemy").text("SELECT id FROM users")).scalar_one()
    record(engine_session, uid, "test", LLMResult(text="x", provider="local", model="m", prompt_tokens=60, completion_tokens=40))
    assert tokens_used_today(engine_session, uid) == 100
    monkeypatch.setattr(get_settings(), "llm_daily_token_budget", 100)
    with pytest.raises(HTTPException) as e:
        check_budget(engine_session, uid)
    assert e.value.status_code == 429
    monkeypatch.setattr(get_settings(), "llm_daily_token_budget", 0)  # 0 disables the cap
    check_budget(engine_session, uid)


# ---- natural-language screener ----
import httpx  # noqa: E402

from app.llm.client import OpenAICompatClient  # noqa: E402
from app.llm.router import LLMRouter  # noqa: E402

SECTORS = ["Technology", "Energy"]


def _fake_llm(monkeypatch, replies, status=200):
    """Router whose single provider answers with `replies` in turn."""
    it = iter(replies)

    def handler(req):
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json={"model": "fake", "choices": [{"message": {"content": next(it)}}],
                                         "usage": {"prompt_tokens": 30, "completion_tokens": 10}})

    c = OpenAICompatClient("fake", "http://x/v1", "fake", None, 5, transport=httpx.MockTransport(handler))
    monkeypatch.setattr("app.services.ai_screen_service.get_llm", lambda: LLMRouter([c]))


def _post(client, token, q="tech stocks up 2%"):
    return client.post("/api/v1/ai/screen/parse", json={"question": q, "sectors": SECTORS}, headers=auth(token))


def test_screen_requires_auth(client):
    assert client.post("/api/v1/ai/screen/parse", json={"question": "hello", "sectors": []}).status_code == 401


def test_screen_returns_validated_spec_and_records_usage(client, monkeypatch, engine_session):
    spec = '{"join":"AND","rules":[{"field":"sector","op":"=","value":"technology"},{"field":"changePct","op":">","value":"2"}],' \
           '"sort":{"field":"changePct","dir":"desc"},"limit":10,"explain":"Tech up over 2%"}'
    _fake_llm(monkeypatch, [spec])
    r = _post(client, _token(client))
    assert r.status_code == 200
    b = r.json()
    assert b["engine"] == "llm" and b["limit"] == 10
    assert b["rules"][0] == {"field": "sector", "op": "=", "value": "Technology"}  # canonical casing restored
    uid = engine_session.execute(__import__("sqlalchemy").text("SELECT id FROM users")).scalar_one()
    assert tokens_used_today(engine_session, uid) == 40


def test_screen_drops_unexecutable_rules(client, monkeypatch):
    spec = '{"rules":[{"field":"sector","op":"=","value":"Crypto"},{"field":"price","op":"=","value":"5"},' \
           '{"field":"price","op":"<","value":"abc"},{"field":"price","op":"<","value":"100"}]}'
    _fake_llm(monkeypatch, [spec])
    assert _post(client, _token(client)).json()["rules"] == [{"field": "price", "op": "<", "value": "100"}]


def test_screen_retries_once_on_bad_json_then_gives_502(client, monkeypatch):
    tok = _token(client)
    _fake_llm(monkeypatch, ["not json", '{"rules":[{"field":"price","op":">","value":"1"}]}'])
    assert _post(client, tok).status_code == 200
    _fake_llm(monkeypatch, ["nope", "still nope"])
    assert _post(client, tok).status_code == 502


def test_screen_503_when_no_model_reachable(client, monkeypatch):
    _fake_llm(monkeypatch, [], status=503)
    assert _post(client, _token(client)).status_code == 503


def test_screen_rejects_invalid_enum_values(client, monkeypatch):
    _fake_llm(monkeypatch, ['{"rules":[{"field":"price","op":">","value":"1"}],"join":"XOR"}'] * 2)
    assert _post(client, _token(client)).status_code == 502
