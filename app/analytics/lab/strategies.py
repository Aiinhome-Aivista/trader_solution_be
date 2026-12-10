"""The strategy library. Each strategy is fn(f) -> (signal, stop): a signal at bar i is acted on at bar i+1's open,
with the stop level fixed before entry. All are long-only (delivery/cash trading); `kind` is 'trend' or 'mr'."""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.analytics.lab.indicators import X, shift


def _rmax(x, n):
    return pd.Series(x).rolling(n).max().values


def _rmin(x, n):
    return pd.Series(x).rolling(n).min().values


def s_breakout20(f):
    return X(f["c"] > f["hh20"]) & f["uptrend"], f["c"] - 2 * f["atr"]


def s_breakout55(f):
    return X(f["c"] > f["hh55"]) & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_52wk(f):
    return X(f["c"] > f["hh252"]) & X(f["v"] > 1.5 * f["vavg"]), f["c"] - 2.5 * f["atr"]


def s_pullback20(f):
    touch = X(f["l"] <= f["ema20"]) & X(f["c"] > f["ema20"]) & X(f["c"] > f["o"])
    return touch & f["uptrend"], np.fmin(f["l"], shift(f["l"])) - 0.5 * f["atr"]


def s_pullback50(f):
    touch = X(f["l"] <= f["sma50"] * 1.01) & X(f["c"] > f["sma50"]) & X(f["c"] > f["o"])
    return touch & X(f["c"] > f["sma200"]) & X(f["sma50"] > f["sma200"]), f["l"] - 0.5 * f["atr"]


def s_rsi2(f):
    return X(f["rsi2"] < 10) & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_3down(f):
    d3 = X(f["c"] < shift(f["c"])) & X(shift(f["c"]) < shift(f["c"], 2)) & X(shift(f["c"], 2) < shift(f["c"], 3))
    return d3 & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_bb_low(f):
    return X(f["c"] < f["bbl"]) & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_squeeze(f):
    tight = X(shift(f["bbw"]) <= shift(f["bbw_min"]) * 1.1)
    return tight & X(f["c"] > f["bbu"]) & X(f["c"] > f["sma200"]), f["sma20"] - 0.5 * f["atr"]


def s_nr7(f):
    was = shift(f["nr7"].astype(float), 1, 0) > 0
    return was & X(f["c"] > shift(f["h"])) & f["uptrend"], shift(f["l"]) - 0.3 * f["atr"]


def s_inside(f):
    was = shift(f["inside"].astype(float), 1, 0) > 0
    return was & X(f["c"] > shift(f["h"], 2)) & f["uptrend"], shift(f["l"]) - 0.3 * f["atr"]


def s_flag(f):
    pole = (shift(f["c"], 5) / shift(f["c"], 15) - 1) * 100
    fh = shift(_rmax(f["h"], 5))
    fl = shift(_rmin(f["l"], 5))
    ok = X(pole > 12) & X((fh - fl) < 2.0 * f["atr"]) & X(f["c"] > fh)
    return ok & X(f["c"] > f["sma50"]), fl - 0.3 * f["atr"]


def s_ema_cross(f):
    x = X(f["ema20"] > f["sma50"]) & X(shift(f["ema20"]) <= shift(f["sma50"]))
    return x & X(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


def s_golden(f):
    x = X(f["sma50"] > f["sma200"]) & X(shift(f["sma50"]) <= shift(f["sma200"]))
    return x, f["c"] - 3 * f["atr"]


def s_macd(f):
    x = X(f["macd"] > f["macds"]) & X(shift(f["macd"]) <= shift(f["macds"])) & X(f["macd"] > 0)
    return x & f["uptrend"], f["c"] - 2.5 * f["atr"]


def s_supertrend(f):
    return (f["st"] > 0) & (shift(f["st"]) < 0) & X(f["c"] > f["sma200"]), f["stl"]


def s_adx(f):
    strong = X(f["adx"] > 25) & X(f["pdi"] > f["mdi"])
    dip = X(f["c"] > f["ema10"]) & X(shift(f["c"]) <= shift(f["ema10"]))
    return strong & dip & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


def s_engulf(f):
    near = X(f["l"] <= f["ema20"] * 1.01)
    return f["bull_engulf"] & near & f["uptrend"], np.fmin(f["l"], shift(f["l"])) - 0.3 * f["atr"]


def s_hammer(f):
    near = X(f["l"] <= f["sma50"] * 1.01) | X(f["l"] <= f["ema20"])
    return f["hammer"] & near & f["uptrend"], f["l"] - 0.3 * f["atr"]


def s_pocket(f):
    v, c = f["v"], f["c"]
    down_v = np.where(c < shift(c), v, 0)
    mx = shift(_rmax(down_v, 10))
    sig = X(c > shift(c)) & X(v > mx) & X(c > f["ema10"]) & f["uptrend"] & X(f["l"] <= f["sma50"] * 1.05)
    return sig, f["c"] - 2 * f["atr"]


def s_gap_go(f):
    return X(f["gap"] > 3) & X(f["v"] > 2.5 * f["vavg"]) & X(f["c"] > f["o"]) & X(f["c"] > f["sma50"]), f["l"] - 0.3 * f["atr"]


def s_vcp(f):
    r10 = shift(_rmax(f["h"], 10)) - shift(_rmin(f["l"], 10))
    near = X(f["c"] >= 0.92 * f["hh252"])
    hh10 = shift(_rmax(f["h"], 10))
    sig = X(r10 < 1.8 * f["atr"] * 2) & near & X(f["c"] > hh10) & f["uptrend"] & X(f["v"] > 1.3 * f["vavg"])
    return sig, shift(_rmin(f["l"], 10)) - 0.3 * f["atr"]


def s_rs_leader(f):
    dip = X(f["c"] > f["ema10"]) & X(shift(f["c"]) <= shift(f["ema10"]))
    return dip & X(f["rs63"] > 15) & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


@dataclass(frozen=True)
class Strategy:
    id: str
    name: str
    kind: str  # "trend" or "mr" (mean reversion)
    fn: Callable
    rule: str


STRATEGIES: list[Strategy] = [
    Strategy("breakout20", "20-day breakout", "trend", s_breakout20, "Close above the prior 20-day high in an uptrend. Stop 2 ATR below."),
    Strategy(
        "breakout55",
        "55-day breakout (Turtle)",
        "trend",
        s_breakout55,
        "Close above the prior 55-day high in an uptrend. Stop 2.5 ATR below.",
    ),
    Strategy(
        "high52_vol", "52-week high + volume", "trend", s_52wk, "Close above the prior 52-week high on volume 1.5x the 50-day average."
    ),
    Strategy(
        "pullback20", "Pullback to 20 EMA", "trend", s_pullback20, "Uptrend; low tags the 20 EMA, then closes above it on an up candle."
    ),
    Strategy(
        "pullback50", "Pullback to 50 SMA", "trend", s_pullback50, "Above the 200 SMA with 50 over 200; low tags the 50 SMA, closes up."
    ),
    Strategy("rsi2", "RSI(2) dip", "mr", s_rsi2, "2-period RSI under 10 while above the 200 SMA (short-term washout in an uptrend)."),
    Strategy("three_down", "3 down days in uptrend", "mr", s_3down, "Three lower closes in a row inside an uptrend."),
    Strategy("bb_low", "Close under lower Bollinger", "mr", s_bb_low, "Close below the lower Bollinger band while above the 200 SMA."),
    Strategy(
        "squeeze",
        "Volatility squeeze break",
        "trend",
        s_squeeze,
        "Bollinger width near its 120-day low, then a close above the upper band.",
    ),
    Strategy("nr7", "NR7 breakout", "trend", s_nr7, "Narrowest range of 7 days, then a close above its high, in an uptrend."),
    Strategy(
        "inside_day", "Inside-day breakout", "trend", s_inside, "Inside day, then a close above the mother bar's high, in an uptrend."
    ),
    Strategy("bull_flag", "Bull flag", "trend", s_flag, "A 12%+ pole in 10 days, a tight 5-day flag, then a close above the flag."),
    Strategy("ema_cross", "EMA20/SMA50 cross", "trend", s_ema_cross, "20 EMA crosses above the 50 SMA while above the 200 SMA."),
    Strategy("golden_cross", "Golden cross", "trend", s_golden, "50 SMA crosses above the 200 SMA."),
    Strategy("macd_cross", "MACD cross > 0", "trend", s_macd, "MACD crosses above its signal line while positive, in an uptrend."),
    Strategy(
        "supertrend",
        "Supertrend flip",
        "trend",
        s_supertrend,
        "Supertrend turns bullish while above the 200 SMA. Stop at the Supertrend line.",
    ),
    Strategy("adx_dip", "ADX trend dip-buy", "trend", s_adx, "ADX over 25 with +DI over -DI; buy the close back above the 10 EMA."),
    Strategy("engulf_ema", "Bullish engulfing @EMA", "trend", s_engulf, "Bullish engulfing candle at the 20 EMA in an uptrend."),
    Strategy("hammer_ma", "Hammer @MA", "trend", s_hammer, "Hammer candle at the 50 SMA or 20 EMA in an uptrend."),
    Strategy(
        "pocket_pivot", "Pocket pivot", "trend", s_pocket, "Up day on volume above any down-day volume of the last 10, near the 50 SMA."
    ),
    Strategy("gap_go", "Gap & go (volume)", "trend", s_gap_go, "Gap up over 3% on 2.5x volume, closing above its open and the 50 SMA."),
    Strategy("vcp", "VCP tightening break", "trend", s_vcp, "Tight 10-day range near the 52-week high, then a break on volume."),
    Strategy(
        "rs_leader",
        "RS leader dip-buy",
        "trend",
        s_rs_leader,
        "Outperforming the benchmark by 15%+ over 63 days; buy the close back above the 10 EMA.",
    ),
]
BY_ID = {s.id: s for s in STRATEGIES}


@dataclass(frozen=True)
class ExitRule:
    id: str
    name: str
    max_days: int
    rule: str


EXITS: list[ExitRule] = [
    ExitRule("trail3", "Trailing stop", 120, "Stop trails 3 ATR under the highest close and moves to breakeven after +1R. Max 120 days."),
    ExitRule("ema20", "20 EMA exit", 120, "Exit on a close below the 20 EMA (or the initial stop). Max 120 days."),
    ExitRule("rr2_20", "2R target", 20, "Take profit at +2R or stop out. Max 20 days."),
    ExitRule("rr3_40", "3R target", 40, "Take profit at +3R or stop out. Max 40 days."),
    ExitRule("time5", "5-day hold", 5, "Initial stop, otherwise exit after 5 days."),
    ExitRule("time10", "10-day hold", 10, "Initial stop, otherwise exit after 10 days."),
    ExitRule(
        "mr5",
        "Mean-reversion exit",
        10,
        "Exit when the close is back above the 5-day average. Max 10 days. Mean-reversion strategies only.",
    ),
]
EXIT_BY_ID = {e.id: e for e in EXITS}


def allowed_exits(strategy: Strategy) -> list[ExitRule]:
    return [e for e in EXITS if not (strategy.kind == "trend" and e.id == "mr5")]
