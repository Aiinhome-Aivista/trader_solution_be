"""Every indicator the daily strategies need. A value at bar i uses only bars up to and including i: signals are
acted on at the NEXT bar's open, so nothing here looks ahead."""

import numpy as np
import pandas as pd

from app.analytics.lab.indicators import ema, rma, shift, supertrend


def bench_table(df: pd.DataFrame) -> pd.DataFrame:
    """Benchmark lookup by date: close, 200-day average and 63-day rate of change."""
    c = df["close"]
    t = pd.DataFrame(
        {"c": c.values, "sma200": c.rolling(200).mean().values, "roc63": c.pct_change(63).values * 100}, index=[x.date() for x in df.index]
    )
    return t[~t.index.duplicated(keep="last")]


def features(d: pd.DataFrame, bench: pd.DataFrame | None) -> dict:
    o, h, lo, c, v = (d[k].values.astype(float) for k in ("open", "high", "low", "close", "volume"))
    n = len(c)
    f = {"o": o, "h": h, "l": lo, "c": c, "v": v, "n": n, "date": np.array([x.date() for x in d.index])}
    tr = np.maximum(h - lo, np.maximum(abs(h - shift(c, 1, c[0])), abs(lo - shift(c, 1, c[0]))))
    f["atr"] = rma(tr, 14)
    s = pd.Series(c)
    for k in (5, 10, 20, 50, 100, 200):
        f[f"sma{k}"] = s.rolling(k).mean().values
    for k in (10, 20, 50):
        f[f"ema{k}"] = ema(c, k)
    dlt = np.diff(c, prepend=c[0])
    for k in (2, 14):
        f[f"rsi{k}"] = 100 - 100 / (1 + rma(np.maximum(dlt, 0), k) / np.maximum(rma(np.maximum(-dlt, 0), k), 1e-12))
    sd = s.rolling(20).std().values
    f["bbu"], f["bbl"] = f["sma20"] + 2 * sd, f["sma20"] - 2 * sd
    f["bbw"] = 4 * sd / f["sma20"]
    f["bbw_min"] = pd.Series(f["bbw"]).rolling(120).min().values
    f["hh20"] = shift(pd.Series(h).rolling(20).max().values)
    f["hh55"] = shift(pd.Series(h).rolling(55).max().values)
    f["hh252"] = shift(pd.Series(h).rolling(252).max().values)
    f["ll10"] = pd.Series(lo).rolling(10).min().values
    f["ll20"] = pd.Series(lo).rolling(20).min().values
    f["vavg"] = shift(pd.Series(v).rolling(50).mean().values)
    m = ema(c, 12) - ema(c, 26)
    f["macd"], f["macds"] = m, ema(m, 9)
    f["st"], f["stl"] = supertrend(h, lo, c, rma(tr, 10), 3.0)
    up, dn = h - shift(h, 1, h[0]), shift(lo, 1, lo[0]) - lo
    pdm, mdm = np.where((up > dn) & (up > 0), up, 0), np.where((dn > up) & (dn > 0), dn, 0)
    a = np.maximum(f["atr"], 1e-12)
    pdi, mdi = 100 * rma(pdm, 14) / a, 100 * rma(mdm, 14) / a
    f["adx"], f["pdi"], f["mdi"] = rma(100 * abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-12), 14), pdi, mdi
    rng = h - lo
    f["nr7"] = rng <= pd.Series(rng).rolling(7).min().values
    f["inside"] = (h < shift(h)) & (lo > shift(lo))
    f["roc63"] = s.pct_change(63).values * 100
    f["roc126"] = s.pct_change(126).values * 100
    f["gap"] = (o / shift(c) - 1) * 100
    f["chg"] = (c / shift(c) - 1) * 100
    body = abs(c - o)
    f["bull_engulf"] = (c > o) & (shift(c) < shift(o)) & (c >= shift(o)) & (o <= shift(c))
    f["hammer"] = ((np.minimum(o, c) - lo) >= 2 * body) & ((h - np.maximum(o, c)) <= 0.3 * np.maximum(rng, 1e-9))
    if bench is not None:
        nx = bench.reindex(f["date"])
        f["mkt_up"] = (nx["c"] > nx["sma200"]).fillna(False).values
        f["mkt_roc63"] = nx["roc63"].values
    else:  # no benchmark available: the market filter is neutral and relative strength reads as zero
        f["mkt_up"] = np.ones(n, bool)
        f["mkt_roc63"] = np.zeros(n)
    f["rs63"] = f["roc63"] - f["mkt_roc63"]
    f["uptrend"] = (c > f["sma200"]) & (f["sma50"] > f["sma200"]) & (f["ema20"] > f["sma50"])
    return f
