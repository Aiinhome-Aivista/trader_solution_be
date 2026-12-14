"""The one execution path for every AI capability.

budget -> cache -> LLM (shared router, one corrective retry) -> strict schema validation -> business-rule hook ->
numeric verification -> usage record -> envelope. Capability modules supply grounded data, a prompt and a schema only.
"""
import hashlib
import json
import logging
import re
from collections.abc import Callable

from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.llm import LLMError, LLMUnavailable, get_llm
from app.llm.usage import check_budget, record
from app.llm.verify import unverified_in_output
from app.models import User
from app.schemas.ai_insights import DISCLAIMER, Envelope, Meta
from app.services.ai.common import now_iso
from app.services.events_cache import cache_get, cache_set

log = logging.getLogger("app.ai")
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)
PROMPT_VERSION = "1"

# post(output, data) -> (output, extra warnings); enforces business rules the schema cannot (known tickers, known strategy ids...)
PostHook = Callable[[BaseModel, dict], tuple[BaseModel, list[str]]]


class OutputError(Exception):
    pass


def parse_json_object(text: str) -> dict:
    raw = _FENCE.sub("", text.strip())
    try:
        v = json.loads(raw)
    except ValueError:
        i, j = raw.find("{"), raw.rfind("}")  # models sometimes wrap the object in prose
        if i < 0 or j <= i:
            raise OutputError("no JSON object in reply") from None
        try:
            v = json.loads(raw[i : j + 1])
        except ValueError:
            raise OutputError("reply was not valid JSON") from None
    if not isinstance(v, dict):
        raise OutputError("reply was not a JSON object")
    return v


def _trim(o, n=12, s=1200):
    """Over-long lists/strings are truncated, not rejected: they are verbosity, not invalid answers."""
    if isinstance(o, list):
        return [_trim(x, n, s) for x in o[:n]]
    if isinstance(o, dict):
        return {k: _trim(v, n, s) for k, v in o.items()}
    return o[:s] if isinstance(o, str) else o


def _provider_error(e: LLMError) -> HTTPException:
    if isinstance(e, LLMUnavailable):
        return HTTPException(503, "The AI provider is unavailable, rate-limited or timed out. Please try again shortly.")
    msg = str(e)
    if "key was rejected" in msg:
        return HTTPException(502, "The AI provider rejected the server's API key. Contact the administrator.")
    if "not available from this provider" in msg:
        return HTTPException(502, "The configured AI model is not available from the provider. Contact the administrator.")
    return HTTPException(502, "The AI provider returned an error.")


def _key(purpose: str, data: dict, task: str, scope: str) -> str:
    s = get_settings()
    blob = json.dumps({"p": purpose, "v": PROMPT_VERSION, "m": s.openrouter_model, "d": data, "t": task, "u": scope}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _confidence(declared: str | None, warnings: list[str], unverified: list[str]) -> str:
    rank = {"High": 3, "Medium": 2, "Low": 1}
    c = rank.get(declared or "Medium", 2)
    if warnings:
        c = min(c, 2)  # stale/incomplete inputs: never "High"
    if unverified:
        c = 1
    return {3: "High", 2: "Medium", 1: "Low"}[c]


def run(
    db: Session,
    user: User,
    *,
    purpose: str,
    system: str,
    task: str,
    data: dict,
    schema: type[BaseModel],
    data_ts: str | None,
    sources: list[str],
    warnings: list[str] | None = None,
    user_input: str | None = None,
    facts: dict | None = None,
    computed: dict | None = None,
    max_tokens: int = 1500,
    user_scoped: bool = False,
    regenerate: bool = False,
    post: PostHook | None = None,
    ttl: int | None = None,
) -> Envelope:
    s = get_settings()
    warnings = list(warnings or [])
    scope = str(user.id) if user_scoped else ""
    key = "ai:" + _key(purpose, {"data": data, "in": user_input}, task, scope)

    if regenerate:  # explicit re-run: allowed, but not in a tight loop
        cd = f"aicd:{user.id}:{key}"
        if cache_get(cd):
            raise HTTPException(429, f"Please wait {s.ai_regenerate_cooldown_seconds} seconds before regenerating this analysis.")
        cache_set(cd, {"t": 1}, s.ai_regenerate_cooldown_seconds)
    else:
        hit = cache_get(key)
        if hit:
            env = Envelope.model_validate(hit)
            env.meta.cached = True
            return env

    check_budget(db, user.id)
    payload = {"task": task, "data": data}
    if user_input is not None:
        payload["user_input"] = user_input
    messages = [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, default=str, ensure_ascii=False)}]
    llm = get_llm()
    out: BaseModel | None = None
    last_result = None
    for attempt in range(2):  # the second try carries the validation error back to the model
        try:
            last_result = llm.chat(messages, json_mode=True, temperature=0.2, max_tokens=min(max_tokens, s.llm_max_output_tokens))
        except LLMError as e:
            raise _provider_error(e) from None
        record(db, user.id, purpose, last_result)  # every paid call is accounted for, valid or not
        try:
            out = schema.model_validate(_trim(parse_json_object(last_result.text)))
            break
        except (OutputError, ValidationError) as e:
            log.warning("ai output rejected purpose=%s attempt=%d reason=%s", purpose, attempt + 1, type(e).__name__)
            hint = str(e)[:300] if isinstance(e, OutputError) else "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])
            messages += [{"role": "assistant", "content": last_result.text[:4000]},
                         {"role": "user", "content": f"Invalid ({hint}). Reply again with ONLY the JSON object in the stated shape."}]
    if out is None or last_result is None:
        raise HTTPException(502, "The AI model returned an answer that could not be validated. Please try again.")

    if post:
        out, extra = post(out, data)
        warnings += extra
    result_dict = out.model_dump()
    declared = result_dict.get("confidence")
    bad = unverified_in_output({k: v for k, v in result_dict.items() if k != "confidence"}, {**(facts if facts is not None else data), "user_input": user_input})
    if bad:
        warnings.append("Some figures in the AI text could not be matched to the source data: " + ", ".join(bad[:8]) + ". Treat them as unverified.")
    meta = Meta(model=last_result.model, provider=last_result.provider, generated_at=now_iso(), data_timestamp=data_ts,
                confidence=_confidence(declared, [w for w in warnings if "could not be matched" not in w], bad), warnings=warnings,
                unverified_numbers=bad, sources=sources, disclaimer=DISCLAIMER)
    env = Envelope(result=result_dict, meta=meta, data=computed)
    cache_set(key, json.loads(env.model_dump_json()), ttl or s.ai_cache_ttl_seconds)
    return env
