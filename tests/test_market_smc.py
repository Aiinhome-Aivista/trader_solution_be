from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import market_service as ms


def ts(y, m, d, hh, mm):
    return int(datetime(y, m, d, hh, mm, tzinfo=UTC).timestamp())


def wall(t):
    """Local wall clock encoded in a shifted timestamp, as 'YYYY-MM-DD HH:MM'."""
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d %H:%M")


def chart_payload(stamps, tzname, offset):
    n = len(stamps)
    return {"meta": {"exchangeTimezoneName": tzname, "gmtoffset": offset},
            "timestamp": stamps,
            "indicators": {"quote": [{"open": [10.0] * n, "high": [11.0] * n, "low": [9.0] * n, "close": [10.5] * n, "volume": [100] * n}]}}


@pytest.fixture(autouse=True)
def clear_cache():
    ms._cache.clear()
    yield
    ms._cache.clear()


def test_us_open_reads_0930_in_winter_and_summer(monkeypatch):
    winter, summer = ts(2026, 1, 6, 14, 30), ts(2026, 7, 7, 13, 30)  # 09:30 New York in EST and EDT
    monkeypatch.setattr(ms, "_chart", lambda *a: chart_payload([winter, summer], "America/New_York", -18000))
    rows = ms.candles("AAPL", "5m")
    assert [wall(r["time"]) for r in rows] == ["2026-01-06 09:30", "2026-07-07 09:30"]


def test_nse_open_reads_0915(monkeypatch):
    monkeypatch.setattr(ms, "_chart", lambda *a: chart_payload([ts(2026, 1, 6, 3, 45)], "Asia/Kolkata", 19800))
    assert wall(ms.candles("RELIANCE.NS", "15m")[0]["time"]) == "2026-01-06 09:15"


def test_falls_back_to_gmtoffset_when_timezone_name_unknown(monkeypatch):
    monkeypatch.setattr(ms, "_chart", lambda *a: chart_payload([ts(2026, 1, 6, 3, 45)], "Not/AZone", 19800))
    assert wall(ms.candles("X", "5m")[0]["time"]) == "2026-01-06 09:15"


def test_daily_candles_are_not_shifted(monkeypatch):
    t = ts(2026, 1, 6, 14, 30)
    monkeypatch.setattr(ms, "_chart", lambda *a: chart_payload([t], "America/New_York", -18000))
    assert ms.candles("AAPL", "1D")[0]["time"] == t


def test_smc_endpoint_validates_and_returns_read(monkeypatch):
    base = ts(2026, 1, 5, 14, 30)
    stamps = [base + 300 * i for i in range(120)]
    p = chart_payload(stamps, "America/New_York", -18000)
    import math
    c = [100 + 0.2 * i + 5 * math.sin(i / 3) for i in range(120)]
    p["indicators"]["quote"][0].update(open=c, close=c, high=[x + 0.5 for x in c], low=[x - 0.5 for x in c])
    monkeypatch.setattr(ms, "_chart", lambda *a: p)
    cl = TestClient(app)
    r = cl.get("/api/v1/market/smc", params={"symbol": "AAPL", "tf": "5m"})
    assert r.status_code == 200
    read = r.json()["read"]
    assert read["intraday"] is True and read["events"] and "session" in read
    assert cl.get("/api/v1/market/smc", params={"symbol": "AAPL", "tf": "9x"}).status_code == 422
    assert cl.get("/api/v1/market/smc", params={"symbol": "bad symbol!", "tf": "5m"}).status_code == 422
    assert cl.get("/api/v1/market/candles", params={"symbol": "AAPL", "tf": "15m"}).status_code == 200
