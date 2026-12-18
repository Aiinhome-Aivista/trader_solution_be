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
from app.intelligence.composer.contracts import ComposedPrompt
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
    if not raw:
        raise OutputError("empty response from model")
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


def _coerce_for_schema(raw: dict, schema: type[BaseModel]) -> dict:
    """Normalize minor shape mismatches from local LLMs (e.g. wrapper objects, key casing, dict items in list[str])."""
    out = dict(raw)
    # Unwrap single outer wrapper object like {"market_pulse": {"overview": ...}} or {"result": {...}, "meta": {...}}
    if len(out) == 1:
        only_val = next(iter(out.values()))
        if isinstance(only_val, dict):
            out = dict(only_val)
    elif isinstance(out.get("result"), dict) and any(k in out["result"] for k in schema.model_fields):
        out = dict(out["result"])
    # Normalize key casing/spaces (e.g. "Bullish Themes" -> "bullish_themes")
    field_lookup = {f.lower(): f for f in schema.model_fields}
    normalized: dict = {}
    for k, v in out.items():
        canon = field_lookup.get(k.strip().lower().replace(" ", "_").replace("-", "_"), k)
        if canon not in normalized:
            normalized[canon] = v
    out = normalized
    if "overview" in schema.model_fields and not out.get("overview"):
        for alt in ("market_overview", "summary", "executive_summary"):
            if isinstance(out.get(alt), str) and out[alt].strip():
                out["overview"] = out[alt]
                break
    if "summary" in schema.model_fields and not out.get("summary") and isinstance(out.get("overview"), str):
        out["summary"] = out["overview"]
    if "confidence" in schema.model_fields:
        conf_val = out.get("confidence")
        if isinstance(conf_val, str):
            low = conf_val.strip().lower()
            out["confidence"] = "High" if "high" in low else ("Low" if "low" in low else "Medium")
        elif "confidence" in out:
            out["confidence"] = "Medium"

    for name, info in schema.model_fields.items():
        if name not in out:
            continue
        val = out[name]
        ann_str = str(info.annotation)
        if "list[str]" in ann_str or "list[typing.Annotated[str" in ann_str:
            if val is None:
                out[name] = []
            elif isinstance(val, str):
                out[name] = [val] if val.strip() else []
            elif isinstance(val, list):
                norm_list: list[str] = []
                for item in val:
                    if isinstance(item, str):
                        if item.strip():
                            norm_list.append(item)
                    elif isinstance(item, dict):
                        txt = ", ".join(f"{k}: {v}" for k, v in item.items() if v not in (None, ""))
                        if txt:
                            norm_list.append(txt[:1200])
                    elif item is not None:
                        norm_list.append(str(item)[:1200])
                out[name] = norm_list
        elif info.annotation is str:
            if val is None:
                out[name] = ""
            elif isinstance(val, list):
                out[name] = " ".join(str(x).strip() for x in val if x is not None and str(x).strip())
            elif isinstance(val, dict):
                txt = next((str(val[k]).strip() for k in ("text", "overview", "summary", "content", "narrative") if isinstance(val.get(k), str) and val[k].strip()), "")
                out[name] = txt
    return _trim(out)


def _provider_error(e: LLMError) -> HTTPException:
    if isinstance(e, LLMUnavailable):
        return HTTPException(503, f"The AI provider is unavailable, rate-limited or timed out ({e}).")
    msg = str(e)
    log.warning("ai provider error detail=%s", msg[:300])
    if "key was rejected" in msg:
        return HTTPException(502, "The AI provider rejected the server's API key. Contact the administrator.")
    if "not available from this provider" in msg:
        return HTTPException(502, "The configured AI model is not available from the provider. Contact the administrator.")
    return HTTPException(502, "The AI provider returned an error.")


def _key(
    purpose: str,
    data: dict,
    task: str,
    scope: str,
    *,
    composition_hash: str | None = None,
) -> str:
    s = get_settings()
    sw = s.llm_mode.lower().strip()
    prov = s.llm_provider.lower().strip()
    if sw == "local" or (sw == "auto" and s.llm_api_url):
        model_id = f"local:{s.llm_model or s.local_llm_model}"
    elif sw == "prod":
        model_id = f"openrouter:{s.openrouter_model}" if prov == "openrouter" else f"gemini:{s.gemini_model}"
    elif prov == "gemini":
        model_id = f"gemini:{s.gemini_model}"
    elif prov == "local":
        model_id = f"local:{s.llm_model or s.local_llm_model}"
    else:
        model_id = f"openrouter:{s.openrouter_model}"
    blob_dict: dict = {"p": purpose, "v": PROMPT_VERSION, "m": model_id, "d": data, "t": task, "u": scope}
    if composition_hash is not None:
        blob_dict["c"] = composition_hash
    blob = json.dumps(blob_dict, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def _resolve_prompt_inputs(
    system: str,
    composed_prompt: ComposedPrompt | None,
    composition_hash: str | None,
) -> tuple[str, str | None]:
    """Resolve effective system prompt and cache-identity hash without silent fallbacks."""
    if composed_prompt is not None:
        if not composed_prompt.system_prompt.strip():
            raise ValueError("composed_prompt.system_prompt must be non-empty.")
        comp_hash = (composed_prompt.composition_hash or "").strip()
        if not comp_hash:
            raise ValueError("composed_prompt.composition_hash must be non-empty.")
        if composition_hash is not None and composition_hash.strip() != comp_hash:
            raise ValueError("Explicit composition_hash conflicts with composed_prompt.composition_hash.")
        return composed_prompt.system_prompt, comp_hash

    if composition_hash is not None:
        clean_hash = composition_hash.strip()
        if not clean_hash:
            raise ValueError("composition_hash must be non-empty when provided.")
        if not system.strip():
            raise ValueError("system prompt must be non-empty when composition_hash is provided.")
        return system, clean_hash

    return system, None


def _log_composer_audit(
    purpose: str,
    composed_prompt: ComposedPrompt | None,
    effective_hash: str | None,
) -> None:
    """Log non-sensitive composer audit metadata before cache lookup."""
    if composed_prompt is not None:
        sev_counts = {"error": 0, "warning": 0, "info": 0}
        for diag in composed_prompt.diagnostics:
            sev_counts[diag.severity] = sev_counts.get(diag.severity, 0) + 1
        diag_codes = [d.code for d in composed_prompt.diagnostics]
        log.info(
            "ai composer audit purpose=%s composition_hash=%s capability=%s "
            "capability_prompt_version=%s knowledge_version_hash=%s "
            "included_knowledge_ids=%s included_example_ids=%s estimated_tokens=%d "
            "diagnostic_codes=%s diag_error=%d diag_warning=%d diag_info=%d",
            purpose,
            effective_hash,
            composed_prompt.capability,
            composed_prompt.capability_prompt_version,
            composed_prompt.audit.knowledge_version_hash,
            composed_prompt.audit.included_knowledge_ids,
            composed_prompt.audit.included_example_ids,
            composed_prompt.estimated_tokens,
            diag_codes,
            sev_counts["error"],
            sev_counts["warning"],
            sev_counts["info"],
        )
    elif effective_hash is not None:
        log.info(
            "ai composer audit purpose=%s composition_hash=%s prompt_mode=hash_only",
            purpose,
            effective_hash,
        )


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
    user: User | None,
    *,
    purpose: str,
    system: str = "",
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
    composed_prompt: ComposedPrompt | None = None,
    composition_hash: str | None = None,
) -> Envelope:
    s = get_settings()
    warnings = list(warnings or [])
    effective_system, effective_hash = _resolve_prompt_inputs(system, composed_prompt, composition_hash)
    _log_composer_audit(purpose, composed_prompt, effective_hash)
    uid = user.id if user is not None else None
    scope = str(uid) if (user_scoped and uid is not None) else ("guest" if user_scoped else "")
    key = "ai:" + _key(purpose, {"data": data, "in": user_input}, task, scope, composition_hash=effective_hash)

    if regenerate:  # explicit re-run: allowed, but not in a tight loop
        cd = f"aicd:{uid if uid is not None else 'guest'}:{key}"
        if cache_get(cd):
            raise HTTPException(429, f"Please wait {s.ai_regenerate_cooldown_seconds} seconds before regenerating this analysis.")
        cache_set(cd, {"t": 1}, s.ai_regenerate_cooldown_seconds)
    else:
        hit = cache_get(key)
        if hit:
            env = Envelope.model_validate(hit)
            env.meta.cached = True
            return env

    check_budget(db, uid)
    payload = {"task": task, "data": data}
    if user_input is not None:
        payload["user_input"] = user_input
    messages = [{"role": "system", "content": effective_system}, {"role": "user", "content": json.dumps(payload, default=str, ensure_ascii=False)}]
    llm = get_llm()
    out: BaseModel | None = None
    last_result = None
    effective_max_tokens = min(max_tokens, s.llm_max_output_tokens)
    for attempt in range(2):  # the second try carries the validation error back to the model
        try:
            last_result = llm.chat(messages, json_mode=True, temperature=0.2, max_tokens=effective_max_tokens)
        except LLMError as e:
            raise _provider_error(e) from None
        record(db, uid, purpose, last_result)  # every paid call is accounted for, valid or not
        stage = "parsing"
        parsed_raw: dict | None = None
        try:
            parsed_raw = parse_json_object(last_result.text)
            stage = "schema_validation"
            out = schema.model_validate(_coerce_for_schema(parsed_raw, schema))
            if hasattr(out, "overview") and not str(getattr(out, "overview", "")).strip():
                stage = "empty_overview"
                raise OutputError("overview field was empty")
            break
        except (OutputError, ValidationError) as e:
            resp_text = last_result.text or ""
            err_str = str(e)
            if isinstance(e, ValidationError):
                parse_cat = "schema_validation"
                details = "; ".join(f"{'.'.join(map(str, x['loc']))} [{x['type']}]: {x['msg']}" for x in e.errors())
            elif "empty response" in err_str:
                parse_cat = "empty"
                details = err_str
            elif "no JSON object" in err_str:
                parse_cat = "no_json_object"
                details = err_str
            elif "not valid JSON" in err_str or "not a JSON object" in err_str:
                parse_cat = "invalid_json"
                details = err_str
            elif stage == "empty_overview":
                parse_cat = "empty_overview"
                details = err_str
            else:
                parse_cat = "output_error"
                details = err_str
            ov_raw_type = (
                type(parsed_raw["overview"]).__name__
                if isinstance(parsed_raw, dict) and "overview" in parsed_raw
                else ("missing" if isinstance(parsed_raw, dict) else "unparsed")
            )
            log.warning(
                "ai output rejected purpose=%s provider=%s model=%s attempt=%d stage=%s parse_error_category=%s "
                "overview_raw_type=%s response_length=%d completion_tokens=%d max_tokens=%d done=%s done_reason=%s "
                "has_open_brace=%s has_close_brace=%s error_type=%s details=%s",
                purpose, last_result.provider, last_result.model, attempt + 1, stage, parse_cat,
                ov_raw_type, len(resp_text), last_result.completion_tokens, effective_max_tokens,
                last_result.done, last_result.done_reason, "{" in resp_text, "}" in resp_text,
                type(e).__name__, details[:400],
            )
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
