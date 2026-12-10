"""Backtest engine. Signal at a day's close, entry at the NEXT day's open, stop set before entry, exits checked day by
day (a gap through the stop fills at the open), round-trip costs charged on every trade. Results are in R: multiples
of the risk taken (entry minus stop). Trades never overlap per strategy/exit pair."""

import numpy as np
import pandas as pd

from app.analytics.lab.features import features
from app.analytics.lab.strategies import BY_ID, EXIT_BY_ID, STRATEGIES, allowed_exits

MIN_BARS = 400
WARMUP = 260


def _d(x) -> str:
    return x.isoformat()


def follow(f: dict, ie: int, stop: float, mode: str) -> tuple[int, float]:
    """Long from day ie's open. Returns (exit bar, exit price)."""
    o, h, lo, c, atr = f["o"], f["h"], f["l"], f["c"], f["atr"]
    e = o[ie]
    r = e - stop
    n = f["n"]
    tgt = {"rr2_20": e + 2 * r, "rr3_40": e + 3 * r}.get(mode)
    maxd = EXIT_BY_ID[mode].max_days
    st, peak = stop, e
    for j in range(ie, min(n, ie + maxd)):
        if j > ie and o[j] <= st:
            return j, o[j]  # gapped through the stop
        if lo[j] <= st:
            return j, st
        if tgt is not None and h[j] >= tgt:
            return j, max(tgt, o[j]) if j > ie else tgt
        if mode == "mr5" and c[j] > f["sma5"][j]:
            return j, c[j]
        if mode == "ema20" and c[j] < f["ema20"][j] and j > ie:
            return j, c[j]
        if mode == "trail3":
            peak = max(peak, c[j])
            if peak >= e + r:
                st = max(st, e)
            st = max(st, peak - 3 * atr[j])
    j = min(n - 1, ie + maxd - 1)
    return j, c[j]


def prepare(df: pd.DataFrame, bench: pd.DataFrame | None) -> dict | None:
    """Clean daily bars and compute features once; None when there is not enough history."""
    d = df[df["volume"] > 0]
    d = d[~d.index.duplicated(keep="last")]
    if len(d) < MIN_BARS:
        return None
    return features(d, bench)


def trades_for(f: dict, strategy_id: str, exit_id: str, cost: float, start: int = WARMUP) -> list[dict]:
    st = BY_ID[strategy_id]
    sig, stop = st.fn(f)
    sig = np.asarray(sig, bool).copy()
    sig[:start] = False
    bad = np.abs(np.nan_to_num(f["chg"])) > 35  # splits / bad prints
    out, busy = [], -1
    for i in np.nonzero(sig)[0]:
        ie = i + 1
        if ie >= f["n"] - 1 or ie <= busy or not np.isfinite(stop[i]):
            continue
        e = f["o"][ie]
        r = e - stop[i]
        if r <= 0 or r / e > 0.25 or bad[max(0, i - 5) : ie + 1].any():
            continue
        j, px = follow(f, ie, stop[i], exit_id)
        if bad[ie : j + 1].any():
            continue
        busy = j
        g = (px - e) / e
        out.append(
            {
                "entry_date": _d(f["date"][ie]),
                "exit_date": _d(f["date"][j]),
                "entry_px": round(float(e), 4),
                "exit_px": round(float(px), 4),
                "stop": round(float(stop[i]), 4),
                "days": int(j - ie + 1),
                "gross_pct": round(g * 100, 3),
                "net_pct": round((g - cost) * 100, 3),
                "r": round((g - cost) * e / r, 3),
                "risk_pct": round(r / e * 100, 2),
                "entry_i": int(ie),
                "exit_i": int(j),
            }
        )
    return out


def stats(trades: list[dict]) -> dict:
    n = len(trades)
    if not n:
        return {
            "n": 0,
            "win_rate": None,
            "avg_r": None,
            "avg_net_pct": None,
            "profit_factor": None,
            "avg_days": None,
            "best_pct": None,
            "worst_pct": None,
        }
    net = np.array([t["net_pct"] for t in trades])
    r = np.array([t["r"] for t in trades])
    gain, loss = net[net > 0].sum(), -net[net < 0].sum()
    return {
        "n": n,
        "win_rate": round(float((net > 0).mean()), 3),
        "avg_r": round(float(r.mean()), 3),
        "avg_net_pct": round(float(net.mean()), 3),
        "profit_factor": round(float(gain / loss), 2) if loss > 0 else None,
        "avg_days": round(float(np.mean([t["days"] for t in trades])), 1),
        "best_pct": round(float(net.max()), 2),
        "worst_pct": round(float(net.min()), 2),
    }


def equity_curve(f: dict, trades: list[dict], cost: float, capital: float = 10_000.0, start: int = WARMUP) -> list[dict]:
    """Daily mark-to-market: in cash, flat; in a trade, the position moves with the closes; cost is paid on exit.
    Buy & hold starts from the same first bar so the two lines are comparable."""
    c, o = f["c"], f["o"]
    eq, peak = capital, capital
    by_entry = {t["entry_i"]: t for t in trades}
    cur = None
    out = []
    base = c[start]
    for i in range(start, f["n"]):
        if cur is None and i in by_entry:
            cur = by_entry[i]
            eq *= c[i] / o[i]  # bought at the open, marked at the close
        elif cur is not None:
            prev = c[i - 1]
            if i == cur["exit_i"]:
                eq *= cur["exit_px"] / prev
                eq *= 1 - cost
                cur = None
            else:
                eq *= c[i] / prev
        if cur is not None and i == cur["exit_i"] and cur["entry_i"] == i:  # same-day exit
            eq *= cur["exit_px"] / c[i]
            eq *= 1 - cost
            cur = None
        peak = max(peak, eq)
        out.append(
            {"date": _d(f["date"][i]), "equity": round(eq, 2), "bh": round(capital * c[i] / base, 2), "dd": round((eq / peak - 1) * 100, 2)}
        )
    return out


def summarize_curve(curve: list[dict]) -> dict:
    if len(curve) < 2:
        return {"total_return_pct": None, "buy_hold_pct": None, "max_drawdown_pct": None, "cagr_pct": None}
    first, last = curve[0], curve[-1]
    years = (pd.Timestamp(last["date"]) - pd.Timestamp(first["date"])).days / 365.25
    tr = last["equity"] / first["equity"] - 1
    return {
        "total_return_pct": round(float(tr * 100), 2),
        "buy_hold_pct": round(float((last["bh"] / first["bh"] - 1) * 100), 2),
        "max_drawdown_pct": round(float(min(p["dd"] for p in curve)), 2),
        "cagr_pct": round(float(((1 + tr) ** (1 / years) - 1) * 100), 2) if years >= 1 and tr > -1 else None,
    }


def leaderboard(f: dict, cost: float, min_trades: int = 8) -> list[dict]:
    """Every strategy x exit rule on one stock, with an in-sample / out-of-sample split by date: the first 70% of the
    history picks nothing, it just shows whether results that look good early also held up later."""
    dates = f["date"][WARMUP:]
    split = dates[int(len(dates) * 0.7)]
    rows = []
    for st in STRATEGIES:
        for ex in allowed_exits(st):
            tr = trades_for(f, st.id, ex.id, cost)
            if len(tr) < min_trades:
                continue
            ins = [t for t in tr if t["entry_date"] < split.isoformat()]
            oos = [t for t in tr if t["entry_date"] >= split.isoformat()]
            s = stats(tr)
            a, b = stats(ins), stats(oos)
            rows.append(
                {
                    "strategy": st.id,
                    "name": st.name,
                    "exit": ex.id,
                    "exit_name": ex.name,
                    **s,
                    "in_sample": {"n": a["n"], "avg_r": a["avg_r"]},
                    "out_sample": {"n": b["n"], "avg_r": b["avg_r"]},
                    "holds_up": bool(a["n"] >= 3 and b["n"] >= 3 and a["avg_r"] > 0 and b["avg_r"] > 0),
                }
            )
    rows.sort(key=lambda x: -(x["avg_r"] or -9))
    return rows
