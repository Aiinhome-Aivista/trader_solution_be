"""Options chain insights. Every metric is computed here from the live chain; the model only reads them."""
import statistics
import time

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import Envelope, OptionsInsights, OptionsRequest
from app.services import market_service as ms
from app.services.ai import runtime
from app.services.ai.common import age_warning, iso, prune, valid_symbol

PROMPT = build(
    """Explain the option chain for data.underlying using ONLY data.expirations[*].metrics (and data.underlying_price). Cover:
put_call_positioning (open-interest and volume put/call ratios), oi_concentration (strikes with the largest call and put open
interest), iv_observations (highest-IV strikes, ATM IV, call vs put IV), liquidity (near-the-money spreads, zero-bid share, volume,
open interest), volume_vs_oi (strikes where volume exceeds open interest), expiration_notes (days to expiry; if several expirations
are present, compare them), risk_and_volatility (what the IV level and skew may indicate, as possibilities). Report ratios exactly as
given. Do NOT claim to know institutional positioning, dealer/market-maker intent, or future price direction: open interest alone
does not reveal who is long or short. Put every incompleteness (missing OI/IV, delayed data, thin chain) in data_caveats.""",
    """{"summary": "...", "put_call_positioning": ["..."], "oi_concentration": ["..."], "iv_observations": ["..."], "liquidity": ["..."],
 "volume_vs_oi": ["..."], "expiration_notes": ["..."], "risk_and_volatility": ["..."], "data_caveats": ["..."],
 "confidence": "High|Medium|Low"}""",
)


def _top(rows: list[dict], key: str, n: int = 5) -> list[dict]:
    return sorted((r for r in rows if r.get(key)), key=lambda r: -r[key])[:n]


# The market provider already reports implied volatility in percent (e.g. 31.5), so no scaling here.
def chain_metrics(items: list[dict], price: float | None, expiry_ts: int | None) -> dict:
    calls = [c for c in items if c["optionType"] == "call"]
    puts = [c for c in items if c["optionType"] == "put"]
    oi = lambda xs: sum(x.get("openInterest") or 0 for x in xs)  # noqa: E731
    vol = lambda xs: sum(x.get("volume") or 0 for x in xs)  # noqa: E731
    ratio = lambda a, b: round(a / b, 3) if b else None  # noqa: E731
    m: dict = {
        "contracts": len(items), "calls": len(calls), "puts": len(puts),
        "call_open_interest": oi(calls), "put_open_interest": oi(puts), "put_call_oi_ratio": ratio(oi(puts), oi(calls)),
        "call_volume": vol(calls), "put_volume": vol(puts), "put_call_volume_ratio": ratio(vol(puts), vol(calls)),
        "top_call_oi_strikes": [{"strike": r["strike"], "open_interest": r["openInterest"]} for r in _top(calls, "openInterest")],
        "top_put_oi_strikes": [{"strike": r["strike"], "open_interest": r["openInterest"]} for r in _top(puts, "openInterest")],
        "share_missing_open_interest_pct": round(sum(1 for x in items if x.get("openInterest") is None) / max(len(items), 1) * 100, 1),
        "share_missing_iv_pct": round(sum(1 for x in items if not x.get("impliedVolatility")) / max(len(items), 1) * 100, 1),
    }
    if expiry_ts:
        m["days_to_expiry"] = max(round((expiry_ts - time.time()) / 86400, 1), 0)
    ivs = [x for x in items if x.get("impliedVolatility") and x["impliedVolatility"] > 0 and (x.get("openInterest") or 0) > 0]
    if ivs:
        m["highest_iv_strikes_with_oi"] = [{"type": r["optionType"], "strike": r["strike"], "iv_pct": round(r["impliedVolatility"], 1),
                                            "open_interest": r["openInterest"]} for r in sorted(ivs, key=lambda r: -r["impliedVolatility"])[:5]]
        civ = [x["impliedVolatility"] for x in ivs if x["optionType"] == "call"]
        piv = [x["impliedVolatility"] for x in ivs if x["optionType"] == "put"]
        m["median_call_iv_pct"] = round(statistics.median(civ), 1) if civ else None
        m["median_put_iv_pct"] = round(statistics.median(piv), 1) if piv else None
    if price:
        near = [x for x in items if abs(x["strike"] / price - 1) <= 0.05]
        quoted = [x for x in near if x.get("bid") and x.get("ask") and x["ask"] >= x["bid"] > 0]
        m["near_the_money"] = prune({
            "range": "strikes within 5% of the underlying price", "contracts": len(near), "volume": vol(near), "open_interest": oi(near),
            "median_bid_ask_spread_pct": round(statistics.median([(x["ask"] - x["bid"]) / ((x["ask"] + x["bid"]) / 2) * 100 for x in quoted]), 1)
            if quoted else None,
            "share_with_zero_or_missing_bid_pct": round(sum(1 for x in near if not x.get("bid")) / max(len(near), 1) * 100, 1) if near else None,
        })
        atm = sorted(items, key=lambda x: abs(x["strike"] - price))[:2]
        aiv = [x["impliedVolatility"] for x in atm if x.get("impliedVolatility")]
        if aiv:
            m["atm_iv_pct"] = round(sum(aiv) / len(aiv), 1)
    m["strikes_where_volume_exceeds_open_interest"] = [
        {"type": r["optionType"], "strike": r["strike"], "volume": r["volume"], "open_interest": r["openInterest"]}
        for r in sorted((x for x in items if x.get("volume") and x.get("openInterest") and x["volume"] > x["openInterest"]),
                        key=lambda x: -x["volume"])[:5]]
    return prune(m)


def _fetch(und: str, exp: int | None):
    try:
        return ms.get_options_chain(und, expiration=exp, page_size=5000)
    except ms.UpstreamError:
        raise HTTPException(502, "Options data provider unavailable") from None
    except Exception:  # noqa: BLE001 - provider raises assorted errors for unknown underlyings
        raise HTTPException(404, "No options chain is available for this underlying.") from None


def insights(db: Session, user: User, body: OptionsRequest) -> Envelope[OptionsInsights]:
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
    data = {"underlying": und, "underlying_price": first.underlyingPrice, "currency": first.currency,
            "data_kind": first.dataKind, "futures_note": "No futures contract or term-structure data is available to this analysis.",
            "expirations": [{"expiration_date": c.items[0].expiryDate, "metrics": chain_metrics([i.model_dump() for i in c.items],
                             c.underlyingPrice, c.selectedExpiration)} for c in exps]}
    for e in data["expirations"]:
        if e["metrics"].get("share_missing_open_interest_pct", 0) > 30:
            warns.append(f"Open interest is missing for many contracts at {e['expiration_date']}; ratios may be unreliable.")
        if e["metrics"]["contracts"] < 20:
            warns.append(f"The {e['expiration_date']} chain is thin ({e['metrics']['contracts']} contracts).")
    return runtime.run(db, user, purpose="options_insights", system=PROMPT, task="Options chain insights", data=data, schema=OptionsInsights,
                       data_ts=iso(first.asOf), sources=[f"Options chain: {first.source}"], warnings=warns, max_tokens=1700,
                       regenerate=body.regenerate, ttl=300, computed={"underlying_price": first.underlyingPrice, "expirations": data["expirations"]})
