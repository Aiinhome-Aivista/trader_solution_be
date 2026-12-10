import numpy as np
import pandas as pd
import pytest

from app.analytics.lab import costs
from app.analytics.lab import engine as E
from app.analytics.lab.features import bench_table, features
from app.analytics.lab.strategies import BY_ID, EXITS, STRATEGIES, allowed_exits


def walk(n=1200, seed=1, drift=0.0006, vol=0.015, start="2018-01-02"):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
    v = rng.integers(1_000_000, 3_000_000, n).astype(float)
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v}, index=pd.bdate_range(start, periods=n))


@pytest.fixture(scope="module")
def df():
    return walk()


@pytest.fixture(scope="module")
def f(df):
    return E.prepare(df, bench_table(walk(seed=9, drift=0.0003)))


def test_catalog_is_complete_and_consistent():
    assert len(STRATEGIES) == 23 and len(EXITS) == 7 and len({s.id for s in STRATEGIES}) == 23
    assert all(s.rule and s.kind in {"trend", "mr"} for s in STRATEGIES)
    assert all("mr5" not in [e.id for e in allowed_exits(s)] for s in STRATEGIES if s.kind == "trend")
    assert "mr5" in [e.id for e in allowed_exits(BY_ID["rsi2"])]


def test_not_enough_history_returns_none(df):
    assert E.prepare(df.iloc[:300], None) is None


def test_no_lookahead_in_features_or_signals(df):
    """Features and signals on the first k bars must be identical whether or not later bars exist."""
    full = features(df, None)
    k = 800
    part = features(df.iloc[:k], None)
    for key in (
        "c",
        "atr",
        "sma50",
        "sma200",
        "ema20",
        "rsi2",
        "macd",
        "adx",
        "st",
        "hh20",
        "hh252",
        "bbw",
        "vavg",
        "nr7",
        "inside",
        "hammer",
        "bull_engulf",
        "uptrend",
        "roc63",
        "gap",
    ):
        a, b = np.asarray(full[key], float)[:k], np.asarray(part[key], float)[:k]
        assert np.allclose(a, b, equal_nan=True), key
    for st in STRATEGIES:
        sa, sta = st.fn(full)
        sb, stb = st.fn(part)
        assert np.array_equal(np.asarray(sa, bool)[:k], np.asarray(sb, bool)[:k]), st.id
        assert np.allclose(np.asarray(sta, float)[:k], np.asarray(stb, float)[:k], equal_nan=True), st.id


def test_entries_are_next_open_with_stop_set_before_entry(f):
    cost = 0.001
    for st in STRATEGIES[:8]:
        for t in E.trades_for(f, st.id, "trail3", cost):
            i = t["entry_i"]
            assert t["entry_px"] == round(float(f["o"][i]), 4)  # filled at the next day's open
            assert t["stop"] < t["entry_px"] and t["risk_pct"] <= 25
            assert t["exit_i"] >= i


def test_trades_never_overlap(f):
    tr = E.trades_for(f, "breakout20", "trail3", 0.0)
    assert all(b["entry_i"] > a["exit_i"] for a, b in zip(tr, tr[1:], strict=False))


def test_cost_is_subtracted_exactly(f):
    free = E.trades_for(f, "breakout20", "time10", 0.0)
    paid = E.trades_for(f, "breakout20", "time10", 0.01)
    assert len(free) == len(paid) > 0
    for a, b in zip(free, paid, strict=True):
        assert round(a["net_pct"] - b["net_pct"], 2) == 1.0


def synth(o, h, lo, c, n):
    """Tiny frame for exit-rule tests: arrays padded to n bars."""
    z = np.zeros(n)
    f = {
        "o": np.array(o, float),
        "h": np.array(h, float),
        "l": np.array(lo, float),
        "c": np.array(c, float),
        "n": n,
        "atr": np.full(n, 1.0),
        "sma5": np.full(n, 1e9),
        "ema20": np.full(n, -1e9),
    }
    assert z.shape == f["o"].shape
    return f


def test_gap_through_stop_fills_at_the_open_not_the_stop():
    f = synth([10, 10, 7], [10.5, 10.5, 7.5], [9.5, 9.5, 6.5], [10, 10, 7], 3)
    j, px = E.follow(f, 0, 9.0, "time10")  # day 2 opens at 7, below the 9.0 stop
    assert (j, px) == (2, 7.0)


def test_intraday_stop_fills_at_the_stop():
    f = synth([10, 10, 10], [10.5, 10.5, 10.2], [9.5, 8.5, 9.9], [10, 9, 10], 3)
    assert E.follow(f, 0, 9.0, "time10") == (1, 9.0)


def test_target_exit_and_max_days():
    f = synth([10, 10, 10, 10, 10, 10, 10, 10], [10.5, 10.5, 12.5, 10.5, 10.5, 10.5, 10.5, 10.5], [9.6] * 8, [10] * 8, 8)
    assert E.follow(f, 0, 9.0, "rr2_20") == (2, 12.0)  # 2R target = 10 + 2*1.0 = 12
    j, px = E.follow(f, 0, 9.0, "time5")
    assert j == 4 and px == 10.0  # held the maximum 5 days, exits on the close of the last one


def test_equity_curve_matches_trade_returns_without_costs(f):
    tr = E.trades_for(f, "breakout20", "trail3", 0.0)[:1]
    assert tr
    cv = E.equity_curve(f, tr, 0.0, 10_000.0)
    t = tr[0]
    row = next(r for r in cv if r["date"] == t["exit_date"])
    assert row["equity"] == pytest.approx(10_000 * t["exit_px"] / t["entry_px"], rel=1e-3)
    assert cv[0]["equity"] == 10_000.0 and cv[0]["bh"] == 10_000.0
    assert all(p["dd"] <= 0 for p in cv)


def test_stats_and_summary_shapes(f):
    tr = E.trades_for(f, "breakout20", "trail3", 0.001)
    s = E.stats(tr)
    assert s["n"] == len(tr) and 0 <= s["win_rate"] <= 1
    assert E.stats([])["n"] == 0
    sc = E.summarize_curve(E.equity_curve(f, tr, 0.001))
    assert all(isinstance(v, (float, type(None))) for v in sc.values())


def test_leaderboard_split_and_flags(f):
    lb = E.leaderboard(f, 0.001, min_trades=5)
    assert lb and lb == sorted(lb, key=lambda r: -(r["avg_r"] or -9))
    for r in lb:
        assert r["in_sample"]["n"] + r["out_sample"]["n"] == r["n"]
        if r["holds_up"]:
            assert r["in_sample"]["avg_r"] > 0 and r["out_sample"]["avg_r"] > 0
        if BY_ID[r["strategy"]].kind == "trend":
            assert r["exit"] != "mr5"


def test_cost_profiles():
    assert 0.003 < costs.india_delivery() < 0.004
    assert costs.round_trip("us_retail") < 0.002
    assert costs.round_trip("custom", 25) == 0.0025
    for bad in (None, -1, 501):
        with pytest.raises(ValueError):
            costs.round_trip("custom", bad)
    with pytest.raises(ValueError):
        costs.round_trip("nope")
    assert costs.default_profile("RELIANCE.NS") == "india_delivery" and costs.default_profile("AAPL") == "us_retail"
    assert costs.default_profile("^NSEI") == "india_delivery" and costs.default_profile("^GSPC") == "us_retail"
    assert (
        lab.benchmark_symbol("^BSESN") == "^NSEI" and lab.benchmark_symbol("TCS.BO") == "^NSEI" and lab.benchmark_symbol("MSFT") == "^GSPC"
    )


# ---- service + API (no network: history is stubbed) ----
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import lab_service as lab  # noqa: E402


@pytest.fixture
def api(monkeypatch):
    frames = {
        "TST": walk(seed=3),
        "^GSPC": walk(seed=9, drift=0.0003),
        "^NSEI": walk(seed=8),
        "SHORT": walk(n=200),
        "RELIANCE.NS": walk(seed=5),
    }

    def fake(sym):
        if sym not in frames:
            raise lab.UpstreamError(sym)
        return frames[sym]

    monkeypatch.setattr(lab, "_frame", fake)
    return TestClient(app)


def test_catalog_endpoint(api):
    c = api.get("/api/v1/lab/catalog").json()
    assert (
        len(c["strategies"]) == 23
        and len(c["exits"]) == 7
        and {p["id"] for p in c["cost_profiles"]} == {"india_delivery", "us_retail", "custom"}
    )


def test_backtest_endpoint_shape(api):
    r = api.get("/api/v1/lab/backtest", params={"symbol": "tst", "strategy": "breakout20", "exit": "trail3"})
    assert r.status_code == 200
    b = r.json()
    assert b["symbol"] == "TST" and b["benchmark"] == "^GSPC" and b["cost"]["profile"] == "us_retail"
    assert b["stats"]["n"] == len(b["trades"]) and b["curve"][0]["equity"] == 10_000
    assert "entry_i" not in b["trades"][0] and set(b["setup_on_last_bar"]) == {"date", "triggered", "stop", "close"}


def test_india_symbols_use_nse_benchmark_and_indian_costs(api):
    b = api.get("/api/v1/lab/backtest", params={"symbol": "RELIANCE.NS", "strategy": "breakout20"}).json()
    assert b["benchmark"] == "^NSEI" and b["cost"]["profile"] == "india_delivery" and b["cost"]["round_trip_pct"] > 0.3


def test_benchmark_failure_degrades_but_still_runs(api, monkeypatch):
    real = lab._frame
    monkeypatch.setattr(lab, "_frame", lambda s: (_ for _ in ()).throw(lab.UpstreamError(s)) if s == "^GSPC" else real(s))
    b = api.get("/api/v1/lab/backtest", params={"symbol": "TST", "strategy": "breakout20"}).json()
    assert b["benchmark"] is None


def test_custom_cost_and_validation(api):
    q = {"symbol": "TST", "strategy": "breakout20"}
    assert api.get("/api/v1/lab/backtest", params={**q, "cost": "custom", "cost_bps": 25}).json()["cost"]["round_trip_pct"] == 0.25
    assert api.get("/api/v1/lab/backtest", params={**q, "cost": "custom"}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={**q, "cost_bps": 9999}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={**q, "cost": "bogus"}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={"symbol": "TST", "strategy": "nope"}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={"symbol": "TST", "strategy": "breakout20", "exit": "mr5"}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={"symbol": "bad sym!", "strategy": "breakout20"}).status_code == 422


def test_short_history_and_upstream_errors(api):
    assert api.get("/api/v1/lab/backtest", params={"symbol": "SHORT", "strategy": "breakout20"}).status_code == 422
    assert api.get("/api/v1/lab/backtest", params={"symbol": "NOPE", "strategy": "breakout20"}).status_code == 502


def test_leaderboard_endpoint(api):
    r = api.get("/api/v1/lab/leaderboard", params={"symbol": "TST"})
    assert r.status_code == 200
    b = r.json()
    assert b["combinations_tested"] == 23 * 6 + 3 * 1 and b["rows"] and b["note"]
