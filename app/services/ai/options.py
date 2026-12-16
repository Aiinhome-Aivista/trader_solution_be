"""Options chain insights. Every metric is computed deterministically here; AI output is strictly verified."""
import json
import logging
import re
import statistics
import time
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.llm import LLMError, get_llm
from app.llm.prompts import build
from app.llm.verify import unverified_numbers
from app.models import User
from app.schemas.ai_insights import Confidence, Envelope, OptionsInsights, OptionsRequest
from app.services import market_service as ms
from app.services.ai import runtime
from app.services.ai.common import age_warning, iso, prune, valid_symbol

log = logging.getLogger("app.ai.options")

PROMPT = build(
    """Explain the option chain for data.underlying using ONLY data.expirations[*].metrics (and data.underlying_price). Cover:
- summary: Market Overview & Overall Conclusion (state positioning and volatility neutrally; if evidence is inconclusive, say so explicitly).
- put_call_positioning: Put/Call Positioning based ONLY on put_call_oi_ratio and put_call_volume_ratio.
  CRITICAL: Higher put OI/volume indicates put-heavy concentration or activity, NOT automatically bearish sentiment. Higher call OI/volume is NOT automatically bullish. PCR > 1 or PCR < 1 alone does NOT establish market direction because options data does not show whether contracts were bought or sold.
- oi_concentration: Highest call and put OI strikes and their distance from data.underlying_price (do NOT call distant strikes "near current price").
- iv_observations: ATM IV, IV skew (iv_skew_pct = put IV minus call IV), and IV distribution (min/median/max).
- liquidity: Near-the-money bid/ask spreads, share_missing_bid_ask_pct, total volume, and open interest.
- volume_vs_oi: Strikes where volume exceeds open interest and total_volume_to_oi_ratio.
- expiration_notes: Calendar days and trading days to expiry (and compare expirations if multiple are provided).
- risk_and_volatility: Risk assessment of IV level, skew, and expiration proximity as possibilities, never predictions.
- data_caveats: Missing OI/IV/bid-ask, delayed snapshot, thin chain, or inconclusive evidence.

STRICT RULES:
1. Never invent numbers, strike prices, percentages, ratios, or volumes.
2. Never recalculate metrics already provided; quote numbers exactly as given.
3. Never describe a metric as high/low without quoting the provided value or threshold.
4. Never claim bullish/bearish direction from PCR or OI alone.""",
    """{"summary": "...", "put_call_positioning": ["..."], "oi_concentration": ["..."], "iv_observations": ["..."], "liquidity": ["..."],
 "volume_vs_oi": ["..."], "expiration_notes": ["..."], "risk_and_volatility": ["..."], "data_caveats": ["..."],
 "confidence": "High|Medium|Low"}""",
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _num(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
        return f if f == f else None  # reject NaN
    except (TypeError, ValueError):
        return None


def normalize_and_dedupe_contracts(items: list[dict]) -> tuple[list[dict], int, int]:
    """Filter invalid contracts (missing side or non-positive strike) and deduplicate by (optionType, strike, expiration)."""
    valid: list[dict] = []
    invalid_count = 0
    seen: dict[tuple[str, float, int], dict] = {}
    dup_count = 0

    for raw in items:
        side = str(raw.get("optionType") or "").lower().strip()
        strike = _num(raw.get("strike"))
        if side not in ("call", "put") or strike is None or strike <= 0:
            invalid_count += 1
            continue
        exp = int(raw.get("expiration") or 0)
        oi = _num(raw.get("openInterest"))
        vol = _num(raw.get("volume"))
        iv = _num(raw.get("impliedVolatility"))
        bid = _num(raw.get("bid"))
        ask = _num(raw.get("ask"))
        clean = {
            **raw,
            "optionType": side,
            "strike": strike,
            "expiration": exp,
            "openInterest": int(oi) if (oi is not None and oi >= 0) else None,
            "volume": int(vol) if (vol is not None and vol >= 0) else None,
            "impliedVolatility": iv if (iv is not None and iv > 0) else None,
            "bid": bid if (bid is not None and bid >= 0) else None,
            "ask": ask if (ask is not None and ask >= 0) else None,
        }
        key = (side, strike, exp)
        if key in seen:
            dup_count += 1
            prev = seen[key]
            # Keep the duplicate with richer quote/OI coverage
            prev_score = sum(1 for k in ("openInterest", "volume", "impliedVolatility", "bid", "ask") if prev.get(k) is not None)
            new_score = sum(1 for k in ("openInterest", "volume", "impliedVolatility", "bid", "ask") if clean.get(k) is not None)
            if new_score > prev_score:
                seen[key] = clean
            continue
        seen[key] = clean
        valid.append(clean)

    return list(seen.values()), invalid_count, dup_count


def _trading_days_between(start_ts: float, end_ts: int) -> int:
    if end_ts <= start_ts:
        return 0
    start_d = datetime.fromtimestamp(start_ts, tz=UTC).date()
    end_d = datetime.fromtimestamp(end_ts, tz=UTC).date()
    days = 0
    cur = start_d + timedelta(days=1)
    while cur <= end_d:
        if cur.weekday() < 5:
            days += 1
        cur += timedelta(days=1)
    return days


def _top(rows: list[dict], key: str, n: int = 5) -> list[dict]:
    return sorted((r for r in rows if (r.get(key) or 0) > 0), key=lambda r: (-r[key], r["strike"]))[:n]


def _sum_if_any(xs: list[dict], key: str) -> int | None:
    vals = [x[key] for x in xs if x.get(key) is not None]
    return int(sum(vals)) if vals else None


# The market provider already reports implied volatility in percent (e.g. 31.5), so no scaling here.
def chain_metrics(items: list[dict], price: float | None, expiry_ts: int | None, *, now_ts: float | None = None) -> dict:
    clean_items, invalid_count, dup_count = normalize_and_dedupe_contracts(items)
    calls = [c for c in clean_items if c["optionType"] == "call"]
    puts = [c for c in clean_items if c["optionType"] == "put"]
    ratio = lambda a, b: round(a / b, 3) if (a is not None and b is not None and b > 0) else None  # noqa: E731

    call_oi = _sum_if_any(calls, "openInterest")
    put_oi = _sum_if_any(puts, "openInterest")
    total_oi = (call_oi or 0) + (put_oi or 0) if (call_oi is not None or put_oi is not None) else None

    call_vol = _sum_if_any(calls, "volume")
    put_vol = _sum_if_any(puts, "volume")
    total_vol = (call_vol or 0) + (put_vol or 0) if (call_vol is not None or put_vol is not None) else None

    top_calls = [{"strike": r["strike"], "open_interest": r["openInterest"]} for r in _top(calls, "openInterest")]
    top_puts = [{"strike": r["strike"], "open_interest": r["openInterest"]} for r in _top(puts, "openInterest")]

    n_total = max(len(clean_items), 1)
    missing_bid_ask = sum(1 for x in clean_items if not (x.get("bid") is not None and x.get("ask") is not None and x["ask"] >= x["bid"] > 0))
    missing_oi = sum(1 for x in clean_items if x.get("openInterest") is None)
    missing_vol = sum(1 for x in clean_items if x.get("volume") is None)
    missing_iv = sum(1 for x in clean_items if x.get("impliedVolatility") is None)

    m: dict = {
        "contracts": len(clean_items),
        "calls": len(calls),
        "puts": len(puts),
        "invalid_contracts_filtered": invalid_count,
        "duplicate_contracts_removed": dup_count,
        "call_open_interest": call_oi,
        "put_open_interest": put_oi,
        "total_open_interest": total_oi,
        "put_call_oi_ratio": ratio(put_oi, call_oi),
        "call_volume": call_vol,
        "put_volume": put_vol,
        "total_volume": total_vol,
        "put_call_volume_ratio": ratio(put_vol, call_vol),
        "total_volume_to_oi_ratio": ratio(total_vol, total_oi),
        "highest_call_oi_strike": top_calls[0] if top_calls else None,
        "highest_put_oi_strike": top_puts[0] if top_puts else None,
        "top_call_oi_strikes": top_calls,
        "top_put_oi_strikes": top_puts,
        "share_missing_open_interest_pct": round(missing_oi / n_total * 100, 1),
        "share_missing_volume_pct": round(missing_vol / n_total * 100, 1),
        "share_missing_iv_pct": round(missing_iv / n_total * 100, 1),
        "share_missing_bid_ask_pct": round(missing_bid_ask / n_total * 100, 1),
    }

    ref_now = time.time() if now_ts is None else now_ts
    if expiry_ts:
        cal_days = max(round((expiry_ts - ref_now) / 86400, 1), 0.0)
        m["days_to_expiry"] = cal_days
        m["calendar_days_to_expiry"] = cal_days
        m["trading_days_to_expiry"] = _trading_days_between(ref_now, expiry_ts)

    all_ivs = [x["impliedVolatility"] for x in clean_items if x.get("impliedVolatility") is not None]
    if all_ivs:
        m["iv_distribution"] = {
            "min_iv_pct": round(min(all_ivs), 1),
            "median_iv_pct": round(statistics.median(all_ivs), 1),
            "max_iv_pct": round(max(all_ivs), 1),
        }

    ivs = [x for x in clean_items if x.get("impliedVolatility") is not None and (x.get("openInterest") or 0) > 0]
    if ivs:
        m["highest_iv_strikes_with_oi"] = [
            {
                "type": r["optionType"],
                "strike": r["strike"],
                "iv_pct": round(r["impliedVolatility"], 1),
                "open_interest": r["openInterest"],
            }
            for r in sorted(ivs, key=lambda r: -r["impliedVolatility"])[:5]
        ]
        civ = [x["impliedVolatility"] for x in ivs if x["optionType"] == "call"]
        piv = [x["impliedVolatility"] for x in ivs if x["optionType"] == "put"]
        med_c = round(statistics.median(civ), 1) if civ else None
        med_p = round(statistics.median(piv), 1) if piv else None
        m["median_call_iv_pct"] = med_c
        m["median_put_iv_pct"] = med_p
        if med_c is not None and med_p is not None:
            m["iv_skew_pct"] = round(med_p - med_c, 1)

    if price and price > 0:
        near = [x for x in clean_items if abs(x["strike"] / price - 1) <= 0.05]
        quoted = [x for x in near if x.get("bid") is not None and x.get("ask") is not None and x["ask"] >= x["bid"] > 0]
        spread_pct = (
            round(statistics.median([(x["ask"] - x["bid"]) / ((x["ask"] + x["bid"]) / 2) * 100 for x in quoted]), 1)
            if quoted
            else None
        )
        m["near_the_money"] = prune({
            "range": "strikes within 5% of the underlying price",
            "contracts": len(near),
            "quoted_contracts": len(quoted),
            "volume": _sum_if_any(near, "volume"),
            "open_interest": _sum_if_any(near, "openInterest"),
            "median_bid_ask_spread_pct": spread_pct,
            "share_with_zero_or_missing_bid_pct": (
                round(sum(1 for x in near if not x.get("bid")) / max(len(near), 1) * 100, 1) if near else None
            ),
        })
        min_dist = min((abs(x["strike"] - price) for x in clean_items), default=None)
        atm = [x for x in clean_items if min_dist is not None and abs(x["strike"] - price) == min_dist]
        if atm:
            m["atm_strike"] = atm[0]["strike"]
        aiv = [x["impliedVolatility"] for x in atm if x.get("impliedVolatility") is not None]
        aciv = [x["impliedVolatility"] for x in atm if x["optionType"] == "call" and x.get("impliedVolatility") is not None]
        apiv = [x["impliedVolatility"] for x in atm if x["optionType"] == "put" and x.get("impliedVolatility") is not None]
        if aiv:
            m["atm_iv_pct"] = round(sum(aiv) / len(aiv), 1)
        if aciv:
            m["atm_call_iv_pct"] = round(sum(aciv) / len(aciv), 1)
        if apiv:
            m["atm_put_iv_pct"] = round(sum(apiv) / len(apiv), 1)

    m["strikes_where_volume_exceeds_open_interest"] = [
        {"type": r["optionType"], "strike": r["strike"], "volume": r["volume"], "open_interest": r["openInterest"]}
        for r in sorted(
            (x for x in clean_items if (x.get("volume") or 0) > 0 and (x.get("openInterest") or 0) > 0 and x["volume"] > x["openInterest"]),
            key=lambda x: -x["volume"],
        )[:5]
    ]
    return prune(m)


def assess_data_quality(
    expirations: list[dict],
    as_of_ts: int | None,
    *,
    now_ts: float | None = None,
) -> tuple[Confidence, str, str, dict]:
    """Independent deterministic assessment: (confidence, source_data_quality, liquidity_assessment, factors)."""
    ref_now = time.time() if now_ts is None else now_ts
    m = expirations[0]["metrics"] if expirations else {}
    contracts = m.get("contracts", 0)
    missing_oi = m.get("share_missing_open_interest_pct", 100.0)
    missing_vol = m.get("share_missing_volume_pct", 100.0)
    missing_iv = m.get("share_missing_iv_pct", 100.0)
    missing_ba = m.get("share_missing_bid_ask_pct", 100.0)
    total_vol = m.get("total_volume") or 0
    total_oi = m.get("total_open_interest") or 0
    ntm = m.get("near_the_money") or {}
    spread = ntm.get("median_bid_ask_spread_pct")
    ntm_quoted = ntm.get("quoted_contracts", 0)

    stale = bool(not as_of_ts or (ref_now - as_of_ts) > 4 * 86400)
    freshness_ok = bool(as_of_ts and (ref_now - as_of_ts) <= 86400)

    if contracts == 0 or (missing_ba >= 90 and total_vol == 0):
        liquidity_assessment = "Insufficient data"
    elif total_oi >= 500 and total_vol >= 50 and (spread is None or spread <= 12.0) and missing_ba <= 45 and ntm_quoted >= 2:
        liquidity_assessment = "Adequate"
    else:
        liquidity_assessment = "Limited"

    if contracts < 12 or missing_oi > 40 or missing_iv > 50 or missing_ba > 65 or stale or m.get("total_open_interest") is None:
        source_quality = "Poor"
    elif contracts >= 30 and missing_oi <= 15 and missing_iv <= 25 and missing_ba <= 35 and freshness_ok:
        source_quality = "Good"
    else:
        source_quality = "Moderate"

    if source_quality == "Poor" or liquidity_assessment == "Insufficient data":
        confidence: Confidence = "Low"
    elif source_quality == "Good" and liquidity_assessment == "Adequate":
        confidence = "High"
    else:
        confidence = "Medium"

    factors = {
        "freshness": "stale" if stale else ("recent" if freshness_ok else "delayed"),
        "contracts": contracts,
        "missing_bid_ask_pct": missing_ba,
        "missing_iv_pct": missing_iv,
        "missing_oi_pct": missing_oi,
        "missing_volume_pct": missing_vol,
        "liquidity": liquidity_assessment.lower(),
    }
    return confidence, source_quality, liquidity_assessment, factors


def compute_confidence(
    expirations: list[dict],
    as_of_ts: int | None,
    *,
    now_ts: float | None = None,
) -> tuple[Confidence, dict]:
    conf, _, _, factors = assess_data_quality(expirations, as_of_ts, now_ts=now_ts)
    return conf, factors


def _detect_contradiction(text: str, metrics: dict, price: float | None = None) -> str | None:
    low = text.lower()
    pc_oi = metrics.get("put_call_oi_ratio")
    if isinstance(pc_oi, (int, float)):
        if pc_oi > 1.15 and ("call open interest exceeds put" in low or "calls outnumber puts in open interest" in low):
            return "contradicts put-heavy open interest ratio"
        if pc_oi < 0.85 and ("put open interest exceeds call" in low or "puts outnumber calls in open interest" in low):
            return "contradicts call-heavy open interest ratio"
    pc_vol = metrics.get("put_call_volume_ratio")
    if isinstance(pc_vol, (int, float)):
        if pc_vol > 1.15 and ("call volume exceeds put" in low or "more call volume than put" in low):
            return "contradicts put-heavy volume ratio"
        if pc_vol < 0.85 and ("put volume exceeds call" in low or "more put volume than call" in low):
            return "contradicts call-heavy volume ratio"
    skew = metrics.get("iv_skew_pct")
    if isinstance(skew, (int, float)):
        if skew > 1.0 and ("call iv is higher than put" in low or "calls carry higher implied volatility than puts" in low):
            return "contradicts positive put-minus-call IV skew"
        if skew < -1.0 and ("put iv is higher than call" in low or "puts carry higher implied volatility than calls" in low):
            return "contradicts negative put-minus-call IV skew"
    if any(p in low for p in ("guaranteed", "certain to rally", "certain to fall", "will definitely")):
        return "contains unsupported directional certainty"
    if any(p in low for p in ("indicates bearish sentiment", "signals bearish direction", "indicates bullish sentiment", "signals bullish direction")) and "not " not in low:
        return "infers directional sentiment from PCR/OI alone"
    return None


def _sanitize_text(text: str, facts: dict, metrics: dict, price: float | None = None) -> tuple[str, list[str], list[str]]:
    kept: list[str] = []
    removed_nums: list[str] = []
    contradictions: list[str] = []
    for sent in _SENTENCE_SPLIT.split(text.strip()):
        s = sent.strip()
        if not s:
            continue
        bad = unverified_numbers(s, facts)
        if bad:
            removed_nums.extend(bad)
            continue
        contra = _detect_contradiction(s, metrics, price)
        if contra:
            contradictions.append(contra)
            continue
        kept.append(s)
    return " ".join(kept), list(dict.fromkeys(removed_nums)), list(dict.fromkeys(contradictions))


def _deterministic_fallback(data: dict) -> OptionsInsights:
    exp = data["expirations"][0]
    m = exp["metrics"]
    dte = m.get("calendar_days_to_expiry")
    tdte = m.get("trading_days_to_expiry")
    top_c = m.get("highest_call_oi_strike")
    top_p = m.get("highest_put_oi_strike")
    pc_oi = m.get("put_call_oi_ratio")
    pc_vol = m.get("put_call_volume_ratio")

    pos_lines = []
    if pc_oi is not None:
        pos_lines.append(
            f"Put/Call Open Interest ratio is {pc_oi} ({m.get('put_open_interest', 0)} puts vs {m.get('call_open_interest', 0)} calls); "
            "open interest concentration alone does not establish market direction."
        )
    if pc_vol is not None:
        pos_lines.append(
            f"Put/Call Volume ratio is {pc_vol} ({m.get('put_volume', 0)} puts vs {m.get('call_volume', 0)} calls); "
            "volume does not distinguish buyer-initiated from seller-initiated trades."
        )

    oi_lines = []
    if top_c:
        oi_lines.append(f"Highest call OI is at strike {top_c['strike']} ({top_c['open_interest']} contracts).")
    if top_p:
        oi_lines.append(f"Highest put OI is at strike {top_p['strike']} ({top_p['open_interest']} contracts).")

    iv_lines = []
    if m.get("atm_iv_pct") is not None:
        iv_lines.append(f"ATM implied volatility is {m['atm_iv_pct']}%.")
    if m.get("iv_skew_pct") is not None:
        iv_lines.append(f"Median put-minus-call IV skew is {m['iv_skew_pct']}%.")

    ntm = m.get("near_the_money") or {}
    liq_lines = [
        f"Chain has {m.get('contracts', 0)} valid contracts with {m.get('share_missing_bid_ask_pct', 0)}% missing valid bid/ask quotes."
    ]
    if ntm.get("median_bid_ask_spread_pct") is not None:
        liq_lines.append(f"Near-the-money median bid/ask spread is {ntm['median_bid_ask_spread_pct']}%.")

    exp_lines = [
        f"Selected expiration {exp['expiration_date']}"
        + (f" has {dte} calendar days ({tdte} trading days) to expiry." if dte is not None else ".")
    ]

    return OptionsInsights(
        summary=(
            f"Deterministic summary for {data['underlying']} ({exp['expiration_date']}): "
            f"{m.get('contracts', 0)} contracts analyzed; AI narrative was replaced after strict verification."
        ),
        put_call_positioning=pos_lines or ["Insufficient open interest or volume data to assess put/call ratios."],
        oi_concentration=oi_lines or ["No strike-level open interest concentration available."],
        iv_observations=iv_lines or ["Implied volatility data is unavailable for this expiration."],
        liquidity=liq_lines,
        volume_vs_oi=(
            [
                f"Strike {x['strike']} ({x['type']}) has volume {x['volume']} exceeding OI {x['open_interest']}."
                for x in m.get("strikes_where_volume_exceeds_open_interest", [])[:3]
            ]
            or ["No contracts show trading volume exceeding open interest."]
        ),
        expiration_notes=exp_lines,
        risk_and_volatility=["Implied volatility reflects quoted option premiums and does not predict price direction."],
        data_caveats=["AI output failed strict verification; displaying deterministic chain metrics only."],
        confidence="Low",
    )


def verify_and_sanitize(
    out: OptionsInsights,
    data: dict,
    *,
    confidence: Confidence,
) -> tuple[OptionsInsights, list[str], str]:
    """Reject unsupported numbers and contradictory claims; return (sanitized, warnings, verification_status)."""
    first_metrics = data["expirations"][0]["metrics"]
    price = data.get("underlying_price")
    facts = {"underlying_price": price, "expirations": data["expirations"]}
    removed_nums: list[str] = []
    contradictions: list[str] = []

    clean_summary, s_nums, s_contra = _sanitize_text(out.summary, facts, first_metrics, price)
    removed_nums.extend(s_nums)
    contradictions.extend(s_contra)

    list_fields = (
        "put_call_positioning",
        "oi_concentration",
        "iv_observations",
        "liquidity",
        "volume_vs_oi",
        "expiration_notes",
        "risk_and_volatility",
        "data_caveats",
    )
    updates: dict = {"confidence": confidence}
    for field in list_fields:
        kept_items: list[str] = []
        for item in getattr(out, field):
            cleaned, nums, contra = _sanitize_text(item, facts, first_metrics, price)
            removed_nums.extend(nums)
            contradictions.extend(contra)
            if cleaned:
                kept_items.append(cleaned)
        updates[field] = kept_items

    warns: list[str] = []
    if removed_nums:
        uniq = list(dict.fromkeys(removed_nums))
        warns.append(f"Removed unverified figure(s) from AI output: {', '.join(uniq[:8])}.")
        log.warning("options ai unverified figures removed=%s", uniq[:8])
    if contradictions:
        uniq_c = list(dict.fromkeys(contradictions))
        warns.append(f"Removed contradictory AI statement(s): {'; '.join(uniq_c[:4])}.")
        log.warning("options ai contradictions removed=%s", uniq_c[:4])

    if not clean_summary:
        fb = _deterministic_fallback(data).model_copy(update={"confidence": confidence})
        warns.append("AI summary failed verification; showing deterministic summary instead.")
        return fb, warns, "Failed"

    updates["summary"] = clean_summary
    status = "Partially verified" if (removed_nums or contradictions) else "Verified"
    return out.model_copy(update=updates), warns, status


def _controlled_regenerate(data: dict, invalid_warns: list[str]) -> OptionsInsights | None:
    """Attempt one controlled regeneration with explicit invalid-claim feedback."""
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": json.dumps({"task": "Options chain insights", "data": data}, default=str)},
        {
            "role": "user",
            "content": (
                "Previous draft failed strict verification: "
                + " ".join(invalid_warns)
                + " Regenerate valid JSON using ONLY numbers present in data.expirations[*].metrics and data.underlying_price."
            ),
        },
    ]
    try:
        res = get_llm().chat(messages, json_mode=True, temperature=0.1, max_tokens=1600)
        return OptionsInsights.model_validate(runtime.parse_json_object(res.text))
    except (LLMError, runtime.OutputError, ValidationError):
        return None


def _fetch(und: str, exp: int | None):
    try:
        return ms.get_options_chain(und, expiration=exp, page_size=5000)
    except ms.UpstreamError:
        raise HTTPException(502, "Options data provider unavailable") from None
    except Exception:  # noqa: BLE001 - provider raises assorted errors for unknown underlyings
        raise HTTPException(404, "No options chain is available for this underlying.") from None


def insights(db: Session, user: User | None, body: OptionsRequest) -> Envelope[OptionsInsights]:
    und = valid_symbol(body.underlying)
    first = _fetch(und, body.expiration)
    if not first.items:
        raise HTTPException(404, "The selected expiration has no contracts.")
    exps = [first]
    for e in [x for x in body.compare_expirations if x != first.selectedExpiration][:2]:
        exps.append(_fetch(und, e))

    warns = []
    if first.dataKind != "live":
        warns.append(f"Options data is {first.dataKind} ({first.source}); open interest is typically end-of-previous-day.")
    if (w := age_warning(first.asOf, 4 * 86400, "The options snapshot")):
        warns.append(w)

    data = {
        "underlying": und,
        "underlying_price": first.underlyingPrice,
        "currency": first.currency,
        "data_kind": first.dataKind,
        "futures_note": "No futures contract or term-structure data is available to this analysis.",
        "expirations": [
            {
                "expiration_date": c.items[0].expiryDate,
                "metrics": chain_metrics([i.model_dump() for i in c.items], c.underlyingPrice, c.selectedExpiration),
            }
            for c in exps
        ],
    }
    for e in data["expirations"]:
        if e["metrics"].get("share_missing_open_interest_pct", 0) > 30:
            warns.append(f"Open interest is missing for many contracts at {e['expiration_date']}; ratios may be unreliable.")
        if e["metrics"].get("share_missing_bid_ask_pct", 0) > 40:
            warns.append(f"Bid/ask quotes are missing for {e['metrics']['share_missing_bid_ask_pct']}% of contracts at {e['expiration_date']}.")
        if e["metrics"]["contracts"] < 20:
            warns.append(f"The {e['expiration_date']} chain is thin ({e['metrics']['contracts']} contracts).")

    conf, source_quality, liquidity_assessment, conf_factors = assess_data_quality(data["expirations"], first.asOf)
    ver_holder = {"status": "Verified"}

    def _post(out: OptionsInsights, d: dict) -> tuple[OptionsInsights, list[str]]:
        cleaned, v_warns, v_status = verify_and_sanitize(out, d, confidence=conf)
        if v_status != "Verified":
            regen = _controlled_regenerate(d, v_warns)
            if regen is not None:
                cleaned2, v_warns2, v_status2 = verify_and_sanitize(regen, d, confidence=conf)
                if v_status2 == "Verified" or (v_status == "Failed" and v_status2 != "Failed"):
                    cleaned, v_warns, v_status = cleaned2, v_warns2, v_status2
        ver_holder["status"] = v_status
        return cleaned, v_warns

    env = runtime.run(
        db,
        user,
        purpose="options_insights",
        system=PROMPT,
        task="Options chain insights",
        data=data,
        schema=OptionsInsights,
        data_ts=iso(first.asOf),
        sources=[f"Options chain: {first.source}"],
        warnings=warns,
        max_tokens=1700,
        regenerate=body.regenerate,
        ttl=300,
        post=_post,
        computed={
            "underlying_price": first.underlyingPrice,
            "expirations": data["expirations"],
            "confidence_factors": conf_factors,
            "source_data_quality": source_quality,
            "liquidity_assessment": liquidity_assessment,
            "verification_status": ver_holder["status"],
            "verified": ver_holder["status"] == "Verified",
        },
    )
    env.meta.confidence = conf
    env.result["confidence"] = conf
    if env.data is not None:
        env.data["verification_status"] = ver_holder["status"]
        env.data["verified"] = ver_holder["status"] == "Verified"
    return env
