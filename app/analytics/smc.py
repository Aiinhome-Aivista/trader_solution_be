"""Smart-money read of one price chart: swings, market structure (BOS / CHoCH), order blocks, fair value gaps,
support/resistance zones, and for intraday frames the session levels (previous day high/low, opening range),
liquidity sweeps and VWAP.

Ported and reworked from github.com/heysanjeevv/market-lab (MIT, (c) 2026 Market Lab contributors): the rules are
the same, but the NSE-only session constants are gone. Candle timestamps must already be the exchange's local
wall clock stored as naive datetimes (the market data service does this), so "a day" is simply the calendar date
and the logic works for any market.

Everything is rules-based. Nothing here predicts anything: these are descriptions of what price has already done.
"""
import numpy as np
import pandas as pd

EPOCH = pd.Timestamp("1970-01-01")
MAX_BARS = 1000


def _secs(index: pd.DatetimeIndex) -> np.ndarray:
    return ((index - EPOCH) // pd.Timedelta(seconds=1)).to_numpy(dtype="int64")


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def swings(df: pd.DataFrame, n: int = 3) -> list[dict]:
    """Fractal pivots: a high above the n bars each side (mirror for lows). A pivot is only known n bars later,
    so `conf` is the bar at which it could first be acted on (no look-ahead)."""
    h, lo = df["high"].to_numpy(), df["low"].to_numpy()
    out = []
    for i in range(n, len(df) - n):
        if h[i] == h[i - n:i + n + 1].max():
            out.append({"i": i, "kind": "H", "price": float(h[i]), "conf": i + n})
        if lo[i] == lo[i - n:i + n + 1].min():
            out.append({"i": i, "kind": "L", "price": float(lo[i]), "conf": i + n})
    return out


def label_swings(sw: list[dict]) -> list[dict]:
    """Tag each swing HH / LH (highs) or HL / LL (lows) against the previous swing of its kind."""
    last: dict[str, float | None] = {"H": None, "L": None}
    for s in sw:
        prev = last[s["kind"]]
        if prev is None:
            s["label"] = s["kind"]
        elif s["kind"] == "H":
            s["label"] = "HH" if s["price"] > prev else "LH"
        else:
            s["label"] = "HL" if s["price"] > prev else "LL"
        last[s["kind"]] = s["price"]
    return sw


def structure_events(close: np.ndarray, sw: list[dict]) -> tuple[list[dict], int]:
    """A close above the last confirmed swing high is a bullish break, below the last swing low a bearish one.
    Against the running trend it is a change of character (CHoCH), with it a break of structure (BOS).
    Each swing level can only be broken once."""
    by_conf = sorted(sw, key=lambda s: s["conf"])
    events, trend, j = [], 0, 0
    hi = lo = None
    used_hi = used_lo = None
    for i, c in enumerate(close):
        while j < len(by_conf) and by_conf[j]["conf"] <= i:
            if by_conf[j]["kind"] == "H":
                hi = by_conf[j]
            else:
                lo = by_conf[j]
            j += 1
        if hi is not None and c > hi["price"] and used_hi != hi["i"]:
            events.append({"i": i, "type": "CHoCH" if trend < 0 else "BOS", "dir": "bull", "level": hi["price"], "level_i": hi["i"]})
            trend, used_hi = 1, hi["i"]
        elif lo is not None and c < lo["price"] and used_lo != lo["i"]:
            events.append({"i": i, "type": "CHoCH" if trend > 0 else "BOS", "dir": "bear", "level": lo["price"], "level_i": lo["i"]})
            trend, used_lo = -1, lo["i"]
    return events, trend


def zones(sw: list[dict], times: np.ndarray, last_price: float, a: float, max_zones: int = 6) -> list[dict]:
    """Cluster swing prices within half an ATR of each other into support/resistance zones, scored by how many
    times price turned there and how recently."""
    if not sw or not a or np.isnan(a):
        return []
    span = float(times[-1] - times[0]) or 1.0
    pts = sorted(sw, key=lambda s: s["price"])
    clusters, cur = [], [pts[0]]
    for s in pts[1:]:
        if s["price"] - cur[-1]["price"] <= a * 0.5 and s["price"] - cur[0]["price"] <= a:
            cur.append(s)
        else:
            clusters.append(cur)
            cur = [s]
    clusters.append(cur)
    out = []
    for c in clusters:
        if len(c) < 2:
            continue
        ps = [s["price"] for s in c]
        recency = max(1 - float(times[-1] - times[s["i"]]) / span for s in c)
        mid = float(np.mean(ps))
        out.append({"low": round(min(ps), 4), "high": round(max(ps), 4), "touches": len(c), "score": round(len(c) + 2 * recency, 2),
                    "type": "resistance" if mid > last_price else "support", "dist_atr": round((mid - last_price) / a, 2)})
    out.sort(key=lambda z: (abs(z["dist_atr"]) > 6, -z["score"]))
    return sorted(out[:max_zones], key=lambda z: -(z["low"] + z["high"]))


def fvgs(df: pd.DataFrame, lookback: int = 300) -> list[dict]:
    """Three-candle gaps: bar i's low above bar i-2's high (bullish) or its high below bar i-2's low (bearish).
    Each is tracked until price trades back into it (touched) or all the way through it (filled)."""
    off = max(len(df) - lookback, 0)
    h, lo = df["high"].to_numpy()[off:], df["low"].to_numpy()[off:]
    out = []
    for i in range(2, len(h)):
        if lo[i] > h[i - 2]:
            out.append({"dir": 1, "lo": float(h[i - 2]), "hi": float(lo[i]), "i": i})
        elif h[i] < lo[i - 2]:
            out.append({"dir": -1, "lo": float(h[i]), "hi": float(lo[i - 2]), "i": i})
    for g in out:
        la, ha = lo[g["i"] + 1:], h[g["i"] + 1:]
        if g["dir"] > 0:
            g["touched"], g["filled"] = bool((la <= g["hi"]).any()), bool((la <= g["lo"]).any())
        else:
            g["touched"], g["filled"] = bool((ha >= g["lo"]).any()), bool((ha >= g["hi"]).any())
        g["i"] += off
        g["status"] = "filled" if g["filled"] else "touched" if g["touched"] else "untouched"
    return out


def order_blocks(df: pd.DataFrame, events: list[dict], lookback: int = 300) -> list[dict]:
    """For every structure break, the last opposite-colour candle before the move that broke it: where the large
    orders likely went in. Tested once price returns into it; broken on a close through it."""
    off = max(len(df) - lookback, 0)
    o, h, lo, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    out = []
    for e in events:
        k = e["i"]
        if k < off:
            continue
        s = 1 if e["dir"] == "bull" else -1
        j = next((m for m in range(k - 1, max(k - 15, off - 1), -1) if (c[m] < o[m] if s > 0 else c[m] > o[m])), None)
        if j is None:
            continue
        ob = {"dir": s, "lo": float(lo[j]), "hi": float(h[j]), "i": j, "formed_i": k, "type": e["type"]}
        ca, la, ha = c[k + 1:], lo[k + 1:], h[k + 1:]
        ob["tested"] = bool(((la <= ob["hi"]) if s > 0 else (ha >= ob["lo"])).any())
        ob["broken"] = bool(((ca < ob["lo"]) if s > 0 else (ca > ob["hi"])).any())
        out.append(ob)
    return out


def _regime(df: pd.DataFrame, a: pd.Series) -> dict:
    ap = a.dropna()
    pct = float((ap.iloc[-260:] < ap.iloc[-1]).mean() * 100) if len(ap) else 50.0
    e50 = df["close"].ewm(span=50, adjust=False).mean()
    e200 = df["close"].ewm(span=200, adjust=False).mean()
    c = df["close"].iloc[-1]
    slope = float((e50.iloc[-1] / e50.iloc[-10] - 1) * 100) if len(df) > 10 else 0.0
    up = c > e50.iloc[-1] > e200.iloc[-1] and slope > 0
    down = c < e50.iloc[-1] < e200.iloc[-1] and slope < 0
    trend = "uptrend" if up else "downtrend" if down else "range"
    return {"volatility": "low" if pct < 30 else "high" if pct > 75 else "normal", "atr_pctile": round(pct), "trend": trend,
            "ema50_slope": round(slope, 2)}


def _session(df: pd.DataFrame, t: np.ndarray, orb_minutes: int = 15) -> dict:
    """Intraday levels. A day is the calendar date of the (exchange-local) timestamps."""
    day = df.index.normalize()
    days = day.unique()
    today = df[day == days[-1]]
    out: dict = {"vwap": [], "swept": []}
    if len(days) > 1:
        prev = df[day == days[-2]]
        out["pdh"], out["pdl"], out["pdc"] = float(prev["high"].max()), float(prev["low"].min()), float(prev["close"].iloc[-1])
    step = (df.index[1] - df.index[0]) if len(df) > 1 else pd.Timedelta(minutes=5)
    if step <= pd.Timedelta(minutes=orb_minutes):  # an opening range is meaningless on hourly bars
        orng = today[today.index < today.index[0] + pd.Timedelta(minutes=orb_minutes)]
        out["or_hi"], out["or_lo"] = float(orng["high"].max()), float(orng["low"].min())
    for key, side in (("pdh", 1), ("pdl", -1)):
        if key in out:
            hit = today[today["high"] > out[key]] if side > 0 else today[today["low"] < out[key]]
            if len(hit):
                out["swept"].append({"level": key.upper(), "time": int(t[df.index.get_loc(hit.index[0])])})
    vol = today["volume"].fillna(0)
    if vol.sum() > 0:
        tp = (today["high"] + today["low"] + today["close"]) / 3
        vw = (tp * vol).cumsum() / vol.cumsum().replace(0, np.nan)
        pos = df.index.get_indexer(today.index)
        out["vwap"] = [{"time": int(t[p]), "value": round(float(v), 4)} for p, v in zip(pos, vw, strict=True) if not np.isnan(v)]
    return out


def read(df: pd.DataFrame, intraday: bool = False) -> dict | None:
    """The full smart-money read. `df`: columns open/high/low/close/volume, ascending naive DatetimeIndex."""
    df = df.iloc[-MAX_BARS:]
    if len(df) < 30:
        return None
    t = _secs(df.index)
    a = atr(df)
    last = float(df["close"].iloc[-1])
    sw = label_swings(swings(df, 2 if intraday else 3))
    ev, trend = structure_events(df["close"].to_numpy(), sw)
    obs = [x for x in order_blocks(df, ev) if not x["broken"]]
    fg = [x for x in fvgs(df) if not x["filled"]]

    def zone(z: dict) -> dict:
        ref = z["hi"] if last > z["hi"] else z["lo"] if last < z["lo"] else last
        return {"dir": z["dir"], "lo": round(z["lo"], 4), "hi": round(z["hi"], 4), "time": int(t[z["i"]]),
                "dist_pct": round((ref / last - 1) * 100, 2), "status": z.get("status", "tested" if z.get("tested") else "untouched"),
                **({"type": z["type"]} if "type" in z else {})}

    near = lambda zs, k: sorted(zs, key=lambda z: abs((z["lo"] + z["hi"]) / 2 - last))[:k]  # noqa: E731
    out = {
        "price": round(last, 4), "bias": {1: "bullish", -1: "bearish", 0: "neutral"}[trend], "atr": round(float(a.iloc[-1]), 4),
        "regime": _regime(df, a), "intraday": intraday,
        "last_event": ({**{k: ev[-1][k] for k in ("type", "dir", "level")}, "time": int(t[ev[-1]["i"]])} if ev else None),
        "events": [
            {"time": int(t[e["i"]]), "level_time": int(t[e["level_i"]]), "type": e["type"], "dir": e["dir"], "level": round(e["level"], 4)}
            for e in ev[-30:]
        ],
        "order_blocks": [zone(z) for z in near(obs, 4)],
        "fvgs": [zone(z) for z in near(fg, 4)],
        "swings": [{"time": int(t[s["i"]]), "label": s["label"], "price": round(s["price"], 4)} for s in sw[-24:]],
        "zones": zones(sw[-120:], t, last, float(a.iloc[-1])),
    }
    if intraday:
        out["session"] = _session(df, t)
    return out
