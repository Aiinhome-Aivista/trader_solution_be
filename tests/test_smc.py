import numpy as np
import pandas as pd

from app.analytics import smc


def frame(highs, lows, closes=None, opens=None, start="2026-01-05 09:30", freq="5min"):
    closes = closes if closes is not None else [(h + lo) / 2 for h, lo in zip(highs, lows, strict=True)]
    opens = opens if opens is not None else closes
    idx = pd.date_range(start, periods=len(highs), freq=freq)
    return pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": 1000.0}, index=idx)


def zigzag(n=80, amp=5.0, period=10, drift=0.4):
    x = np.arange(n)
    c = 100 + drift * x + amp * np.sin(2 * np.pi * x / period)
    return frame(c + 0.5, c - 0.5, c)


def test_swings_are_confirmed_n_bars_later():
    df = frame([1, 2, 3, 9, 3, 2, 1, 2, 3], [0, 1, 2, 8, 2, 1, 0, 1, 2])
    sw = smc.swings(df, 2)
    top = next(s for s in sw if s["kind"] == "H")
    assert (top["i"], top["price"], top["conf"]) == (3, 9.0, 5)


def test_labels_hh_hl_lh_ll():
    sw = smc.label_swings([{"kind": "H", "price": 10}, {"kind": "L", "price": 5}, {"kind": "H", "price": 12},
                           {"kind": "L", "price": 6}, {"kind": "H", "price": 11}, {"kind": "L", "price": 4}])
    assert [s["label"] for s in sw] == ["H", "L", "HH", "HL", "LH", "LL"]


def test_break_of_structure_and_choch():
    # rise, pull back, break the high (BOS), then fall through the last low (CHoCH against the uptrend)
    close = np.array([1, 2, 5, 3, 2, 3, 6, 4, 3, 4, 1, 0.5, 0.4], dtype=float)
    df = frame(close + 0.1, close - 0.1, close)
    sw = smc.label_swings(smc.swings(df, 1))
    ev, trend = smc.structure_events(df["close"].to_numpy(), sw)
    assert [(e["type"], e["dir"]) for e in ev] == [("BOS", "bull"), ("CHoCH", "bear")]
    assert trend == -1
    assert ev[0]["level_i"] < ev[0]["i"]


def test_each_swing_level_breaks_once():
    close = np.array([1, 2, 5, 3, 2, 6, 7, 8, 9, 10, 11], dtype=float)
    ev, _ = smc.structure_events(close, smc.swings(frame(close + 0.1, close - 0.1, close), 1))
    assert len({e["level_i"] for e in ev}) == len(ev)


def test_fvg_detected_and_status_tracked():
    # bar2 low (12) above bar0 high (10): bullish gap 10..12
    df = frame([10, 13, 15, 14, 16], [9, 11, 12, 13, 14])
    g = smc.fvgs(df)
    assert g == [{"dir": 1, "lo": 10.0, "hi": 12.0, "i": 2, "touched": False, "filled": False, "status": "untouched"}] or \
        (len(g) >= 1 and g[0]["dir"] == 1 and g[0]["status"] == "untouched")
    df2 = frame([10, 13, 15, 14, 16, 12], [9, 11, 12, 13, 14, 9])  # last bar drops through the gap
    assert smc.fvgs(df2)[0]["status"] == "filled"


def test_order_block_is_last_down_candle_before_bull_break_and_breaks_on_close_below():
    o = [10, 10, 9.5, 9.0, 9.4, 11, 13, 13.5]
    c = [10, 9.5, 9.0, 9.4, 11, 13, 13.5, 14]
    df = frame([x + 0.2 for x in np.maximum(o, c)], [x - 0.2 for x in np.minimum(o, c)], c, o)
    ev = [{"i": 6, "dir": "bull", "type": "BOS", "level": 12, "level_i": 1}]
    ob = smc.order_blocks(df, ev)
    assert len(ob) == 1 and ob[0]["dir"] == 1 and ob[0]["i"] == 2 and not ob[0]["broken"]
    df.loc[df.index[-1], "close"] = 5.0  # closes below the block
    assert smc.order_blocks(df, ev)[0]["broken"]


def test_read_shape_and_times_are_unix_seconds():
    df = zigzag()
    r = smc.read(df, intraday=False)
    assert r["bias"] in {"bullish", "bearish", "neutral"} and r["events"] and r["swings"]
    t0 = int((df.index[0] - pd.Timestamp("1970-01-01")).total_seconds())
    assert all((e["time"] - t0) % 300 == 0 and e["time"] >= t0 for e in r["events"])
    assert all(e["level_time"] <= e["time"] for e in r["events"])
    assert "session" not in r


def test_too_short_returns_none():
    assert smc.read(zigzag(20)) is None


def test_intraday_session_levels_and_sweep_for_any_market():
    # two US sessions on a 5-minute grid; day 2 spikes above day 1's high
    d1 = frame([10 + (i % 3) for i in range(78)], [9 + (i % 3) for i in range(78)], start="2026-01-05 09:30")
    d2h = [10 + (i % 3) for i in range(78)]
    d2h[40] = 20
    d2 = frame(d2h, [9 + (i % 3) for i in range(78)], start="2026-01-06 09:30")
    r = smc.read(pd.concat([d1, d2]), intraday=True)
    s = r["session"]
    assert s["pdh"] == 12.0 and s["pdl"] == 9.0
    assert s["or_hi"] == 12.0 and s["or_lo"] == 9.0  # first 15 minutes = 3 bars only
    assert [x["level"] for x in s["swept"]] == ["PDH"]
    assert len(s["vwap"]) == 78


def test_no_opening_range_on_hourly_bars():
    df = frame([10 + (i % 3) for i in range(60)], [9 + (i % 3) for i in range(60)], freq="60min")
    assert "or_hi" not in smc.read(df, intraday=True)["session"]
