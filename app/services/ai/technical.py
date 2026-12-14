"""Technical & Smart-Money explainer. Indicators and SMC layers are computed by existing code; the model only interprets them."""
from datetime import UTC, datetime

import pandas as pd
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.llm.verify import unverified_numbers
from app.models import User
from app.schemas.ai_insights import Envelope, TechnicalExplanation, TechnicalRequest
from app.services import market_service as ms
from app.services.ai import runtime
from app.services.ai.common import age_warning, iso, prune, valid_symbol

PROMPT = build(
    """Explain the current technical picture of data.symbol on data.timeframe using ONLY data.indicators, data.price_vs_averages and
data.smc. Cover: trend direction (use data.smc.bias and the SMA alignment; trend must be Bullish, Bearish or Neutral), indicator
confluence (do SMA position, RSI and MACD agree or conflict?), bullish and bearish factors, SMC observations (last BOS/CHoCH,
untested order blocks and fair value gaps near price), key_levels (ONLY prices that appear in data: SMA values, zone/order-block/FVG
edges, swing prices), 1-3 hypothetical scenarios each with the condition that would invalidate it, and overall invalidation_conditions.
Scenarios are conditional ("if price holds above X..."), never signals or guarantees. Mention the timeframe and the as_of time.
If data.smc is null say SMC layers were unavailable.""",
    """{"trend": "Bullish|Bearish|Neutral", "summary": "...", "indicator_confluence": "...", "bullish_factors": ["..."],
 "bearish_factors": ["..."], "smc_observations": ["..."], "key_levels": [{"label": "...", "price": 0.0,
 "kind": "support|resistance|order_block|fvg|liquidity|other"}], "scenarios": [{"name": "...", "description": "...",
 "invalidation": "..."}], "invalidation_conditions": ["..."], "confidence": "High|Medium|Low"}""",
)


def indicators(df: pd.DataFrame) -> dict:
    c = df["close"]
    out: dict = {}
    for n in (20, 50, 200):
        if len(c) >= n:
            out[f"sma{n}"] = round(float(c.rolling(n).mean().iloc[-1]), 4)
    if len(c) > 14:
        d = c.diff()
        up, dn = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean(), (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        rs = up.iloc[-1] / dn.iloc[-1] if dn.iloc[-1] else float("inf")
        out["rsi14"] = round(float(100 - 100 / (1 + rs)), 2)
    if len(c) >= 35:
        macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
        sig = macd.ewm(span=9, adjust=False).mean()
        out["macd"], out["macd_signal"] = round(float(macd.iloc[-1]), 4), round(float(sig.iloc[-1]), 4)
    w = df.iloc[-252:]
    out["high_252_bars"], out["low_252_bars"] = round(float(w["high"].max()), 4), round(float(w["low"].min()), 4)
    return out


def _d(t: int) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M")


def smc_for_prompt(read: dict | None) -> dict | None:
    if not read:
        return None

    def zone(z: dict) -> dict:
        return prune({"direction": z["dir"], "low": z["lo"], "high": z["hi"], "formed": _d(z["time"]), "status": z.get("status"),
                      "distance_pct_from_price": z.get("dist_pct")})

    ev = read.get("events") or []
    return prune({
        "bias": read["bias"], "regime": read.get("regime"), "atr": read["atr"],
        "last_structure_event": ({"type": read["last_event"]["type"], "direction": read["last_event"]["dir"], "level": read["last_event"]["level"],
                                  "at": _d(read["last_event"]["time"])} if read.get("last_event") else None),
        "recent_structure_events": [{"type": e["type"], "direction": e["dir"], "level": e["level"], "at": _d(e["time"])} for e in ev[-6:]],
        "order_blocks": [zone(z) for z in read.get("order_blocks", [])],
        "fair_value_gaps": [zone(z) for z in read.get("fvgs", [])],
        "support_resistance_zones": [{k: z[k] for k in ("type", "low", "high", "touches")} for z in read.get("zones", [])],
        "recent_swings": [{"label": s["label"], "price": s["price"], "at": _d(s["time"])} for s in read.get("swings", [])[-8:]],
        "session": read.get("session"),
    })


def _guard_levels(out: TechnicalExplanation, data: dict) -> tuple[TechnicalExplanation, list[str]]:
    """Business rule: every key level must be a price that was supplied, not one the model made up."""
    ok = [lv for lv in out.key_levels if not unverified_numbers(repr(lv.price), data)]
    warns = [f"{len(out.key_levels) - len(ok)} AI-suggested price level(s) were removed because they are not in the computed data."] \
        if len(ok) != len(out.key_levels) else []
    return out.model_copy(update={"key_levels": ok}), warns


def context(symbol: str, tf: str) -> tuple[dict, list[str], int]:
    if tf not in ms.CANDLE_RANGES:
        raise HTTPException(422, "Unsupported timeframe: use " + ", ".join(ms.CANDLE_RANGES))
    sym = valid_symbol(symbol)
    try:
        rows = ms.candles(sym, tf)
        read = ms.smc_read(sym, tf)
    except ms.UpstreamError:
        raise HTTPException(502, "Market data provider unavailable") from None
    if not rows or len(rows) < 30:
        raise HTTPException(422, "Not enough price history on this timeframe to analyse.")
    df = pd.DataFrame(rows)
    ind = indicators(df)
    last = float(df["close"].iloc[-1])
    last_t = int(df["time"].iloc[-1])
    vs = {k: round((last / v - 1) * 100, 2) for k, v in ind.items() if k.startswith("sma") and v}
    warns = []
    if read is None:
        warns.append("Smart-money layers could not be computed for this chart.")
    if "sma200" not in ind:
        warns.append("Fewer than 200 bars are available, so the 200 SMA is not computed.")
    if (w := age_warning(last_t, 4 * 86400 if tf in ("1D", "1W", "1M") else 6 * 3600, "The latest candle")):
        warns.append(w + " Markets may be closed or the data delayed.")
    data = {"symbol": sym, "timeframe": tf, "as_of": _d(last_t) + " (exchange-local candle time)",
            "bars_used": len(df), "last_close": round(last, 4), "indicators": ind, "price_vs_averages": {f"pct_vs_{k}": v for k, v in vs.items()},
            "smc": smc_for_prompt(read)}
    return data, warns, last_t


def explain(db: Session, user: User, body: TechnicalRequest) -> Envelope[TechnicalExplanation]:
    data, warns, t = context(body.symbol, body.timeframe)
    return runtime.run(db, user, purpose="chart_explain", system=PROMPT, task="Technical and SMC setup explanation", data=data,
                       schema=TechnicalExplanation, data_ts=iso(t), sources=["Market candles", "Computed indicators and SMC layers"],
                       warnings=warns, max_tokens=1800, regenerate=body.regenerate, post=_guard_levels, ttl=300,  # type: ignore[arg-type]
                       computed={"indicators": data["indicators"], "last_close": data["last_close"]})
