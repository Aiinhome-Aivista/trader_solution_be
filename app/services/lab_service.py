"""Strategy Lab: load daily history, run the backtest engine, shape the response."""

import numpy as np
import pandas as pd

from app.analytics.lab import costs
from app.analytics.lab import engine as E
from app.analytics.lab.features import bench_table
from app.analytics.lab.strategies import BY_ID, EXIT_BY_ID, EXITS, STRATEGIES, allowed_exits
from app.services import market_service as ms

UpstreamError = ms.UpstreamError
HISTORY_TTL = 15 * 60
MAX_CURVE_POINTS = 1200


class NotEnoughHistory(Exception):
    pass


def benchmark_symbol(symbol: str) -> str:
    return "^NSEI" if costs.is_india(symbol) else "^GSPC"


def _frame(symbol: str) -> pd.DataFrame:
    def load():
        r = ms._chart(symbol, "10y", "1d")
        q = r["indicators"]["quote"][0]
        rows = [
            (t, q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i] or 0)
            for i, t in enumerate(r.get("timestamp") or [])
            if None not in (q["open"][i], q["high"][i], q["low"][i], q["close"][i])
        ]
        d = pd.DataFrame(rows, columns=["t", "open", "high", "low", "close", "volume"])
        d.index = pd.to_datetime(d.pop("t"), unit="s")
        return d

    return ms._cached(f"lab:{symbol}", HISTORY_TTL, load)


def _prepared(symbol: str) -> tuple[dict, str | None]:
    df = _frame(symbol)
    bsym = benchmark_symbol(symbol)
    try:
        bench = bench_table(_frame(bsym)) if bsym != symbol else None
    except UpstreamError:
        bench, bsym = None, None  # the market filter degrades to neutral and the response says so
    f = E.prepare(df, bench)
    if f is None:
        raise NotEnoughHistory(f"{symbol} has fewer than {E.MIN_BARS} daily bars")
    return f, bsym if bench is not None else None


def _cost(symbol: str, profile: str | None, custom_bps: float | None) -> tuple[str, float]:
    p = profile or costs.default_profile(symbol)
    return p, costs.round_trip(p, custom_bps)  # raises ValueError on bad input


def catalog() -> dict:
    return {
        "strategies": [
            {"id": s.id, "name": s.name, "kind": s.kind, "rule": s.rule, "exits": [e.id for e in allowed_exits(s)]} for s in STRATEGIES
        ],
        "exits": [{"id": e.id, "name": e.name, "rule": e.rule} for e in EXITS],
        "cost_profiles": [{"id": k, "description": v} for k, v in costs.PROFILES.items()],
    }


def _decimate(curve: list[dict]) -> list[dict]:
    if len(curve) <= MAX_CURVE_POINTS:
        return curve
    k = -(-len(curve) // MAX_CURVE_POINTS)
    return curve[::k] + ([curve[-1]] if (len(curve) - 1) % k else [])


def backtest(symbol: str, strategy: str, exit_id: str, profile: str | None, custom_bps: float | None, capital: float) -> dict:
    if strategy not in BY_ID:
        raise ValueError("unknown strategy")
    st = BY_ID[strategy]
    if exit_id not in {e.id for e in allowed_exits(st)}:
        raise ValueError("this exit rule cannot be used with that strategy")
    prof, cost = _cost(symbol, profile, custom_bps)
    f, bench = _prepared(symbol)
    tr = E.trades_for(f, strategy, exit_id, cost)
    curve = E.equity_curve(f, tr, cost, capital)
    sig, stop = st.fn(f)
    last = bool(np.asarray(sig, bool)[-1]) and bool(np.isfinite(stop[-1])) and stop[-1] < f["c"][-1]
    return {
        "symbol": symbol,
        "strategy": {"id": st.id, "name": st.name, "kind": st.kind, "rule": st.rule},
        "exit": {"id": exit_id, "name": EXIT_BY_ID[exit_id].name, "rule": EXIT_BY_ID[exit_id].rule},
        "cost": {"profile": prof, "round_trip_pct": round(cost * 100, 3), "description": costs.PROFILES[prof]},
        "benchmark": bench,
        "bars": int(f["n"]),
        "from": curve[0]["date"] if curve else None,
        "to": curve[-1]["date"] if curve else None,
        "capital": capital,
        "stats": E.stats(tr),
        "curve_stats": E.summarize_curve(curve),
        "curve": _decimate(curve),
        "trades": [{k: v for k, v in t.items() if k not in ("entry_i", "exit_i")} for t in tr],
        "setup_on_last_bar": {
            "date": f["date"][-1].isoformat(),
            "triggered": last,
            "stop": round(float(stop[-1]), 4) if last else None,
            "close": round(float(f["c"][-1]), 4),
        },
    }


def leaderboard(symbol: str, profile: str | None, custom_bps: float | None, min_trades: int = 8) -> dict:
    prof, cost = _cost(symbol, profile, custom_bps)
    f, bench = _prepared(symbol)
    rows = E.leaderboard(f, cost, min_trades)
    return {
        "symbol": symbol,
        "benchmark": bench,
        "cost": {"profile": prof, "round_trip_pct": round(cost * 100, 3)},
        "combinations_tested": sum(len(allowed_exits(s)) for s in STRATEGIES),
        "min_trades": min_trades,
        "rows": rows[:40],
        "note": (
            "Testing many combinations on one stock makes some look good by luck. "
            "Out-of-sample (the last 30% of dates) shows what held up."
        ),
    }
