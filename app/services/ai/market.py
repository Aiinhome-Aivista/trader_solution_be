"""Dashboard Market Pulse and the Market Intelligence page: grounded in live quotes, existing news and events."""
import json
import logging
import math
import re
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.llm import LLMError, get_llm
from app.llm.prompts import build
from app.llm.verify import unverified_numbers
from app.models import User
from app.schemas.ai_insights import Confidence, Envelope, IntelligenceBriefing, MarketPulse, PulseRequest
from app.services import dividend_service, economic_service, news_service
from app.services import market_service as ms
from app.services.ai import runtime
from app.services.ai.common import age_warning, clean_text, iso, prune, valid_symbol
from app.services.ai.news import _article_data

log = logging.getLogger("app.ai.market")

FLAT_THRESHOLD_PCT = 0.05
MAX_PLAUSIBLE_WEEKLY_PCT = 40.0
MAX_PLAUSIBLE_MONTHLY_PCT = 80.0
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_REL_POS_PHRASE_RE = re.compile(
    r"\b(?:relative\s+(?:performance|strength|resilience)|outperform(?:ed|ing|s|ance)?|"
    r"showed\s+resilience|held\s+up\s+better|performed\s+better\s+than(?:\s+the\s+benchmark)?|relative)\b",
    re.I,
)
_REL_NEG_PHRASE_RE = re.compile(
    r"\b(?:relative\s+(?:performance|weakness)|weaker\s+relative\s+performance|"
    r"underperform(?:ed|ing|s|ance)?|showed\s+weakness|held\s+up\s+worse|"
    r"performed\s+worse\s+than(?:\s+the\s+benchmark)?|lagged\s+(?:the\s+)?benchmark|relative)\b",
    re.I,
)
_THEME_CLAUSE_SPLIT_RE = re.compile(r"(?:[,;]+|\b(?:while|although|though|but|yet)\b)", re.I)
_NEGATION_PREFIX_RE = re.compile(
    r"\b(?:did\s+not|does\s+not|do\s+not|didn't|doesn't|don't|not|never|no|neither|nor|without|failed\s+to|unable\s+to)\b(?:\s+\w+){0,2}\s*$",
    re.I,
)
_NOT_ONLY_PREFIX_RE = re.compile(r"\bnot\s+only\s*$", re.I)
_COORDINATING_SEP_RE = re.compile(r"^(?:,\s*(?:but|yet|and)?|\b(?:but|yet)\b)$", re.I)


def _is_valid_sector_rel(val: object) -> bool:
    """Return True only for finite int/float values (explicitly rejecting bool, NaN, and Inf)."""
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _has_unnegated_rel_phrase(clause: str, pattern: re.Pattern[str]) -> bool:
    """Return True if clause contains a relative-performance phrase not negated by local grammar."""
    for match in pattern.finditer(clause):
        prefix = clause[max(0, match.start() - 28) : match.start()]
        if _NOT_ONLY_PREFIX_RE.search(prefix):
            return True
        if _NEGATION_PREFIX_RE.search(prefix):
            continue
        return True
    return False
_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")
_INTERNAL_METADATA_RE = re.compile(
    r"(?:\b(?:provider_observation|deterministic_calc|verified_fact|validation_status|coverage_status|"
    r"timestamp_provenance|source_status|insufficient_coverage|breadth_direction|partial_coverage|"
    r"approximate_coverage|weight_methodology|traded_value_share_pct|traded_value_share|"
    r"constituent_quotes|sector_id)\b|Yahoo Finance \(constituent quotes\))",
    re.I,
)

INDICES = {
    "^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "^IXIC": "Nasdaq Composite", "^DJI": "Dow Jones",
    "^RUT": "Russell 2000", "^VIX": "VIX", "^FTSE": "FTSE 100", "^GDAXI": "DAX",
    "^N225": "Nikkei 225", "^HSI": "Hang Seng", "^NSEI": "Nifty 50", "^BSESN": "Sensex",
    "^NSEBANK": "NIFTY Bank", "^CNXIT": "NIFTY IT", "^CNXFIN": "NIFTY Financial Services",
    "^NSMIDCP": "NIFTY Midcap 100", "000001.SS": "Shanghai Composite", "^STI": "Straits Times Index",
}
CROSS = {
    "GC=F": "Gold futures", "CL=F": "WTI crude futures", "^TNX": "US 10Y yield index",
    "DX-Y.NYB": "US dollar index", "BTC-USD": "Bitcoin", "EURUSD=X": "EUR/USD",
}

_PSU_BANKS = {"SBIN.NS", "BANKBARODA.NS", "PNB.NS", "CANBK.NS", "UNIONBANK.NS", "INDIANB.NS"}
_PRIVATE_BANKS = {
    "HDFCBANK.NS", "ICICIBANK.NS", "KOTAKBANK.NS", "AXISBANK.NS",
    "INDUSINDBK.NS", "FEDERALBNK.NS", "IDFCFIRSTB.NS", "AUBANK.NS", "BANDHANBNK.NS",
}
_AUCTION_NORM = re.compile(r"\b(high yield|bid-to-cover|tail|allotment|direct|indirect|primary dealer)\b", re.I)
_UK_LABOUR_NORM = re.compile(
    r"\b(claimant count|unemployment rate|ilo unemployment|average earnings|employment change|labour market)\b",
    re.I,
)
_EARNINGS_NORM = re.compile(r"\b(average weekly earnings|earnings ex-bonus|earnings inc bonus|bonuses)\b", re.I)
_MALFORMED_KEY_RE = re.compile(
    r"""(?:"?(?:overview|bullish_themes|bearish_themes|strongest_sectors|weakest_sectors|upcoming_events|limitations|confidence)"?\s*:|\{\s*"|\[\s*")""",
    re.I,
)
_HIGH_RELEVANCE_GLOBAL_MACRO = re.compile(
    r"\b(cpi|inflation|gdp|interest rate|rate decision|fomc|ecb|boe|boj|pboc|rbi|nonfarm|payroll|pmi)\b",
    re.I,
)
_PREDICTION_RE = re.compile(
    r"\b(likely to recover|likely to bounce|bounce back|about to reverse|likely to reverse|likely to continue|"
    r"expected to rebound|poised to recover|poised to rally|set to rebound|will likely (?:rise|fall|recover|decline))\b",
    re.I,
)
_SENTIMENT_CAUSAL_RE = re.compile(
    r"\b(investors are concerned|inflation concerns|fears of inflation|economic growth concerns|growth fears|"
    r"reflecting investor fear|vix (?:rose|fell|climbed|dropped) (?:due to|because|on))\b",
    re.I,
)
_MARKET_TZ = {
    "IN": "Asia/Kolkata",
    "US": "America/New_York",
    "GB": "Europe/London",
    "DE": "Europe/Berlin",
    "JP": "Asia/Tokyo",
    "CN": "Asia/Shanghai",
    "SG": "Asia/Singapore",
}

PULSE = build(
    """Write a daily market pulse from data ONLY.
Focus strictly on the selected universe (data.breadth.universe), its coverage (coverage_pct) and breadth (advancing_pct, declining_pct, breadth_direction), data.indices, data.index_comparison (daily/weekly/monthly kept separate), data.volatility (if present), data.sector_analysis, data.bank_subgroups (if present for NIFTY Bank), data.constituents, data.headlines, and data.upcoming_events:
- overview: 2-3 sentences of clean natural-language prose summarizing data.breadth.universe, index return (only if present in data.indices; never invent one), benchmark return and relative performance in percentage points (if data.index_comparison is present; never confuse negative relative performance with a negative absolute return), breadth_direction and coverage (disclose approximate coverage if data.breadth.approximate_coverage is true; if data.breadth.partial_coverage is true with missing_constituents > 0, explicitly state loaded_constituents of expected_constituents and coverage_pct and never claim full universe coverage, noting breadth percentages use loaded_constituents as denominator), key sector performance (only classify positive returns as positive/bullish and negative returns as negative/bearish), VIX (if present), and relevant upcoming events. NEVER include internal field names, evidence tiers, validation states, source identifiers, or repeated sector labels in overview.
- bullish_themes / bearish_themes: ONLY themes directly backed by positive/negative moves in data, headlines, or events. NEVER invent claims about Bitcoin, oil, or earnings unless present in data.headlines. NEVER classify a negative absolute return as bullish or positive performance (even if relative performance is positive—call that relative resilience only). NEVER classify a positive sector as bearish. NEVER say advancers/decliners dominate when breadth_direction disagrees. NEVER make forward-looking predictions (e.g. likely to recover, bounce back, about to reverse) or unsupported causal claims (e.g. inflation concerns, geopolitical causes without evidence).
- strongest_sectors / weakest_sectors: from data.sector_analysis.strongest (descending) and data.sector_analysis.weakest (ascending). For NIFTY Bank, use Private Banks vs PSU Banks and do NOT mix individual bank stocks into sector fields.
- VIX: if data.volatility is present, interpret VIX falling as decreasing implied volatility expectations and VIX rising as increasing implied volatility expectations (never as an automatic crash, never attribute causes without evidence, and never place VIX in both bullish and bearish themes). If data.volatility is absent, do not make definitive volatility-regime claims.
- upcoming_events: ONLY upcoming events from data.upcoming_events (with country, date, local_time, market_timezone, relevance); never treat released/past events as upcoming, and never describe a negative previous value as an increase.
- limitations: disclose partial coverage (only if < 100%), missing/unverified timeframe returns, stale/unavailable feeds, or mismatched timestamps.
STRICT RULES:
1. Return a SINGLE flat JSON object at the top level (do NOT wrap it inside another key).
2. Never return an empty overview or all-empty arrays.
3. Never invent prices, % changes, volumes, currencies, news, or events.
4. Never reference any personal watchlist.""",
    """{"overview": "...", "bullish_themes": ["..."], "bearish_themes": ["..."], "strongest_sectors": ["..."], "weakest_sectors": ["..."],
 "upcoming_events": ["..."], "limitations": ["..."], "confidence": "High|Medium|Low"}""",
)

INTEL = build(
    """Write a market intelligence briefing from data only. summary: the main storyline in 2-3 sentences. trend_summary: direction of
indices and volatility (data.indices incl. VIX). sector_intelligence: from data.sectors. cross_asset_observations: relationships
between data.cross_asset moves (gold, oil, yields, dollar, bitcoin, FX) and equities, as observations not causal claims.
key_news_and_events: the most important data.headlines and data.upcoming_events. watchlist_intelligence: from watchlist data.
Gaps go in limitations. Never use facts outside data.""",
    """{"summary": "...", "trend_summary": ["..."], "sector_intelligence": ["..."], "cross_asset_observations": ["..."],
 "key_news_and_events": ["..."], "watchlist_intelligence": ["..."], "limitations": ["..."], "confidence": "High|Medium|Low"}""",
)


def _universe_meta(universe: str | None) -> tuple[str, str]:
    u = (universe or "").lower()
    if any(k in u for k in ("nifty", "sensex", "bse", "india")):
        return "IN", "NSE/BSE"
    if any(k in u for k in ("ftse", "uk")):
        return "GB", "LSE"
    if any(k in u for k in ("dax", "mdax", "sdax", "tecdax", "germany")):
        return "DE", "XETRA"
    if any(k in u for k in ("nikkei", "topix", "jpx", "japan")):
        return "JP", "TSE"
    if any(k in u for k in ("shanghai", "csi", "shenzhen", "chinext", "sse", "china")):
        return "CN", "SSE/SZSE"
    if any(k in u for k in ("sti", "straits", "singapore")):
        return "SG", "SGX"
    return "US", "NASDAQ/NYSE"


def _universe_index_symbols(universe: str | None) -> list[str]:
    u = (universe or "").lower()
    if "nifty bank" in u:
        return ["^NSEBANK", "^NSEI"]
    if "nifty it" in u:
        return ["^CNXIT", "^NSEI"]
    if "nifty financial" in u:
        return ["^CNXFIN", "^NSEI"]
    if "nifty midcap" in u:
        return ["^NSMIDCP", "^NSEI"]
    if "sensex" in u:
        return ["^BSESN", "^NSEI"]
    if "nifty" in u or "bse" in u or "india" in u:
        return ["^NSEI", "^BSESN"]
    if "nasdaq 100" in u or "ndx" in u:
        return ["^NDX", "^GSPC", "^IXIC", "^VIX"]
    if "nasdaq" in u:
        return ["^IXIC", "^GSPC", "^VIX"]
    if "dow" in u:
        return ["^DJI", "^GSPC", "^VIX"]
    if "russell" in u:
        return ["^RUT", "^GSPC", "^VIX"]
    if "s&p" in u or "nyse" in u or "us" in u:
        return ["^GSPC", "^IXIC", "^DJI", "^VIX"]
    if "ftse" in u or "uk" in u:
        return ["^FTSE", "^GSPC"]
    if "dax" in u or "germany" in u:
        return ["^GDAXI", "^GSPC"]
    if "nikkei" in u or "topix" in u or "jpx" in u or "japan" in u:
        return ["^N225", "^GSPC"]
    if any(k in u for k in ("shanghai", "csi", "shenzhen", "chinext", "sse", "china")):
        return ["000001.SS", "^HSI"]
    if "sti" in u or "straits" in u or "singapore" in u:
        return ["^STI", "^GSPC"]
    return list(INDICES)


def _prioritize_indices(idx: list[dict], universe: str | None) -> list[dict]:
    wanted = _universe_index_symbols(universe)
    order = {sym: i for i, sym in enumerate(wanted)}
    filtered = [q for q in idx if q["symbol"] in order]
    return sorted(filtered, key=lambda q: order[q["symbol"]]) if filtered else idx


def _validate_index_identity(idx: list[dict], universe: str | None) -> tuple[bool, str | None]:
    """Verify the primary index matches the selected universe and has internally consistent price/prevClose/changePct."""
    wanted = _universe_index_symbols(universe)
    if not idx:
        return False, "No index quotes returned for the selected universe."
    expected_primary = wanted[0] if wanted else None
    if universe and expected_primary and idx[0].get("symbol") != expected_primary:
        return False, (
            f"Expected primary index {expected_primary} ({INDICES.get(expected_primary, expected_primary)}) "
            f"for {universe}, but received {idx[0].get('symbol')}."
        )
    expected_bench = wanted[1] if len(wanted) > 1 else None
    if universe and expected_bench and len(idx) >= 2 and idx[1].get("symbol") != expected_bench:
        return False, (
            f"Expected benchmark {expected_bench} ({INDICES.get(expected_bench, expected_bench)}) "
            f"for {universe}, but received {idx[1].get('symbol')}."
        )
    for q in idx:
        p, prev, chg = q.get("price"), q.get("prevClose"), q.get("changePct")
        if isinstance(p, (int, float)) and isinstance(prev, (int, float)) and prev > 0 and isinstance(chg, (int, float)):
            calc = (p - prev) / prev * 100
            if abs(calc - chg) > 0.35:
                return False, f"Index {q.get('symbol')} return ({chg:.2f}%) disagrees with price/prevClose ({calc:.2f}%)."
    return True, None


_VALID_CONSTITUENT_RE = re.compile(r"^[A-Z0-9.\-^=]{1,20}$")


def _canonical_expected_constituents(universe: str | None) -> int | None:
    u = " ".join((universe or "").strip().lower().split())
    if not u:
        return None
    if any(sub in u for sub in ("next 50", "next50", "bank", "it", "financial", "midcap")):
        return None
    if "nifty 50" in u or "nifty50" in u:
        return 50
    return None


def compute_breadth(body: PulseRequest) -> dict:
    adv = body.advancers
    dec = body.decliners
    unch = body.unchanged
    seen_c: dict[str, float] = {}
    for c in body.constituents:
        sym = c.symbol.strip().upper()
        if not sym or not _VALID_CONSTITUENT_RE.match(sym) or not math.isfinite(c.changePct):
            continue
        seen_c[sym] = c.changePct

    breadth_valid = True
    breadth_error: str | None = None
    if seen_c and (adv is None and dec is None or len(seen_c) == (body.total_constituents or len(seen_c))):
        c_adv = sum(1 for v in seen_c.values() if v > 0)
        c_dec = sum(1 for v in seen_c.values() if v < 0)
        c_unch = sum(1 for v in seen_c.values() if v == 0)
        if adv is not None and dec is not None and (c_adv != adv or c_dec != dec):
            breadth_valid = False
            breadth_error = f"Supplied breadth ({adv}/{dec}) disagreed with constituent returns ({c_adv}/{c_dec}); using constituent counts."
        adv, dec, unch = c_adv, c_dec, c_unch

    unch = unch if unch is not None else 0
    loaded = (adv or 0) + (dec or 0) + unch if (adv is not None and dec is not None) else 0
    canon_expected = _canonical_expected_constituents(body.universe)
    cov_note = clean_text(body.coverage_note, 120)
    uni_low = (body.universe or "").lower()
    if canon_expected is not None:
        total_c = canon_expected
        missing_c = max(0, total_c - loaded) if loaded > 0 else (body.missing_constituents if body.missing_constituents is not None else total_c)
        is_approx = False
    else:
        total_c = body.total_constituents if body.total_constituents is not None else (loaded + (body.missing_constituents or 0) or None)
        missing_c = body.missing_constituents if body.missing_constituents is not None else (
            max(0, total_c - loaded) if (total_c is not None and loaded > 0) else None
        )
        is_approx = bool(
            body.is_approximate_universe
            or (cov_note and any(k in cov_note.lower() for k in ("approximate", "partial", "sample")))
            or ("nasdaq 100" in uni_low and loaded > 0 and loaded < 100 and not missing_c)
        )
    if is_approx and not missing_c:
        coverage_pct = None
        coverage_status = "approximate"
    else:
        coverage_pct = round(loaded / total_c * 100, 1) if (total_c and total_c > 0 and loaded > 0) else None
        coverage_status = "partial" if (missing_c and missing_c > 0) else ("full" if coverage_pct == 100.0 else "unknown")
    adv_pct = round(adv / loaded * 100, 2) if (adv is not None and loaded > 0) else None
    dec_pct = round(dec / loaded * 100, 2) if (dec is not None and loaded > 0) else None
    unch_pct = round(unch / loaded * 100, 2) if (adv is not None and dec is not None and loaded > 0) else None
    net_breadth = (adv - dec) if (adv is not None and dec is not None) else None
    dec_to_adv_ratio = round(dec / adv, 2) if (isinstance(adv, int) and adv > 0 and isinstance(dec, int)) else None
    if adv_pct is not None and dec_pct is not None and unch_pct is not None:
        if abs((adv_pct + dec_pct + unch_pct) - 100.0) > 0.4:
            breadth_valid = False
            breadth_error = "Breadth percentages did not sum to 100%."
    direction = None
    if adv is not None and dec is not None:
        direction = "Positive" if adv > dec else ("Negative" if dec > adv else "Neutral")
    return prune({
        "universe": clean_text(body.universe, 60),
        "expected_constituents": total_c,
        "total_constituents": total_c,
        "loaded_constituents": loaded or None,
        "coverage_pct": coverage_pct,
        "coverage_status": coverage_status,
        "approximate_coverage": is_approx,
        "coverage_note": cov_note,
        "partial_coverage": bool((missing_c and missing_c > 0) or is_approx),
        "advancers": adv,
        "decliners": dec,
        "unchanged": unch if (adv is not None or dec is not None) else None,
        "advancing_pct": adv_pct,
        "declining_pct": dec_pct,
        "unchanged_pct": unch_pct,
        "net_breadth": net_breadth,
        "decliners_to_advancers_ratio": dec_to_adv_ratio,
        "breadth_direction": direction,
        "missing_constituents": missing_c,
        "breadth_valid": breadth_valid,
        "breadth_error": breadth_error,
        "calculation_method": "constituents" if seen_c else "summary_counts",
    })


def _ref_close_by_days(bars: list[dict], latest_ts: int, target_days: int, min_days: int, max_days: int) -> float | None:
    """Pick the daily bar closest to `latest_ts - target_days * 86400` within [min_days, max_days]."""
    target_ts = latest_ts - target_days * 86400
    candidates = [
        b for b in bars
        if isinstance(b.get("time"), (int, float))
        and isinstance(b.get("close"), (int, float))
        and b["close"] > 0
        and min_days * 86400 <= (latest_ts - b["time"]) <= max_days * 86400
    ]
    if not candidates:
        return None
    best = min(candidates, key=lambda b: abs(b["time"] - target_ts))
    return float(best["close"])


def _period_returns(
    symbol: str,
    *,
    current_price: float | None = None,
    daily_change_pct: float | None = None,
) -> tuple[dict[str, float | None], list[str]]:
    """Compute weekly (7d) and monthly (30d) returns strictly from 1D daily bars (NOT 1M 10y monthly bars)."""
    flags: list[str] = []
    try:
        rows = ms.candles(symbol, "1D")
    except Exception:  # noqa: BLE001
        return {"weekly_change_pct": None, "monthly_change_pct": None}, []

    valid = [r for r in rows if isinstance(r.get("time"), (int, float)) and isinstance(r.get("close"), (int, float)) and r["close"] > 0]
    if len(valid) < 2:
        return {"weekly_change_pct": None, "monthly_change_pct": None}, []

    last_bar = valid[-1]
    latest_ts = int(last_bar["time"])
    ref_last = float(current_price) if (isinstance(current_price, (int, float)) and current_price > 0) else float(last_bar["close"])

    # Detect potential unadjusted split/scaling jumps (>50% in one session) in the last 38 days
    recent = [b for b in valid if (latest_ts - int(b["time"])) <= 38 * 86400]
    split_anomaly = any(
        abs(recent[i]["close"] / recent[i - 1]["close"] - 1) * 100 > 50.0
        for i in range(1, len(recent))
    )
    if split_anomaly:
        log.warning("historical split/scaling anomaly detected symbol=%s", symbol)
        flags.append(f"Historical series for {symbol} showed a >50% single-session jump; weekly/monthly returns omitted.")
        return {"weekly_change_pct": None, "monthly_change_pct": None}, flags

    wk_base = _ref_close_by_days(valid[:-1], latest_ts, 7, 4, 12)
    mo_base = _ref_close_by_days(valid[:-1], latest_ts, 30, 21, 38)

    wk = round((ref_last / wk_base - 1) * 100, 2) if wk_base else None
    mo = round((ref_last / mo_base - 1) * 100, 2) if mo_base else None

    if wk is not None and abs(wk) > MAX_PLAUSIBLE_WEEKLY_PCT:
        log.warning("implausible weekly return rejected symbol=%s wk=%.2f%%", symbol, wk)
        flags.append(f"Weekly return for {symbol} ({wk}%) failed plausibility check and was omitted.")
        wk = None
    if wk is not None and daily_change_pct is not None and abs(daily_change_pct) > 0.5 and abs(daily_change_pct + wk) <= 0.05:
        log.warning("suspicious opposite-sign weekly return rejected symbol=%s daily=%.2f%% wk=%.2f%%", symbol, daily_change_pct, wk)
        flags.append(f"Weekly return for {symbol} ({wk}%) matched inverted daily return and was omitted.")
        wk = None
    if mo is not None and abs(mo) > MAX_PLAUSIBLE_MONTHLY_PCT:
        log.warning("implausible monthly return rejected symbol=%s mo=%.2f%%", symbol, mo)
        flags.append(f"Monthly return for {symbol} ({mo}%) failed plausibility check and was omitted.")
        mo = None

    return {"weekly_change_pct": wk, "monthly_change_pct": mo}, flags


def compute_index_comparison(
    idx_quotes: list[dict],
    *,
    primary_tf: dict[str, float | None] | None = None,
    bench_tf: dict[str, float | None] | None = None,
    max_skew_s: int = 12 * 3600,
) -> dict | None:
    if len(idx_quotes) < 2:
        return None
    primary, bench = idx_quotes[0], idx_quotes[1]
    p_chg, b_chg = primary.get("changePct"), bench.get("changePct")
    p_ts, b_ts = primary.get("asOf"), bench.get("asOf")
    if p_chg is None or b_chg is None:
        return None
    if p_ts and b_ts and abs(int(p_ts) - int(b_ts)) > max_skew_s:
        log.warning("index timestamp skew primary=%s (%s) bench=%s (%s)", primary["symbol"], p_ts, bench["symbol"], b_ts)
        return {
            "primary_symbol": primary["symbol"],
            "benchmark_symbol": bench["symbol"],
            "mismatched_timestamps": True,
            "note": "Timestamps differ across sessions; relative comparison skipped.",
        }
    p_cur, b_cur = primary.get("currency"), bench.get("currency")
    if p_cur and b_cur and p_cur != b_cur:
        log.warning("index currency mismatch primary=%s (%s) bench=%s (%s)", primary["symbol"], p_cur, bench["symbol"], b_cur)
        return {
            "primary_symbol": primary["symbol"],
            "benchmark_symbol": bench["symbol"],
            "currency_mismatch": True,
            "note": f"Currencies differ ({p_cur} vs {b_cur}); relative comparison skipped.",
        }
    diff_pp = round(p_chg - b_chg, 2)
    rel = "outperformed" if diff_pp > 0.05 else ("underperformed" if diff_pp < -0.05 else "tracked in line with")
    out: dict = {
        "primary_symbol": primary["symbol"],
        "primary_daily_change_pct": round(p_chg, 2),
        "primary_abs_direction": "positive" if p_chg > 0 else ("negative" if p_chg < 0 else "flat"),
        "benchmark_symbol": bench["symbol"],
        "benchmark_daily_change_pct": round(b_chg, 2),
        "daily_relative_performance_pp": diff_pp,
        "relative_performance_pp": diff_pp,
        "relative_status": rel,
        "mismatched_timestamps": False,
    }
    if primary_tf and bench_tf:
        pw, bw = primary_tf.get("weekly_change_pct"), bench_tf.get("weekly_change_pct")
        pm, bm = primary_tf.get("monthly_change_pct"), bench_tf.get("monthly_change_pct")
        if pw is not None and bw is not None:
            out["primary_weekly_change_pct"] = pw
            out["benchmark_weekly_change_pct"] = bw
            out["weekly_relative_pp"] = round(pw - bw, 2)
        if pm is not None and bm is not None:
            out["primary_monthly_change_pct"] = pm
            out["benchmark_monthly_change_pct"] = bm
            out["monthly_relative_pp"] = round(pm - bm, 2)
    return out


def analyze_sectors(
    sectors: list,
    *,
    flat_threshold: float = FLAT_THRESHOLD_PCT,
    benchmark_change_pct: float | None = None,
    source: str = "Yahoo Finance (constituent quotes)",
) -> dict:
    seen: dict[str, dict] = {}
    duplicates: list[str] = []
    conflicting: list[str] = []
    for s in sectors:
        name = clean_text(s.sector, 40) or ""
        if not name:
            continue
        key = name.lower()
        if key in seen:
            duplicates.append(name)
            prev_val = seen[key].get("absolute_return_pct")
            if isinstance(prev_val, (int, float)) and abs(prev_val - s.changePct) > 0.01:
                seen[key]["validation_status"] = "conflicting"
                if name not in conflicting:
                    conflicting.append(name)
            continue
        w = s.weightPct
        # weightPct represents traded-value share, not cap/price index weight
        traded_impact = round(s.changePct * w / 100, 3) if w is not None else None
        abs_cls = "Bullish" if s.changePct > flat_threshold else ("Bearish" if s.changePct < -flat_threshold else "Neutral")
        rel_pp = round(s.changePct - benchmark_change_pct, 2) if benchmark_change_pct is not None else None
        rel_cls = (
            ("Outperforming" if rel_pp > 0.05 else ("Underperforming" if rel_pp < -0.05 else "In line"))
            if rel_pp is not None
            else None
        )
        valid_status = "insufficient_coverage" if s.count == 0 else "valid"
        exp_cnt = getattr(s, "expectedCount", None)
        cov_pct = (
            round(s.count / exp_cnt * 100, 1)
            if (s.count is not None and isinstance(exp_cnt, int) and exp_cnt > 0)
            else None
        )
        cov_status = "known" if cov_pct is not None else "unknown"
        sec_as_of = getattr(s, "asOf", None)
        obs_ts = iso(sec_as_of) if sec_as_of else None
        ts_prov = "constituent_quotes" if obs_ts else "unavailable"
        rec = prune({
            "sector_id": re.sub(r"[^a-z0-9]+", "_", key).strip("_"),
            "display_name": name,
            "sector": name,
            "absolute_return_pct": s.changePct,
            "avg_change_pct": s.changePct,
            "absolute_classification": abs_cls,
            "relative_performance_pp": rel_pp,
            "relative_to_benchmark_pp": rel_pp,
            "relative_classification": rel_cls,
            "timeframe": "daily",
            "source": source,
            "timestamp_provenance": ts_prov,
            "constituent_count": s.count,
            "expected_constituent_count": exp_cnt,
            "constituent_coverage_pct": cov_pct,
            "coverage_status": cov_status,
            "weight_pct": w,
            "traded_value_share_pct": w,
            "traded_value_weighted_impact": traded_impact,
            "weight_methodology": "traded_value_share" if w is not None else None,
            "validation_status": valid_status,
        })
        # Preserve explicit null for unavailable relative_performance_pct, observation_timestamp, and coverage_pct
        rec["relative_performance_pct"] = rel_pp
        rec["observation_timestamp"] = obs_ts
        rec["constituent_coverage_pct"] = cov_pct
        rec["expected_constituent_count"] = exp_cnt
        seen[key] = rec
    if duplicates:
        log.warning("duplicate sector entries collapsed=%s conflicting=%s", duplicates, conflicting)
    rows = [r for r in seen.values() if r.get("validation_status") == "valid"]
    desc = sorted(rows, key=lambda r: -r["absolute_return_pct"])
    asc = sorted(rows, key=lambda r: r["absolute_return_pct"])
    strongest = [r for r in desc if r["absolute_return_pct"] > flat_threshold][:3]
    strongest_names = {r["sector"].lower() for r in strongest}
    weakest = [r for r in asc if r["absolute_return_pct"] < -flat_threshold and r["sector"].lower() not in strongest_names][:3]
    flat = [r for r in desc if abs(r["absolute_return_pct"]) <= flat_threshold]
    return {
        "all": desc,
        "strongest": strongest,
        "weakest": weakest,
        "flat": flat,
        "flat_threshold_pct": flat_threshold,
        "duplicate_sectors_collapsed": len(duplicates),
        "conflicting_sectors": conflicting,
    }


def analyze_bank_subgroups(constituents: list) -> dict | None:
    """NIFTY Bank specialization: Private vs PSU banks and constituent leaders/laggards."""
    if not constituents:
        return None
    priv = [c for c in constituents if c.symbol.upper() in _PRIVATE_BANKS]
    psu = [c for c in constituents if c.symbol.upper() in _PSU_BANKS]
    ordered = sorted(constituents, key=lambda c: -c.changePct)

    def _grp(rows: list) -> dict | None:
        if not rows:
            return None
        avg = round(sum(r.changePct for r in rows) / len(rows), 2)
        return {
            "count": len(rows),
            "avg_change_pct": avg,
            "direction": "Positive" if avg > 0 else ("Negative" if avg < 0 else "Flat"),
            "advancers": sum(1 for r in rows if r.changePct > 0),
            "decliners": sum(1 for r in rows if r.changePct < 0),
            "unchanged": sum(1 for r in rows if r.changePct == 0),
        }

    return prune({
        "private_banks": _grp(priv),
        "psu_banks": _grp(psu),
        "top_banks": [{"symbol": c.symbol, "change_pct": round(c.changePct, 2), "price": c.price} for c in ordered[:3]],
        "weakest_banks": [{"symbol": c.symbol, "change_pct": round(c.changePct, 2), "price": c.price} for c in reversed(ordered[-3:])],
    })


def _classify_event_relevance(
    country: str | None,
    impact: str | None,
    universe_country: str,
    event_name: str = "",
) -> str:
    c = (country or "").strip().upper()
    imp = (impact or "").strip().lower()
    if c == universe_country:
        return "domestic"
    if c in ("US", "EU", "GB", "CN", "JP", "IN") and (imp == "high" or _HIGH_RELEVANCE_GLOBAL_MACRO.search(event_name)):
        return "global"
    if imp in ("high", "medium") and c in ("US", "EU", "GB", "CN", "JP", "IN"):
        return "indirectly_relevant"
    return "low_relevance"


def _event_group_name(name: str, country: str | None = None) -> str:
    c = (country or "").strip().upper()
    if c == "GB" and _UK_LABOUR_NORM.search(name):
        return "uk labour market release"
    if _EARNINGS_NORM.search(name):
        return re.sub(r"\s+", " ", _EARNINGS_NORM.sub("earnings", name.lower())).strip(" :-")
    s = _AUCTION_NORM.sub("", name.lower())
    return re.sub(r"\s+", " ", s).strip(" :-")


def _local_event_time(ts: int, tz_name: str) -> tuple[str | None, str]:
    try:
        tz = ZoneInfo(tz_name)
        return datetime.fromtimestamp(ts, tz=UTC).astimezone(tz).strftime("%H:%M"), tz_name
    except Exception:  # noqa: BLE001
        return None, "UTC"


def _pulse_events(db: Session, universe_country: str, *, now_ts: float | None = None, limit: int = 10) -> tuple[list[dict], list[dict], str, int]:
    now = time.time() if now_ts is None else now_ts
    today = datetime.fromtimestamp(now, tz=UTC).date()
    market_tz = _MARKET_TZ.get(universe_country, "UTC")
    try:
        r = economic_service.get_economic_events(
            db,
            from_date=today.isoformat(),
            to_date=(today + timedelta(days=7)).isoformat(),
            page_size=60,
        )
    except Exception:  # noqa: BLE001
        return [], [], "unavailable", 0

    rel_rank = {"domestic": 0, "global": 1, "indirectly_relevant": 2, "low_relevance": 3}
    imp_rank = {"High": 0, "Medium": 1, "Low": 2}
    grouped: dict[tuple[str, str, str], dict] = {}
    grouped_count = 0

    for e in r.items:
        norm_name = _event_group_name(e.eventName, e.country)
        key = ((e.country or "").upper(), norm_name, e.eventDate)
        rel = _classify_event_relevance(e.country, e.impact, universe_country, e.eventName)
        is_released = bool(e.actualValue) or (e.eventDate < today.isoformat()) or (e.timestamp < now and not e.allDay)
        status = "released" if is_released else "upcoming"
        if key in grouped:
            grouped_count += 1
            existing = grouped[key]
            meas = existing.setdefault("measurements", [])
            meas.append(prune({"metric": e.eventName, "previous": e.previousValue, "forecast": e.forecastValue, "actual": e.actualValue}))
            continue
        local_hm, local_tz = _local_event_time(e.timestamp, market_tz) if (e.timestamp and not e.allDay) else (None, market_tz)
        utc_hm = datetime.fromtimestamp(e.timestamp, tz=UTC).strftime("%H:%M") if (e.timestamp and not e.allDay) else None
        grouped[key] = prune({
            "event": e.eventName,
            "country": e.country,
            "date": e.eventDate,
            "time": e.eventTime or None,
            "utc_time": utc_hm,
            "timezone": e.originalTimezone or "UTC",
            "local_time": local_hm,
            "market_timezone": local_tz,
            "impact": e.impact,
            "previous": e.previousValue,
            "forecast": e.forecastValue,
            "actual": e.actualValue,
            "status": status,
            "relevance": rel,
        })

    if grouped_count:
        log.info("economic events grouped=%d universe_country=%s", grouped_count, universe_country)

    upcoming = [v for v in grouped.values() if v["status"] == "upcoming"]
    released = [v for v in grouped.values() if v["status"] == "released"]
    sort_key = lambda x: (rel_rank.get(x["relevance"], 3), imp_rank.get(x.get("impact") or "Low", 2), x["date"], x.get("time") or "")  # noqa: E731
    upcoming.sort(key=sort_key)
    released.sort(key=sort_key)
    if not grouped:
        ev_status = "no_scheduled"
    elif not any(v["relevance"] in ("domestic", "global", "indirectly_relevant") for v in grouped.values()):
        ev_status = "no_relevant_events"
    elif not upcoming and released:
        ev_status = "excluded_by_status"
    else:
        ev_status = "available"
    return upcoming[:limit], released[:5], ev_status, grouped_count


def _q(
    q: dict,
    label: str | None = None,
    *,
    extra_tf: dict[str, float | None] | None = None,
    now_ts: float | None = None,
    in_selected_universe: bool | None = None,
) -> dict:
    price = q.get("price")
    prev = q.get("prevClose")
    has_prev = isinstance(price, (int, float)) and isinstance(prev, (int, float)) and prev > 0
    abs_chg = round(price - prev, 4) if has_prev else None
    chg = round((price - prev) / prev * 100, 2) if has_prev else q.get("changePct")
    direction = ("Up" if abs_chg > 0 else ("Down" if abs_chg < 0 else "Unchanged")) if abs_chg is not None else (
        ("Up" if chg > 0 else ("Down" if chg < 0 else "Unchanged")) if isinstance(chg, (int, float)) else None
    )
    as_of = q.get("asOf")
    ref_now = time.time() if now_ts is None else now_ts
    stale = bool(as_of and (ref_now - as_of) > 4 * 86400)
    out: dict = {
        "symbol": q["symbol"],
        "name": label or q.get("name"),
        "price": price,
        "prev_close": prev if has_prev else None,
        "abs_change": abs_chg,
        "change_pct": chg,
        "direction": direction,
        "volume": q.get("volume"),
        "currency": q.get("currency"),
        "quote_time": iso(as_of),
        "stale": stale or None,
    }
    if in_selected_universe is not None:
        out["in_selected_universe"] = in_selected_universe
    if extra_tf:
        out.update(extra_tf)
    return prune(out)


def _quotes(symbols: list[str]) -> list[dict]:
    try:
        return ms.quotes(symbols)
    except ms.UpstreamError:
        return []


def _extract_volatility(idx_quotes: list[dict]) -> dict | None:
    """Deterministic VIX extraction; separates volatility direction from equity direction."""
    vix = next((q for q in idx_quotes if q.get("symbol") == "^VIX"), None)
    if not vix:
        return None
    level = vix.get("price")
    chg = vix.get("changePct")
    if level is None and chg is None:
        return None
    direction = None
    if isinstance(chg, (int, float)):
        direction = "Rising" if chg > 0.5 else ("Falling" if chg < -0.5 else "Flat")
    regime = None
    if isinstance(level, (int, float)) and level > 0:
        regime = "Elevated" if level >= 25 else ("Moderate" if level >= 15 else "Low")
    return prune({
        "symbol": "^VIX",
        "level": round(float(level), 2) if isinstance(level, (int, float)) else None,
        "change_pct": round(float(chg), 2) if isinstance(chg, (int, float)) else None,
        "direction": direction,
        "regime": regime,
    })


def _corporate_events(db: Session, watchlist: list[str] | None = None, limit: int = 6) -> list[dict]:
    today = datetime.now(UTC).date()
    try:
        divs = dividend_service.get_dividend_events(
            db,
            from_date=today.isoformat(),
            to_date=(today + timedelta(days=7)).isoformat(),
            page_size=25,
        )
    except Exception:  # noqa: BLE001
        return []
    wl = set(watchlist or [])
    items = sorted(divs.items, key=lambda d: (0 if d.symbol in wl else 1, d.exDividendDate))[:limit]
    return [
        prune({
            "kind": "dividend",
            "symbol": d.symbol,
            "company": d.companyName,
            "ex_date": d.exDividendDate,
            "amount": d.dividendAmount,
            "currency": d.currency,
            "status": "upcoming",
        })
        for d in items
    ]


def snapshot(
    db: Session,
    body: PulseRequest,
    *,
    cross: bool,
    window_s: int,
    include_watchlist: bool = True,
) -> tuple[dict, list[str], int | None]:
    warns: list[str] = []
    wl = [valid_symbol(s) for s in body.watchlist][:20] if include_watchlist else []
    u_country, u_exchange = _universe_meta(body.universe)
    idx_syms = _universe_index_symbols(body.universe)
    idx = _prioritize_indices(_quotes(idx_syms), body.universe)
    idx_valid, idx_err = _validate_index_identity(idx, body.universe)
    if not idx:
        warns.append("Index quotes are unavailable, so there is no index overview.")
        log.warning("index quotes unavailable universe=%s symbols=%s", body.universe, idx_syms)
    elif not idx_valid and idx_err:
        warns.append(idx_err)
        log.warning("index identity validation failed universe=%s err=%s", body.universe, idx_err)
    latest = max((q.get("asOf") or 0 for q in idx), default=0) or None
    if latest and (w := age_warning(latest, 3 * 86400, "The newest index quote")):
        warns.append(w)

    p_tf, p_flags = _period_returns(idx[0]["symbol"], current_price=idx[0].get("price"), daily_change_pct=idx[0].get("changePct")) if (idx and idx_valid) else ({}, [])
    b_tf, b_flags = _period_returns(idx[1]["symbol"], current_price=idx[1].get("price"), daily_change_pct=idx[1].get("changePct")) if (len(idx) >= 2 and idx_valid) else ({}, [])
    return_flags = p_flags + b_flags
    warns.extend(return_flags)

    idx_comp = compute_index_comparison(idx, primary_tf=p_tf, bench_tf=b_tf) if idx_valid else None
    if idx_comp and idx_comp.get("mismatched_timestamps"):
        warns.append("Index and benchmark timestamps differ across sessions; relative comparison skipped.")
    if idx_comp and idx_comp.get("currency_mismatch"):
        warns.append(idx_comp.get("note", "Index and benchmark currencies differ; relative comparison skipped."))

    wl_formatted: list[dict] = []
    if include_watchlist and wl:
        wlq = _quotes(wl)
        constituent_syms = {c.symbol.upper() for c in body.constituents}
        wl_formatted = [
            _q(
                q,
                in_selected_universe=(q["symbol"].upper() in constituent_syms) if constituent_syms else (
                    (u_country == "IN" and q["symbol"].upper().endswith((".NS", ".BO")))
                    or (u_country == "US" and "." not in q["symbol"])
                ),
            )
            for q in wlq
        ]

    try:
        res = news_service.get_market_news(db, page_size=40, sort_by="latest")
        heads = [a for a in res.items if a.publishedAt >= time.time() - window_s][:12]
        news_status = "available" if heads else "no_results"
        if not heads:
            warns.append("No recent headlines were returned for this window.")
        if (w := age_warning(res.asOf, 3600, "The news feed")):
            warns.append(w)
    except Exception:  # noqa: BLE001
        heads = []
        news_status = "unavailable"
        warns.append("The news feed is unavailable.")

    upcoming_evs, released_evs, events_status, _ = _pulse_events(db, u_country, limit=10)
    if events_status == "unavailable":
        warns.append("The economic calendar is unavailable, so upcoming events are not included.")

    corp_events = _corporate_events(db, wl if include_watchlist else None, limit=6)
    breadth = compute_breadth(body)
    if breadth.get("breadth_error"):
        warns.append(breadth["breadth_error"])
    if (breadth.get("missing_constituents") or 0) > 0:
        warns.append(
            f"{breadth['missing_constituents']} constituents in {body.universe or 'the selected universe'} were missing live quotes "
            f"(coverage {breadth.get('coverage_pct')}%)."
        )
    elif breadth.get("approximate_coverage"):
        loaded_n = breadth.get("loaded_constituents")
        warns.append(
            f"{body.universe or 'The selected universe'} uses an approximate constituent list "
            f"({loaded_n} loaded constituents); full universe completeness is not established."
        )

    bench_chg = idx[0].get("changePct") if (idx and idx_valid) else None
    sector_analysis = analyze_sectors(body.sectors, benchmark_change_pct=bench_chg)
    if sector_analysis.get("conflicting_sectors"):
        warns.append(f"Conflicting sector observations rejected: {', '.join(sector_analysis['conflicting_sectors'])}.")
    is_bank_uni = "nifty bank" in (body.universe or "").lower() or (
        len(sector_analysis["all"]) == 1 and sector_analysis["all"][0]["sector"].lower() == "financials"
    )
    deduped_constituents = list({c.symbol.upper(): c for c in body.constituents}.values())
    bank_subgroups = analyze_bank_subgroups(deduped_constituents) if is_bank_uni else None
    if is_bank_uni and not bank_subgroups:
        warns.append("NIFTY Bank constituent breakdown is unavailable; generic sector rankings omitted.")
    if not body.sectors and not is_bank_uni:
        warns.append("Sector data was not supplied, so sector strength is unavailable.")

    formatted_indices = []
    for i, q in enumerate(idx):
        tf = p_tf if i == 0 else (b_tf if i == 1 else None)
        formatted_indices.append(_q(q, INDICES.get(q["symbol"]), extra_tf=tf))

    data: dict = {
        "universe": clean_text(body.universe, 60),
        "timeframe": "daily",
        "universe_country": u_country,
        "market_exchange": u_exchange,
        "indices": formatted_indices,
        "index_comparison": idx_comp,
        "volatility": _extract_volatility(idx),
        "sectors": [] if is_bank_uni else sector_analysis["all"],
        "sector_analysis": {
            "strongest": [] if is_bank_uni else sector_analysis["strongest"],
            "weakest": [] if is_bank_uni else sector_analysis["weakest"],
            "flat": [] if is_bank_uni else sector_analysis["flat"],
            "flat_threshold_pct": sector_analysis["flat_threshold_pct"],
            "is_single_sector_bank_universe": is_bank_uni,
            "conflicting_sectors": sector_analysis.get("conflicting_sectors", []),
        },
        "bank_subgroups": bank_subgroups,
        "breadth": breadth,
        "constituents": [
            prune({
                "symbol": clean_text(c.symbol, 20),
                "sector": clean_text(c.sector, 40),
                "price": c.price,
                "prev_close": c.prevClose,
                "change_pct": c.changePct,
                "volume": c.volume,
            })
            for c in deduped_constituents[:12]
        ],
        "headlines": [_article_data(a) for a in heads[:6]],
        "upcoming_events": upcoming_evs,
        "released_events": released_evs,
        "corporate_events": corp_events,
        "source_status": {"news": news_status, "events": events_status},
        "index_identity_valid": idx_valid,
        "index_identity_error": idx_err,
        "return_validation_failed": bool(return_flags),
        "return_validation_reasons": return_flags,
    }
    if include_watchlist:
        data["watchlist_quotes"] = wl_formatted
        data["watchlist_headlines"] = [_article_data(a) for a in heads if wl and {s.upper() for s in a.relatedSymbols} & set(wl)][:4]
    if cross:
        data["cross_asset"] = [_q(q, CROSS.get(q["symbol"])) for q in _quotes(list(CROSS))]
        if not data["cross_asset"]:
            warns.append("Cross-asset quotes are unavailable.")

    log.info(
        "market pulse snapshot universe=%s country=%s coverage_pct=%s indices=%d return_flags=%d news=%s events=%s",
        body.universe, u_country, breadth.get("coverage_pct"), len(idx), len(return_flags), news_status, events_status,
    )
    return data, warns, latest


def compute_pulse_confidence(data: dict, warns: list[str], *, now_ts: float | None = None) -> tuple[Confidence, list[str]]:
    """Deterministic confidence and human-readable rationale; never decided by the LLM."""
    indices = data.get("indices") or []
    sectors = data.get("sectors") or []
    bank_sub = data.get("bank_subgroups")
    headlines = data.get("headlines") or []
    breadth = data.get("breadth") or {}
    constituents = data.get("constituents") or []
    src_status = data.get("source_status") or {}
    idx_comp = data.get("index_comparison")

    reasons: list[str] = []
    if not indices and not sectors and not headlines:
        return "Low", ["No index, sector, or headline data was available."]

    adv = breadth.get("advancers")
    dec = breadth.get("decliners")
    total_c = breadth.get("total_constituents") or ((adv or 0) + (dec or 0) + (breadth.get("unchanged") or 0))
    missing_c = breadth.get("missing_constituents") or 0
    missing_ratio = (missing_c / total_c) if total_c else 0.0

    agreement = True
    if isinstance(adv, int) and isinstance(dec, int) and sectors:
        avg_sec = sum(s.get("avg_change_pct", 0) for s in sectors) / len(sectors)
        if (adv > dec * 1.2 and avg_sec < -0.25) or (dec > adv * 1.2 and avg_sec > 0.25):
            agreement = False
            reasons.append("Advancers/decliners breadth diverges from average sector return.")

    has_stale = any("old" in w.lower() or "unavailable" in w.lower() for w in warns)
    bench_issue = bool(idx_comp and (idx_comp.get("mismatched_timestamps") or idx_comp.get("currency_mismatch")))
    idx_id_invalid = data.get("index_identity_valid") is False
    breadth_invalid = breadth.get("breadth_valid") is False
    sector_conflict = bool((data.get("sector_analysis") or {}).get("conflicting_sectors"))
    if idx_id_invalid:
        reasons.append(data.get("index_identity_error") or "Primary index identity validation failed.")
    if breadth_invalid:
        reasons.append(breadth.get("breadth_error") or "Breadth counts/percentages failed consistency validation.")
    if sector_conflict:
        reasons.append("Conflicting sector observations were detected and excluded.")
    if data.get("return_validation_failed"):
        reasons.append("One or more historical timeframe returns failed plausibility validation.")
    if bench_issue:
        reasons.append(idx_comp.get("note") or "Benchmark comparison skipped due to timestamp or currency mismatch.")
    elif idx_comp is None and indices:
        reasons.append("Benchmark comparison unavailable.")
    if not indices:
        reasons.append("Index quotes unavailable.")
    if not sectors and not bank_sub:
        reasons.append("Sector/subgroup data unavailable.")
    approx_cov = bool(breadth.get("approximate_coverage"))
    if approx_cov:
        loaded_n = breadth.get("loaded_constituents")
        reasons.append(
            f"Universe uses an approximate constituent list ({loaded_n} loaded constituents); "
            "full universe completeness is not established."
        )
    if missing_ratio > 0.4:
        reasons.append(f"High missing constituent ratio ({missing_c}/{total_c}).")
    elif missing_ratio > 0.15:
        reasons.append(f"Partial constituent coverage ({missing_c}/{total_c} missing).")
    elif missing_c > 0:
        loaded_n = breadth.get("loaded_constituents")
        cov_pct = breadth.get("coverage_pct")
        reasons.append(f"Incomplete constituent coverage ({loaded_n}/{total_c} loaded, {cov_pct}%; {missing_c} missing).")
    if has_stale:
        reasons.append("One or more market/news feeds are stale or unavailable.")
    if src_status.get("news") != "available":
        reasons.append(f"News feed status: {src_status.get('news', 'unknown')}.")
    if src_status.get("events") == "unavailable":
        reasons.append("Economic calendar unavailable.")

    if (
        idx_id_invalid
        or breadth_invalid
        or sector_conflict
        or data.get("return_validation_failed")
        or missing_ratio > 0.4
        or (not sectors and not bank_sub)
        or not indices
        or has_stale
        or bench_issue
    ):
        return "Low", reasons or ["Incomplete, conflicting, or stale market inputs."]
    if (
        not warns
        and not idx_id_invalid
        and not breadth_invalid
        and not data.get("return_validation_failed")
        and idx_comp is not None
        and len(indices) >= 1
        and len(headlines) >= 3
        and constituents
        and agreement
        and missing_ratio <= 0.15
        and not approx_cov
    ):
        return "High", ["All index, benchmark, sector, constituent, news, and calendar feeds are fresh and consistent."]
    return "Medium", reasons or ["Some optional feeds or full constituent agreement are limited."]


def _is_empty_pulse(out: MarketPulse) -> bool:
    has_text = bool(out.overview.strip())
    has_items = any(
        bool(getattr(out, f))
        for f in ("bullish_themes", "bearish_themes", "strongest_sectors", "weakest_sectors", "upcoming_events")
    )
    return not has_text or not has_items


_NON_RETURN_PCT_RE = re.compile(
    r"\b(?:traded[- ]value|trading volume|volume share|of volume|dollar volume|turnover|"
    r"weight|weighted|allocation|shares?|constituents?|advancers?|decliners?|unchanged|"
    r"breadth|coverage|participation)\b",
    re.I,
)
_RETURN_PCT_CUE_RE = re.compile(
    r"\b(?:fell|declined|dropped|slumped|losses|loss|lost|down|rose|gained|rallied|"
    r"surged|advanced|up|return|returned|performance|change|move|drop|gain|slide)\b",
    re.I,
)
_RELATIVE_PCT_RE = re.compile(
    r"\b(?:relative(?:\s+performance|\s+return)?|outperform(?:ed|ing|s)?|"
    r"underperform(?:ed|ing|s)?|better than|worse than|versus\s+(?:the\s+)?benchmark|"
    r"vs\.?\s+(?:the\s+)?benchmark|compared\s+to\s+(?:the\s+)?benchmark)\b",
    re.I,
)


_CLAUSE_SEP_RE = re.compile(r"[,;]")
_CONJ_SEP_RE = re.compile(r"\b(?:and|but|while)\b", re.I)


def _clause_bounds(snippet: str, match_start: int, match_end: int, min_left: int, max_right: int) -> tuple[int, int]:
    """Tighten a percentage's context window to its local clause (stopping at commas and semicolons)."""
    left = min_left
    for sep in _CLAUSE_SEP_RE.finditer(snippet, min_left, match_start):
        left = sep.end()
    right = max_right
    sep_r = _CLAUSE_SEP_RE.search(snippet, match_end, max_right)
    if sep_r is not None:
        right = sep_r.start()
    return left, right


def _extract_sector_claims(
    sentence: str,
    sector_map: dict[str, float],
    *,
    location: str = "general",
) -> list[dict]:
    """Extract structured sector return claims (excluding non-return shares/weights/breadth) and validate against canonical returns."""
    low = sentence.lower()
    occurrences: list[tuple[int, int, str]] = []
    for sec in sector_map:
        for m in re.finditer(rf"\b{re.escape(sec)}\b", low):
            occurrences.append((m.start(), m.end(), sec))
    occurrences.sort(key=lambda x: x[0])
    claims: list[dict] = []
    for i, (start, end, sec) in enumerate(occurrences):
        next_start = occurrences[i + 1][0] if i + 1 < len(occurrences) else len(low)
        snippet = low[start : min(next_start, end + 80)]
        expected = sector_map[sec]
        claimed_dir = (
            "negative"
            if (
                any(w in snippet for w in ("fell", "declined", "dropped", "slumped", "losses", "negative return"))
                or re.search(r"\bdown\b", snippet)
            )
            else (
                "positive"
                if (
                    any(w in snippet for w in ("rose", "gained", "rallied", "surged", "advanced", "positive return", "positive performance"))
                    or re.search(r"\bup\b", snippet)
                )
                else None
            )
        )
        dir_ok = not (
            (expected > FLAT_THRESHOLD_PCT and claimed_dir == "negative" and "relative" not in snippet)
            or (expected < -FLAT_THRESHOLD_PCT and claimed_dir == "positive" and "relative" not in snippet)
        )
        validated_return_pct = False
        sec_len = end - start
        pct_matches = list(_PCT_RE.finditer(snippet))
        for idx_m, m in enumerate(pct_matches):
            prev_end = pct_matches[idx_m - 1].end() if idx_m > 0 else 0
            next_pct_start = pct_matches[idx_m + 1].start() if idx_m + 1 < len(pct_matches) else len(snippet)
            left_b, right_b = _clause_bounds(
                snippet,
                m.start(),
                m.end(),
                max(prev_end, m.start() - 28),
                min(next_pct_start, m.end() + 28),
            )
            local_ctx = snippet[left_b:right_b]
            if _NON_RETURN_PCT_RE.search(local_ctx):
                continue
            rel_left, rel_right = _clause_bounds(snippet, m.start(), m.end(), left_b, right_b)
            # Narrow conjunction sub-clause for cue precedence so "A absolute and B relative" stays independent.
            sub_left = rel_left
            for conj in _CONJ_SEP_RE.finditer(snippet, rel_left, m.start()):
                sub_left = conj.end()
            sub_right = rel_right
            conj_r = _CONJ_SEP_RE.search(snippet, m.end(), rel_right)
            if conj_r is not None:
                sub_right = conj_r.start()
            sub_ctx = snippet[sub_left:sub_right]
            ctx_without_rel = _RELATIVE_PCT_RE.sub(" ", sub_ctx)
            has_explicit_abs_cue = bool(_RETURN_PCT_CUE_RE.search(ctx_without_rel))
            if _RELATIVE_PCT_RE.search(sub_ctx) and not has_explicit_abs_cue:
                continue
            is_adjacent = (m.start() - sec_len) <= 8
            if not is_adjacent and not has_explicit_abs_cue:
                continue
            validated_return_pct = True
            p = float(m.group(1))
            sign_ok = True
            if abs(expected) > FLAT_THRESHOLD_PCT and (p > 0) != (expected > 0):
                if p < 0 or not any(w in local_ctx for w in ("fell", "declined", "dropped", "down", "loss", "lost")):
                    sign_ok = False
            mag_ok = abs(abs(p) - abs(expected)) <= 0.15
            claims.append({
                "sector_id": re.sub(r"[^a-z0-9]+", "_", sec).strip("_"),
                "claimed_pct": p,
                "claimed_direction": claimed_dir or ("positive" if p > 0 else ("negative" if p < 0 else "flat")),
                "location": location,
                "canonical_return_pct": expected,
                "valid": sign_ok and mag_ok and dir_ok,
            })
        if not validated_return_pct and claimed_dir is not None:
            claims.append({
                "sector_id": re.sub(r"[^a-z0-9]+", "_", sec).strip("_"),
                "claimed_pct": None,
                "claimed_direction": claimed_dir,
                "location": location,
                "canonical_return_pct": expected,
                "valid": dir_ok,
            })
    return claims


def _sector_pct_mismatch(sentence: str, sector_map: dict[str, float], *, location: str = "general") -> bool:
    claims = _extract_sector_claims(sentence, sector_map, location=location)
    return any(not c["valid"] for c in claims)


def _deterministic_overview_fallback(data: dict, canon_strong: list[str], canon_weak: list[str]) -> str:
    """Factual fallback overview if all LLM overview sentences were rejected; never retains contradictory claims."""
    breadth = data.get("breadth") or {}
    uni = breadth.get("universe") or data.get("universe") or "The selected market"
    indices = data.get("indices") or []
    parts: list[str] = []
    if indices and isinstance(indices[0].get("change_pct"), (int, float)):
        idx0 = indices[0]
        parts.append(f"{uni} ({idx0.get('name') or idx0.get('symbol')}) recorded a daily move of {idx0['change_pct']:+.2f}%.")
    if breadth.get("breadth_direction"):
        adv = breadth.get("advancers", 0)
        dec = breadth.get("decliners", 0)
        unch = breadth.get("unchanged", 0)
        adv_pct = breadth.get("advancing_pct")
        dec_pct = breadth.get("declining_pct")
        unch_pct = breadth.get("unchanged_pct")
        net_b = breadth.get("net_breadth")
        ratio = breadth.get("decliners_to_advancers_ratio")
        loaded_n = breadth.get("loaded_constituents")
        count_ctx = f" across {loaded_n} loaded constituents" if loaded_n else ""
        pct_ctx = (
            f" ({adv} advancers at {adv_pct:.2f}%, {dec} decliners at {dec_pct:.2f}%, {unch} unchanged at {unch_pct:.2f}%"
            + (f", net breadth {net_b:+d}" if isinstance(net_b, int) else "")
            + (f", decliners-to-advancers ratio {ratio:.2f}:1" if isinstance(ratio, (int, float)) else "")
            + ")"
            if isinstance(adv_pct, (int, float)) and isinstance(dec_pct, (int, float)) and isinstance(unch_pct, (int, float))
            else f" ({adv} advancers, {dec} decliners, {unch} unchanged)"
        )
        if breadth["breadth_direction"] == "Negative":
            parts.append(f"In {uni}, declining constituents substantially outnumbered advancing constituents{count_ctx}{pct_ctx}.")
        elif breadth["breadth_direction"] == "Positive":
            parts.append(f"In {uni}, advancing constituents outnumbered declining constituents{count_ctx}{pct_ctx}.")
        else:
            parts.append(f"Market breadth in {uni} was neutral{count_ctx}{pct_ctx}.")
    if canon_strong:
        parts.append(f"Strongest sectors: {', '.join(canon_strong)}.")
    if canon_weak:
        parts.append(f"Weakest sectors: {', '.join(canon_weak)}.")
    if breadth.get("approximate_coverage"):
        loaded_n = breadth.get("loaded_constituents")
        parts.append(
            f"Coverage is based on an approximate constituent list ({loaded_n} loaded constituents); "
            "full index completeness is not established."
        )
    elif breadth.get("partial_coverage") and (breadth.get("missing_constituents") or 0) > 0:
        loaded_n = breadth.get("loaded_constituents")
        total_n = breadth.get("expected_constituents")
        cov_pct = breadth.get("coverage_pct")
        missing_n = breadth.get("missing_constituents")
        parts.append(
            f"Coverage is partial ({loaded_n} of {total_n} constituents loaded, {cov_pct}%; {missing_n} missing); "
            f"breadth percentages reflect the {loaded_n} loaded constituents."
        )
    return " ".join(parts) or f"{uni} market summary generated from canonical snapshot."


def _canonical_sector_rankings(data: dict) -> tuple[list[str], list[str]]:
    """Compute strongest_sectors (descending) and weakest_sectors (ascending) strictly from canonical snapshot."""
    sa = data.get("sector_analysis") or {}
    if sa.get("is_single_sector_bank_universe"):
        bs = data.get("bank_subgroups") or {}
        sub_strong, sub_weak = [], []
        for grp_key, label in (("private_banks", "Private Banks"), ("psu_banks", "PSU Banks")):
            grp = bs.get(grp_key)
            if not grp:
                continue
            chg = grp.get("avg_change_pct")
            if isinstance(chg, (int, float)):
                if chg > 0:
                    sub_strong.append((chg, f"{label} ({chg:+.2f}%)"))
                elif chg < 0:
                    sub_weak.append((chg, f"{label} ({chg:+.2f}%)"))
        sub_strong.sort(key=lambda x: -x[0])
        sub_weak.sort(key=lambda x: x[0])
        return [s for _, s in sub_strong], [s for _, s in sub_weak]
    strong = [f"{s['sector']} ({s['absolute_return_pct']:+.2f}%)" for s in sa.get("strongest", [])]
    weak = [f"{s['sector']} ({s['absolute_return_pct']:+.2f}%)" for s in sa.get("weakest", [])]
    return strong, weak


def _benchmark_direction_mismatch(sentence: str, idx_comp: dict | None, indices: list[dict]) -> bool:
    if not idx_comp or idx_comp.get("mismatched_timestamps") or idx_comp.get("currency_mismatch"):
        return False
    rel_status = idx_comp.get("relative_status")
    p_sym = (idx_comp.get("primary_symbol") or "").lower()
    b_sym = (idx_comp.get("benchmark_symbol") or "").lower()
    name_map = {q["symbol"].lower(): (q.get("name") or "").lower() for q in indices if q.get("symbol")}
    p_name = name_map.get(p_sym, "")
    b_name = name_map.get(b_sym, "")
    low = sentence.lower()
    has_p = bool((p_sym and p_sym in low) or (p_name and p_name in low))
    has_b = bool((b_sym and b_sym in low) or (b_name and b_name in low))
    if not (has_p and has_b):
        return False
    p_pos = min((low.find(x) for x in (p_sym, p_name) if x and x in low), default=-1)
    b_pos = min((low.find(x) for x in (b_sym, b_name) if x and x in low), default=-1)
    primary_first = p_pos >= 0 and (b_pos < 0 or p_pos < b_pos)
    if rel_status == "underperformed":
        if primary_first and "outperform" in low:
            return True
        if not primary_first and "underperform" in low:
            return True
    elif rel_status == "outperformed":
        if primary_first and "underperform" in low:
            return True
        if not primary_first and "outperform" in low:
            return True
    return False


def _sanitize_pulse_output(out: MarketPulse, data: dict) -> tuple[MarketPulse, list[str], dict]:
    """Validate LLM output against deterministic breadth, sectors, benchmark, VIX, bank subgroups, events, and evidence."""
    breadth = data.get("breadth") or {}
    direction = breadth.get("breadth_direction")
    full_coverage = breadth.get("coverage_pct") == 100.0 or breadth.get("partial_coverage") is False
    sectors = data.get("sectors") or []
    sector_map = {s["sector"].lower(): float(s["avg_change_pct"]) for s in sectors if s.get("sector")}
    sector_rel = {s["sector"].lower(): s.get("relative_to_benchmark_pp") for s in sectors if s.get("sector")}
    positive_sectors = {s for s, v in sector_map.items() if v > FLAT_THRESHOLD_PCT}
    negative_sectors = {s for s, v in sector_map.items() if v < -FLAT_THRESHOLD_PCT}
    flat_sectors = {s for s, v in sector_map.items() if abs(v) <= FLAT_THRESHOLD_PCT}
    bank_sub = data.get("bank_subgroups") or {}
    idx_comp = data.get("index_comparison")
    indices = data.get("indices") or []
    primary_idx = indices[0] if indices else {}
    has_strong_recent = any(
        isinstance(primary_idx.get(k), (int, float)) and primary_idx[k] > 0.5
        for k in ("weekly_change_pct", "monthly_change_pct")
    )
    u_country = data.get("universe_country", "US")
    allowed_names = " ".join(i.get("name", "") for i in indices)
    headline_blob = " ".join(f"{h.get('headline', '')} {h.get('summary', '')}" for h in data.get("headlines", [])).lower()
    all_events = (data.get("upcoming_events") or []) + (data.get("released_events") or [])
    events_blob = " ".join(f"{e.get('event', '')} {e.get('country', '')}" for e in all_events).lower()
    evidence_blob = f"{headline_blob} {events_blob}"
    has_cross = bool(data.get("cross_asset"))
    vol = data.get("volatility") or {}
    vol_dir = vol.get("direction")
    no_actual_events = [
        e for e in all_events
        if not str(e.get("actual") or "").strip() and (e.get("event") or "").strip()
    ]
    neg_prev_events = [
        (e.get("event") or "").lower()
        for e in no_actual_events
        if str(e.get("previous") or "").strip().startswith("-")
    ]

    warns: list[str] = []
    removed_reasons: list[str] = []

    def _keep_sentence(s: str, *, role: str = "general") -> bool:
        low = s.lower()
        if _MALFORMED_KEY_RE.search(s):
            removed_reasons.append("malformed_schema_fragment")
            return False
        if _INTERNAL_METADATA_RE.search(s):
            removed_reasons.append("internal_metadata_leak")
            return False
        if unverified_numbers(s, data):
            removed_reasons.append("unverified_number")
            return False
        if _sector_pct_mismatch(s, sector_map, location=role):
            removed_reasons.append("sector_pct_mismatch")
            return False
        if _benchmark_direction_mismatch(s, idx_comp, indices):
            removed_reasons.append("benchmark_contradiction")
            return False
        if full_coverage and any(k in low for k in ("partial coverage", "partially covered", "incomplete coverage", "missing constituents")):
            removed_reasons.append("coverage_contradiction")
            return False
        if breadth.get("partial_coverage") and any(
            k in low
            for k in (
                "full 50-stock",
                "full universe",
                "full index coverage",
                "complete universe",
                "100% coverage",
                "all 50 constituents",
                "all 50 stocks",
            )
        ):
            removed_reasons.append("false_full_coverage_claim")
            return False
        if not has_cross and any(k in low for k in ("bitcoin", "btc-usd", "cryptocurrency")) and "bitcoin" not in headline_blob:
            removed_reasons.append("unsupported_cross_asset_claim")
            return False
        if _PREDICTION_RE.search(s):
            removed_reasons.append("unsupported_prediction")
            return False
        if _SENTIMENT_CAUSAL_RE.search(s) and not any(k in evidence_blob for k in ("inflation", "economic growth", "investor")):
            removed_reasons.append("unsupported_causal_claim")
            return False
        if any(k in low for k in ("geopolitical", "geopolitics", "tariff", "sanctions", "war ", "military conflict")) and not any(
            k in evidence_blob for k in ("geopolitical", "geopolitics", "tariff", "sanctions", "war", "conflict")
        ):
            removed_reasons.append("unsupported_geopolitical_claim")
            return False
        if any(k in low for k in ("economic uncertainty", "macro uncertainty", "macroeconomic uncertainty")) and "uncertainty" not in evidence_blob:
            removed_reasons.append("unsupported_uncertainty_claim")
            return False
        if not has_strong_recent and any(k in low for k in ("strong recent performance", "strong weekly performance", "strong monthly performance")):
            removed_reasons.append("unsupported_performance_claim")
            return False
        adv_pct, dec_pct = breadth.get("advancing_pct"), breadth.get("declining_pct")
        if isinstance(adv_pct, (int, float)) and isinstance(dec_pct, (int, float)) and abs(adv_pct - dec_pct) > 1.0:
            pcts_in_s = [float(m) for m in _PCT_RE.findall(s)]
            if any(abs(p - adv_pct) <= 0.15 for p in pcts_in_s) and "declin" in low and "advanc" not in low:
                removed_reasons.append("swapped_breadth_pct")
                return False
            if any(abs(p - dec_pct) <= 0.15 for p in pcts_in_s) and "advanc" in low and "declin" not in low:
                removed_reasons.append("swapped_breadth_pct")
                return False
        if direction == "Negative" and any(k in low for k in ("advancing stocks dominate", "advancers dominate", "advancers outnumber", "advancers lead", "positive breadth", "improving breadth", "evidence of improvement", "breadth improved", "market turnaround", "market reversal")):
            removed_reasons.append("breadth_contradiction")
            return False
        if direction == "Positive" and any(k in low for k in ("declining stocks dominate", "decliners dominate", "decliners outnumber", "decliners lead", "negative breadth")):
            removed_reasons.append("breadth_contradiction")
            return False
        if "vix" in low or "implied volatility" in low:
            if not vol:
                removed_reasons.append("vix_unavailable_claim")
                return False
            if vol_dir == "Falling" and any(k in low for k in ("vix rose", "vix climbed", "rising vix", "increasing volatility", "higher volatility expectations")):
                removed_reasons.append("vix_contradiction")
                return False
            if vol_dir == "Rising" and any(k in low for k in ("vix fell", "vix dropped", "falling vix", "decreasing volatility", "lower volatility expectations", "market crash")):
                removed_reasons.append("vix_contradiction")
                return False
        for ev in no_actual_events:
            ev_name = (ev.get("event") or "").lower()
            ev_hit = (ev_name and ev_name in low) or ("unemployment" in ev_name and "unemployment" in low) or ("fdi" in ev_name and "fdi" in low)
            if ev_hit and any(k in low for k in ("increased", "increasing", "rose", "rising", "declined", "declining", "fell", "falling", "dropped", "newly declining")):
                removed_reasons.append("event_without_actual_contradiction")
                return False
        if neg_prev_events and any(ev and ev in low for ev in neg_prev_events) and any(k in low for k in ("previous increased", "previous rose", "increase in previous", "newly declining")):
            removed_reasons.append("negative_previous_contradiction")
            return False
        if u_country == "IN" and "s&p 500" in low and "s&p 500" not in allowed_names.lower():
            removed_reasons.append("wrong_universe")
            return False
        if u_country == "IN" and "$" in s:
            removed_reasons.append("wrong_currency")
            return False
        if u_country == "US" and ("₹" in s or " inr" in low):
            removed_reasons.append("wrong_currency")
            return False
        if not data.get("headlines") and any(k in low for k in ("positive news", "encouraging news", "upbeat news", "favorable news")):
            removed_reasons.append("unsupported_news_claim")
            return False
        if "private banks vs psu banks" in low or "private vs psu" in low:
            removed_reasons.append("ambiguous_bank_ranking")
            return False
        # Sector direction and unsupported underperformance checks across all mentioned sectors
        for sec in sector_map:
            for match in re.finditer(rf"\b{re.escape(sec)}\b", low):
                pos, end = match.start(), match.end()
                win = low[max(0, pos - 20) : end + 45]
                if sec in positive_sectors and "relative" not in win:
                    if any(w in win for w in ("fell", "declined", "dropped", "slumped", "losses", "negative return", "bearish", "weakest")):
                        removed_reasons.append("sector_direction_mismatch")
                        return False
                    if "underperform" in win:
                        rel_v = sector_rel.get(sec)
                        if not _is_valid_sector_rel(rel_v) or rel_v >= -0.05:
                            removed_reasons.append("sector_direction_mismatch")
                            return False
                if sec in negative_sectors:
                    if any(w in win for w in ("positive performance", "bullish performance", "positive return", "bullish", "strongest")):
                        removed_reasons.append("sector_direction_mismatch")
                        return False
                    if "relative" not in win and any(w in win for w in ("rose", "gained", "rallied", "surged", "advanced")):
                        removed_reasons.append("sector_direction_mismatch")
                        return False
                if "outperform" in win and _has_unnegated_rel_phrase(win, _REL_POS_PHRASE_RE):
                    rel_v = sector_rel.get(sec)
                    if not _is_valid_sector_rel(rel_v) or rel_v <= 0.05:
                        removed_reasons.append("unsupported_outperformance")
                        return False
        if bank_sub:
            all_bank_neg = all(
                isinstance((bank_sub.get(k) or {}).get("avg_change_pct"), (int, float))
                and bank_sub[k]["avg_change_pct"] < 0
                for k in ("private_banks", "psu_banks")
                if bank_sub.get(k)
            )
            if all_bank_neg and "financials" in low and any(w in low for w in ("strongest", "positive", "gained", "bullish")):
                removed_reasons.append("negative_sector_in_bullish")
                return False
            for grp_key, grp_label in (("private_banks", "private bank"), ("psu_banks", "psu bank")):
                grp = bank_sub.get(grp_key) or {}
                chg = grp.get("avg_change_pct")
                if isinstance(chg, (int, float)) and grp_label in low and "relative" not in low:
                    if role == "bullish" and chg < 0:
                        removed_reasons.append("negative_sector_in_bullish")
                        return False
                    if role == "bearish" and chg > 0:
                        removed_reasons.append("positive_sector_in_bearish")
                        return False
        if role in ("bullish", "bearish"):
            tokens = re.split(f"({_THEME_CLAUSE_SPLIT_RE.pattern})", low)
            clause_entries: list[tuple[str, list[str], str]] = []
            prev_secs: list[str] = []
            sep_before = ""
            for idx_tok, tok in enumerate(tokens):
                if idx_tok % 2 == 1:
                    sep_before = tok.strip()
                    continue
                cl = tok.strip()
                if not cl:
                    continue
                explicit_secs = [sec for sec in sector_map if re.search(rf"\b{re.escape(sec)}\b", cl)]
                if explicit_secs:
                    clause_secs = explicit_secs
                    prev_secs = explicit_secs
                elif len(prev_secs) == 1 and _COORDINATING_SEP_RE.match(sep_before):
                    clause_secs = list(prev_secs)
                else:
                    clause_secs = []
                    prev_secs = []
                clause_entries.append((cl, clause_secs, sep_before))

            # Precompute which single-subject sectors have a valid coordinated relative clause in the same sentence
            rel_pos_secs = {
                sec
                for cl, secs, _ in clause_entries
                for sec in secs
                if _has_unnegated_rel_phrase(cl, _REL_POS_PHRASE_RE)
                and _is_valid_sector_rel(sector_rel.get(sec))
                and sector_rel[sec] > 0.05
            }
            rel_neg_secs = {
                sec
                for cl, secs, _ in clause_entries
                for sec in secs
                if _has_unnegated_rel_phrase(cl, _REL_NEG_PHRASE_RE)
                and _is_valid_sector_rel(sector_rel.get(sec))
                and sector_rel[sec] < -0.05
            }

            if role == "bearish":
                for cl, secs, _ in clause_entries:
                    for sec in secs:
                        if sec in positive_sectors:
                            if sec not in rel_neg_secs and not (
                                _has_unnegated_rel_phrase(cl, _REL_NEG_PHRASE_RE)
                                and _is_valid_sector_rel(sector_rel.get(sec))
                                and sector_rel[sec] < -0.05
                            ):
                                removed_reasons.append("positive_sector_in_bearish")
                                return False
                        elif sec in flat_sectors:
                            if not (
                                _has_unnegated_rel_phrase(cl, _REL_NEG_PHRASE_RE)
                                and _is_valid_sector_rel(sector_rel.get(sec))
                                and sector_rel[sec] < -0.05
                            ):
                                removed_reasons.append("flat_sector_in_bearish")
                                return False
            if role == "bullish":
                for cl, secs, _ in clause_entries:
                    for sec in secs:
                        if sec in negative_sectors:
                            if sec not in rel_pos_secs and not (
                                _has_unnegated_rel_phrase(cl, _REL_POS_PHRASE_RE)
                                and _is_valid_sector_rel(sector_rel.get(sec))
                                and sector_rel[sec] > 0.05
                            ):
                                removed_reasons.append("negative_sector_in_bullish")
                                return False
                        elif sec in flat_sectors:
                            if not (
                                _has_unnegated_rel_phrase(cl, _REL_POS_PHRASE_RE)
                                and _is_valid_sector_rel(sector_rel.get(sec))
                                and sector_rel[sec] > 0.05
                            ):
                                removed_reasons.append("flat_sector_in_bullish")
                                return False
        return True

    def _dedupe_clean(items: list[str], role: str = "general") -> list[str]:
        seen: set[str] = set()
        res: list[str] = []
        for it in items:
            norm = it.strip()
            if not norm or norm.lower() in seen or not _keep_sentence(norm, role=role):
                continue
            seen.add(norm.lower())
            res.append(norm)
        return res

    seen_ov: set[str] = set()
    ov_sentences: list[str] = []
    for s in _SENTENCE_SPLIT.split(out.overview.strip()):
        norm = s.strip()
        if norm and norm.lower() not in seen_ov and _keep_sentence(norm, role="overview"):
            seen_ov.add(norm.lower())
            ov_sentences.append(norm)
    clean_ov = " ".join(ov_sentences)
    if clean_ov and breadth.get("breadth_direction") and not any(k in clean_ov.lower() for k in ("declin", "advanc", "breadth")):
        adv, dec, unch = breadth.get("advancers", 0), breadth.get("decliners", 0), breadth.get("unchanged", 0)
        adv_pct, dec_pct, unch_pct = breadth.get("advancing_pct"), breadth.get("declining_pct"), breadth.get("unchanged_pct")
        net_b, ratio = breadth.get("net_breadth"), breadth.get("decliners_to_advancers_ratio")
        if isinstance(adv_pct, (int, float)) and isinstance(dec_pct, (int, float)) and isinstance(unch_pct, (int, float)):
            clean_ov = (
                f"{clean_ov} Market breadth was {breadth['breadth_direction'].lower()} "
                f"({adv} advancers at {adv_pct:.2f}%, {dec} decliners at {dec_pct:.2f}%, {unch} unchanged at {unch_pct:.2f}%"
                + (f", net breadth {net_b:+d}" if isinstance(net_b, int) else "")
                + (f", decliners-to-advancers ratio {ratio:.2f}:1" if isinstance(ratio, (int, float)) else "")
                + ")."
            )
    if clean_ov and breadth.get("approximate_coverage"):
        low_ov = clean_ov.lower()
        if not any(k in low_ov for k in ("approximate", "partial", "loaded constituent")):
            loaded_n = breadth.get("loaded_constituents")
            cov_clause = (
                f"Coverage reflects an approximate list of {loaded_n} loaded constituents rather than confirmed full-index membership."
                if loaded_n
                else "Coverage reflects an approximate constituent list rather than confirmed full-index membership."
            )
            clean_ov = f"{clean_ov} {cov_clause}"
    elif clean_ov and breadth.get("partial_coverage") and (breadth.get("missing_constituents") or 0) > 0:
        low_ov = clean_ov.lower()
        loaded_n = breadth.get("loaded_constituents")
        total_n = breadth.get("expected_constituents")
        cov_pct = breadth.get("coverage_pct")
        missing_n = breadth.get("missing_constituents")
        if not any(k in low_ov for k in ("partial", "incomplete", "missing", f"of {total_n}")):
            clean_ov = (
                f"{clean_ov} Coverage is partial ({loaded_n} of {total_n} constituents loaded, {cov_pct}%; "
                f"{missing_n} missing); breadth percentages reflect the {loaded_n} loaded constituents."
            )
    bullish = _dedupe_clean(out.bullish_themes, role="bullish")
    bearish = _dedupe_clean(out.bearish_themes, role="bearish")
    bull_low = {b.lower() for b in bullish}
    bearish = [b for b in bearish if b.lower() not in bull_low or "relative" in b.lower()]

    # Do not allow the same VIX observation in both bullish and bearish themes
    bull_has_vix = any("vix" in b.lower() for b in bullish)
    bear_has_vix = any("vix" in b.lower() for b in bearish)
    if bull_has_vix and bear_has_vix:
        if vol_dir == "Rising":
            bullish = [b for b in bullish if "vix" not in b.lower()]
        elif vol_dir == "Falling":
            bearish = [b for b in bearish if "vix" not in b.lower()]
        else:
            bullish = [b for b in bullish if "vix" not in b.lower()]
            bearish = [b for b in bearish if "vix" not in b.lower()]
        removed_reasons.append("vix_contradiction")

    if "malformed_schema_fragment" in removed_reasons:
        warns.append("Removed malformed JSON/key fragment from generated output.")
    if "internal_metadata_leak" in removed_reasons:
        warns.append("Removed internal metadata identifier from generated prose.")
    if "unsupported_prediction" in removed_reasons:
        warns.append("Removed unsupported forward-looking prediction from generated output.")
    if "unsupported_causal_claim" in removed_reasons:
        warns.append("Removed unsupported causal/sentiment explanation lacking source evidence.")
    if "benchmark_contradiction" in removed_reasons:
        warns.append("Removed reversed or contradictory benchmark comparison.")
    if "coverage_contradiction" in removed_reasons:
        warns.append("Removed contradictory partial-coverage claim when full coverage was reported.")
    if "breadth_contradiction" in removed_reasons or "swapped_breadth_pct" in removed_reasons:
        warns.append("Removed contradictory or swapped market breadth claim.")
    if "sector_pct_mismatch" in removed_reasons or "sector_direction_mismatch" in removed_reasons or "unsupported_outperformance" in removed_reasons:
        warns.append("Removed sector claim that contradicted the canonical sector return, direction, or benchmark comparison.")
    if any(r in removed_reasons for r in ("unsupported_cross_asset_claim", "unsupported_geopolitical_claim", "unsupported_uncertainty_claim", "unsupported_performance_claim")):
        warns.append("Removed unsupported narrative claim not grounded in source headlines, events, or return data.")
    if "vix_contradiction" in removed_reasons or "vix_unavailable_claim" in removed_reasons:
        warns.append("Removed inaccurate or unsupported VIX volatility claim.")
    if "event_without_actual_contradiction" in removed_reasons or "negative_previous_contradiction" in removed_reasons:
        warns.append("Removed unsupported economic event increase/decline claim lacking actual release data.")
    if "wrong_universe" in removed_reasons:
        warns.append("Removed off-universe index reference.")
    if "wrong_currency" in removed_reasons:
        warns.append("Removed mismatched currency claim.")
    if any(r in removed_reasons for r in ("positive_sector_in_bearish", "negative_sector_in_bullish", "flat_sector_in_bearish", "flat_sector_in_bullish")):
        warns.append("Removed sector theme contradicting deterministic sector classification.")

    meta = {"removed_reasons": list(dict.fromkeys(removed_reasons)), "sanitized": bool(removed_reasons)}
    if meta["sanitized"]:
        log.warning("market pulse sanitized reasons=%s", meta["removed_reasons"])

    canon_strong, canon_weak = _canonical_sector_rankings(data)
    final_ov = clean_ov or _deterministic_overview_fallback(data, canon_strong, canon_weak)
    cleaned = out.model_copy(
        update={
            "overview": final_ov,
            "bullish_themes": bullish,
            "bearish_themes": bearish,
            "strongest_sectors": canon_strong,
            "weakest_sectors": canon_weak,
            "upcoming_events": _dedupe_clean(out.upcoming_events),
            "limitations": _dedupe_clean(out.limitations),
        }
    )
    return cleaned, warns, meta


def _with_canonical_rankings(out: MarketPulse, data: dict) -> MarketPulse:
    """Apply canonical strongest/weakest rankings (including empty lists) before emptiness checks."""
    canon_strong, canon_weak = _canonical_sector_rankings(data)
    return out.model_copy(update={"strongest_sectors": canon_strong, "weakest_sectors": canon_weak})


def _ensure_non_empty_pulse(out: MarketPulse, data: dict, conf: Confidence) -> tuple[MarketPulse, list[str]]:
    out = _with_canonical_rankings(out, data)
    if not _is_empty_pulse(out):
        cleaned, warns, _ = _sanitize_pulse_output(out.model_copy(update={"confidence": conf}), data)
        if cleaned.overview.strip():
            return cleaned, warns
    log.warning(
        "market pulse empty before/after sanitization; attempting controlled regeneration universe=%s overview_empty=%s",
        data.get("universe"), not bool(out.overview.strip()),
    )
    messages = [
        {"role": "system", "content": PULSE},
        {"role": "user", "content": json.dumps({"task": "Daily market pulse", "data": data}, default=str)},
        {
            "role": "user",
            "content": (
                "Your previous response had an empty overview or empty analysis arrays. "
                "Populate overview, strongest_sectors, weakest_sectors, and themes using ONLY the provided data."
            ),
        },
    ]
    stage = "regeneration_call"
    res = None
    try:
        res = get_llm().chat(messages, json_mode=True, temperature=0.1, max_tokens=1500)
        stage = "regeneration_parsing"
        parsed = runtime._coerce_for_schema(runtime.parse_json_object(res.text), MarketPulse)
        stage = "regeneration_validation"
        regen = _with_canonical_rankings(MarketPulse.model_validate(parsed), data)
        if not _is_empty_pulse(regen):
            stage = "regeneration_sanitization"
            cleaned, warns, _ = _sanitize_pulse_output(regen.model_copy(update={"confidence": conf}), data)
            if cleaned.overview.strip():
                return cleaned, warns
        log.warning(
            "market pulse regeneration still empty provider=%s model=%s response_type=%s raw_len=%d",
            res.provider, res.model, "empty" if not res.text.strip() else "json_empty_fields", len(res.text),
        )
    except LLMError as e:
        log.warning("market pulse regeneration provider error stage=%s error_type=%s", stage, type(e).__name__)
        raise runtime._provider_error(e) from None
    except (runtime.OutputError, ValidationError) as e:
        details = (
            "; ".join(f"{'.'.join(map(str, x['loc']))} [{x['type']}]: {x['msg']}" for x in e.errors())
            if isinstance(e, ValidationError)
            else str(e)
        )
        log.warning(
            "market pulse regeneration failed provider=%s model=%s stage=%s error_type=%s details=%s",
            getattr(res, "provider", "unknown"), getattr(res, "model", "unknown"), stage, type(e).__name__, details[:400],
        )
        raise HTTPException(502, "The AI model returned an answer that could not be validated. Please try again.") from None
    raise HTTPException(502, "The AI model returned an empty market pulse. Please retry.")


def raise_empty() -> None:
    raise HTTPException(503, "Market data and news are both unavailable right now, so no briefing can be generated.")


def pulse(db: Session, user: User | None, body: PulseRequest) -> Envelope[MarketPulse]:
    data, warns, latest = snapshot(db, body, cross=False, window_s=24 * 3600, include_watchlist=False)
    if not data["indices"] and not data["headlines"] and not data["sectors"] and not data.get("bank_subgroups"):
        raise_empty()
    conf, conf_reasons = compute_pulse_confidence(data, warns)
    env = runtime.run(
        db,
        user,
        purpose="market_pulse",
        system=PULSE,
        task="Daily market pulse",
        data=data,
        schema=MarketPulse,
        data_ts=iso(latest),
        sources=["Index quotes (delayed)", "Constituent & sector breadth", "News feed", "Economic & corporate events"],
        warnings=warns,
        max_tokens=1500,
        regenerate=body.regenerate,
        ttl=300,
        post=lambda out, d: _ensure_non_empty_pulse(out, d, conf),
        computed={
            "breadth": data["breadth"],
            "index_comparison": data["index_comparison"],
            "volatility": data.get("volatility"),
            "sector_analysis": data["sector_analysis"],
            "bank_subgroups": data.get("bank_subgroups"),
            "confidence_reasons": conf_reasons,
            "source_status": data["source_status"],
        },
    )
    canon_strong, canon_weak = _canonical_sector_rankings(data)
    env.result["strongest_sectors"] = canon_strong
    env.result["weakest_sectors"] = canon_weak

    final_conf: Confidence = conf
    critical_warn = any(
        k in w.lower()
        for w in env.meta.warnings
        for k in (
            "malformed", "prediction", "causal", "benchmark", "contradicted", "contradictory",
            "partial-coverage", "economic event", "vix", "mismatched currency", "off-universe",
            "index identity", "swapped",
        )
    )
    if data.get("index_identity_valid") is False or (data.get("breadth") or {}).get("breadth_valid") is False:
        critical_warn = True
    if env.meta.unverified_numbers or critical_warn:
        final_conf = "Low"
        if isinstance(env.data, dict):
            env.data.setdefault("confidence_reasons", []).append(
                "Post-generation validation detected critical contradictions or unverified numbers."
            )
    elif env.meta.warnings and final_conf == "High":
        final_conf = "Medium"
        if isinstance(env.data, dict):
            env.data.setdefault("confidence_reasons", []).append("Post-generation validation warnings downgraded confidence to Medium.")
    env.meta.confidence = final_conf
    env.result["confidence"] = final_conf
    log.info("market pulse completed universe=%s confidence=%s warnings=%d", body.universe, final_conf, len(env.meta.warnings))
    return env


def intelligence(db: Session, user: User | None, body: PulseRequest) -> Envelope[IntelligenceBriefing]:
    data, warns, latest = snapshot(db, body, cross=True, window_s=7 * 86400)
    if not data["indices"] and not data["headlines"]:
        raise_empty()
    return runtime.run(
        db,
        user,
        purpose="market_intel",
        system=INTEL,
        task="Market intelligence briefing",
        data=data,
        schema=IntelligenceBriefing,
        data_ts=iso(latest),
        sources=["Index, cross-asset and watchlist quotes (delayed)", "News feed", "Economic calendar"],
        warnings=warns,
        max_tokens=1600,
        regenerate=body.regenerate,
        ttl=300,
    )
