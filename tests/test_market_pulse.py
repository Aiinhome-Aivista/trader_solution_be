import json
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.llm.types import LLMResult
from app.schemas.ai_insights import ConstituentIn, MarketPulse, PulseRequest, SectorIn
from app.services.ai import market as mkt_ai


def _mock_quotes(symbols: list[str]) -> list[dict]:
    now = int(time.time()) - 60
    sample = {
        "^GSPC": {
            "symbol": "^GSPC", "name": "S&P 500", "price": 6050.0, "prevClose": 6010.0,
            "changePct": 0.67, "volume": 2_000_000_000, "currency": "USD", "asOf": now,
        },
        "^IXIC": {
            "symbol": "^IXIC", "name": "Nasdaq Composite", "price": 19500.0, "prevClose": 19300.0,
            "changePct": 1.04, "volume": 3_000_000_000, "currency": "USD", "asOf": now,
        },
        "^DJI": {
            "symbol": "^DJI", "name": "Dow Jones", "price": 44000.0, "prevClose": 43800.0,
            "changePct": 0.46, "volume": 400_000_000, "currency": "USD", "asOf": now,
        },
        "^NSEI": {
            "symbol": "^NSEI", "name": "Nifty 50", "price": 24600.0, "prevClose": 24500.0,
            "changePct": 0.41, "volume": 250_000_000, "currency": "INR", "asOf": now,
        },
        "^BSESN": {
            "symbol": "^BSESN", "name": "Sensex", "price": 81200.0, "prevClose": 81000.0,
            "changePct": 0.25, "volume": 150_000_000, "currency": "INR", "asOf": now,
        },
        "^NSMIDCP": {
            "symbol": "^NSMIDCP", "name": "NIFTY Midcap 100", "price": 56400.0, "prevClose": 56000.0,
            "changePct": 0.71, "volume": 90_000_000, "currency": "INR", "asOf": now,
        },
    }
    return [sample[s] for s in symbols if s in sample]


def _mock_news(*args, **kwargs):
    now = int(time.time()) - 300
    items = [
        SimpleNamespace(
            providerArticleId=f"art-{i}",
            headline=f"Market headline {i}",
            summary=f"Summary {i}",
            publisher="Reuters",
            publishedAt=now - i * 60,
            relatedSymbols=["NVDA", "RELIANCE.NS"],
            model_dump=lambda i=i: {
                "providerArticleId": f"art-{i}",
                "headline": f"Market headline {i}",
                "summary": f"Summary {i}",
                "publisher": "Reuters",
                "publishedAt": now - i * 60,
                "relatedSymbols": ["NVDA", "RELIANCE.NS"],
            },
        )
        for i in range(4)
    ]
    return SimpleNamespace(items=items, asOf=now)


@pytest.mark.parametrize(
    "universe,symbol,sector,expected_idx",
    [
        ("India NIFTY 50", "RELIANCE.NS", "Energy", "^NSEI"),
        ("India NIFTY Next 50", "TRENT.NS", "Consumer Cyclical", "^NSEI"),
        ("India NIFTY Midcap 100", "VOLTAS.NS", "Industrials", "^NSMIDCP"),
        ("US NASDAQ 100", "NVDA", "Technology", "^IXIC"),
        ("US S&P 500", "AAPL", "Technology", "^GSPC"),
    ],
)
def test_snapshot_across_five_universes(monkeypatch, universe, symbol, sector, expected_idx):
    monkeypatch.setattr(mkt_ai.ms, "quotes", _mock_quotes)
    monkeypatch.setattr(mkt_ai.news_service, "get_market_news", _mock_news)
    monkeypatch.setattr(
        mkt_ai,
        "_pulse_events",
        lambda *a, **kw: (
            [{"event": "CPI", "country": "IN", "date": "2026-12-15", "time": "12:00", "status": "upcoming", "relevance": "domestic"}],
            [],
            "available",
        ),
    )
    monkeypatch.setattr(mkt_ai, "_corporate_events", lambda *a, **kw: [])

    req = PulseRequest(
        universe=universe,
        watchlist=[symbol],
        advancers=32,
        decliners=16,
        unchanged=2,
        total_constituents=50,
        missing_constituents=0,
        sectors=[SectorIn(sector=sector, changePct=1.25, count=12, weightPct=34.5)],
        constituents=[ConstituentIn(symbol=symbol, sector=sector, price=140.0, prevClose=137.0, changePct=2.19, volume=45_000_000)],
    )
    data, warns, latest = mkt_ai.snapshot(None, req, cross=False, window_s=86400)  # type: ignore[arg-type]
    assert latest is not None
    assert data["indices"][0]["symbol"] == expected_idx
    assert data["breadth"]["universe"] == universe
    assert data["breadth"]["advancing_pct"] == 64.0
    assert data["breadth"]["declining_pct"] == 32.0
    assert data["breadth"]["breadth_direction"] == "Positive"
    assert data["source_status"] == {"news": "available", "events": "available"}
    conf, reasons = mkt_ai.compute_pulse_confidence(data, warns)
    assert conf == "High"
    assert reasons


def test_breadth_directions_and_contradiction_guard():
    # More advancers than decliners
    b_pos = mkt_ai.compute_breadth(PulseRequest(advancers=30, decliners=15, unchanged=5, total_constituents=50))
    assert b_pos["breadth_direction"] == "Positive"
    assert b_pos["advancing_pct"] == 60.0

    # More decliners than advancers
    b_neg = mkt_ai.compute_breadth(PulseRequest(advancers=12, decliners=36, unchanged=2, total_constituents=50))
    assert b_neg["breadth_direction"] == "Negative"
    assert b_neg["declining_pct"] == 72.0

    # Equal advancers and decliners
    b_eq = mkt_ai.compute_breadth(PulseRequest(advancers=25, decliners=25, unchanged=0, total_constituents=50))
    assert b_eq["breadth_direction"] == "Neutral"
    assert b_eq["advancing_pct"] == 50.0
    assert b_eq["declining_pct"] == 50.0

    # Contradiction guard removes "advancers dominate" when breadth is Negative and positive sector from bearish_themes
    pulse = MarketPulse(
        overview="Advancers dominate the session. Financials rose 1.2%.",
        bullish_themes=["Financials (+1.2%)"],
        bearish_themes=["Financials showed bearish momentum."],
    )
    cleaned, warns, _ = mkt_ai._sanitize_pulse_output(
        pulse,
        {"breadth": b_neg, "sectors": [{"sector": "Financials", "avg_change_pct": 1.2}]},
    )
    assert "Advancers dominate" not in cleaned.overview
    assert cleaned.bearish_themes == []
    assert len(warns) == 2


def test_sector_ranking_flat_threshold_and_contribution():
    sa = mkt_ai.analyze_sectors([
        SectorIn(sector="Energy", changePct=-2.1, count=7, weightPct=10.0),
        SectorIn(sector="Healthcare", changePct=0.05, count=10, weightPct=15.0),
        SectorIn(sector="Technology", changePct=1.8, count=20, weightPct=40.0),
        SectorIn(sector="Utilities", changePct=-0.5, count=5, weightPct=None),
    ])
    assert [s["sector"] for s in sa["strongest"]] == ["Technology"]
    assert [s["sector"] for s in sa["weakest"]] == ["Energy", "Utilities"]
    assert [s["sector"] for s in sa["flat"]] == ["Healthcare"]
    assert sa["strongest"][0]["contribution_pp"] == 0.72
    assert "contribution_pp" not in sa["weakest"][1]


def test_index_comparison_and_mismatched_timestamps():
    now = int(time.time())
    same = mkt_ai.compute_index_comparison([
        {"symbol": "^NSEBANK", "changePct": 0.9, "asOf": now},
        {"symbol": "^NSEI", "changePct": 0.4, "asOf": now - 300},
    ])
    assert same is not None
    assert same["mismatched_timestamps"] is False
    assert same["relative_performance_pp"] == 0.5
    assert same["relative_status"] == "outperformed"

    skewed = mkt_ai.compute_index_comparison([
        {"symbol": "^NSEI", "changePct": 0.4, "asOf": now},
        {"symbol": "^GSPC", "changePct": 0.6, "asOf": now - 20 * 3600},
    ])
    assert skewed is not None
    assert skewed["mismatched_timestamps"] is True
    assert "relative_performance_pp" not in skewed


def test_missing_constituents_stale_data_and_missing_news_events(monkeypatch):
    monkeypatch.setattr(mkt_ai.ms, "quotes", lambda *a, **kw: [])
    monkeypatch.setattr(mkt_ai.news_service, "get_market_news", lambda *a, **kw: SimpleNamespace(items=[], asOf=0))
    monkeypatch.setattr(mkt_ai, "_pulse_events", lambda *a, **kw: ([], [], "unavailable"))
    monkeypatch.setattr(mkt_ai, "_corporate_events", lambda *a, **kw: [])

    req = PulseRequest(
        universe="India NIFTY 50",
        advancers=10,
        decliners=10,
        total_constituents=50,
        missing_constituents=30,
        sectors=[SectorIn(sector="Energy", changePct=0.5)],
    )
    data, warns, _ = mkt_ai.snapshot(None, req, cross=False, window_s=86400)  # type: ignore[arg-type]
    assert data["source_status"] == {"news": "no_results", "events": "unavailable"}
    conf, reasons = mkt_ai.compute_pulse_confidence(data, warns)
    assert conf == "Low"
    assert any("missing constituent" in r.lower() or "unavailable" in r.lower() for r in reasons)


def test_event_relevance_classification():
    assert mkt_ai._classify_event_relevance("IN", "IN") == "domestic"
    assert mkt_ai._classify_event_relevance("US", "IN") == "global"
    assert mkt_ai._classify_event_relevance("NZ", "IN") == "indirectly_relevant"


def test_empty_pulse_retries_then_raises_502(monkeypatch):
    calls = []

    class DummyLLM:
        def chat(self, messages, **kw):
            calls.append(messages)
            return LLMResult(
                text=json.dumps({"overview": "", "bullish_themes": [], "confidence": "Medium"}),
                tool_calls=[],
                provider="local",
                model="mistral-small:24b",
                prompt_tokens=10,
                completion_tokens=10,
            )

    monkeypatch.setattr(mkt_ai, "get_llm", lambda: DummyLLM())
    with pytest.raises(HTTPException) as exc:
        mkt_ai._ensure_non_empty_pulse(MarketPulse(overview=""), {"indices": [], "sectors": []}, "Low")
    assert exc.value.status_code == 502
    assert len(calls) == 1


def test_prioritize_indices_puts_nifty_first_for_india():
    idx = [{"symbol": "^GSPC"}, {"symbol": "^IXIC"}, {"symbol": "^NSEI"}, {"symbol": "^BSESN"}, {"symbol": "^NSEBANK"}]
    ordered = mkt_ai._prioritize_indices(idx, "NIFTY 50")
    assert [x["symbol"] for x in ordered] == ["^NSEI", "^BSESN"]
    bank_ordered = mkt_ai._prioritize_indices(idx, "NIFTY Bank")
    assert [x["symbol"] for x in bank_ordered] == ["^NSEBANK", "^NSEI"]


def test_sanitize_rejects_wrong_currency_wrong_universe_and_hallucinations():
    data = {
        "universe_country": "IN",
        "indices": [{"symbol": "^NSEI", "name": "Nifty 50", "change_pct": 0.41}],
        "sectors": [
            {"sector": "Healthcare", "avg_change_pct": 1.34},
            {"sector": "Technology", "avg_change_pct": -0.98},
        ],
        "breadth": {"breadth_direction": "Negative", "advancers": 21, "decliners": 26},
        "watchlist_quotes": [{"symbol": "RELIANCE.NS", "currency": "INR", "price": 1290.0}],
    }
    bad = MarketPulse(
        overview="S&P 500 rose 99.9%. Nifty 50 gained 0.41%.",
        bullish_themes=["Technology surged sharply.", "Healthcare gained 1.34%."],
        bearish_themes=["Healthcare is bearish.", "Technology declined -0.98%."],
        watchlist_developments=["RELIANCE.NS trades at $1290.0."],
    )
    cleaned, warns, meta = mkt_ai._sanitize_pulse_output(bad, data)
    assert "S&P 500" not in cleaned.overview
    assert "99.9" not in cleaned.overview
    assert "Nifty 50 gained 0.41%." in cleaned.overview
    assert all("Technology" not in b for b in cleaned.bullish_themes)
    assert all("Healthcare" not in b for b in cleaned.bearish_themes)
    assert cleaned.watchlist_developments == []
    assert meta["sanitized"] is True


def test_past_vs_upcoming_events_separation(monkeypatch):
    now = 1797250000.0
    monkeypatch.setattr(
        mkt_ai.economic_service,
        "get_economic_events",
        lambda *a, **kw: SimpleNamespace(
            items=[
                SimpleNamespace(
                    country="IN", eventName="CPI YoY", eventDate="2026-12-14", eventTime="08:00",
                    originalTimezone="UTC", impact="High", previousValue="5.1%", forecastValue="5.0%",
                    actualValue="5.2%", timestamp=int(now - 3600), allDay=False,
                ),
                SimpleNamespace(
                    country="IN", eventName="WPI Inflation", eventDate="2026-12-15", eventTime="06:30",
                    originalTimezone="UTC", impact="Medium", previousValue="2.1%", forecastValue="2.3%",
                    actualValue=None, timestamp=int(now + 86400), allDay=False,
                ),
            ]
        ),
    )
    upcoming, released, status = mkt_ai._pulse_events(None, "IN", now_ts=now)  # type: ignore[arg-type]
    assert status == "available"
    assert len(upcoming) == 1 and upcoming[0]["event"] == "WPI Inflation" and upcoming[0]["status"] == "upcoming"
    assert len(released) == 1 and released[0]["event"] == "CPI YoY" and released[0]["status"] == "released"


def test_nifty50_canonical_coverage_and_breadth_integrity() -> None:
    # 1. NIFTY 50 with all 50 constituents -> full coverage
    b_full = mkt_ai.compute_breadth(
        PulseRequest(
            universe="NIFTY 50",
            advancers=30,
            decliners=20,
            unchanged=0,
            total_constituents=50,
            missing_constituents=0,
            is_approximate_universe=False,
        )
    )
    assert b_full["expected_constituents"] == 50
    assert b_full["loaded_constituents"] == 50
    assert b_full["missing_constituents"] == 0
    assert b_full["coverage_pct"] == 100.0
    assert b_full["partial_coverage"] is False
    assert b_full["approximate_coverage"] is False

    # 2 & 3. NIFTY 50 with 47 loaded (caller wrongly sends total_constituents=47, missing=0) -> 47/50, 94.0%, 3 missing
    b_47 = mkt_ai.compute_breadth(
        PulseRequest(
            universe="NIFTY 50",
            advancers=33,
            decliners=14,
            unchanged=0,
            total_constituents=47,
            missing_constituents=0,
            is_approximate_universe=False,
        )
    )
    assert b_47["expected_constituents"] == 50
    assert b_47["total_constituents"] == 50
    assert b_47["loaded_constituents"] == 47
    assert b_47["missing_constituents"] == 3
    assert b_47["coverage_pct"] == 94.0
    assert b_47["coverage_status"] == "partial"
    assert b_47["partial_coverage"] is True
    assert b_47["approximate_coverage"] is False
    assert b_47["advancing_pct"] == 70.21
    assert b_47["declining_pct"] == 29.79

    # 4. Sanitizer rejects false full-50-stock claims and appends partial 47/50 disclosure
    data = {
        "universe": "NIFTY 50",
        "universe_country": "IN",
        "breadth": b_47,
        "sectors": [{"sector": "Financials", "avg_change_pct": 0.5, "relative_to_benchmark_pp": 0.1}],
        "indices": [{"symbol": "^NSEI", "name": "NIFTY 50", "changePct": 0.4}],
        "headlines": [],
        "upcoming_events": [],
        "released_events": [],
    }
    raw_out = MarketPulse(
        overview="NIFTY 50 gained 0.40%. 70.21% advanced across the full 50-stock universe.",
        confidence="High",
    )
    clean_out, _warns, meta = mkt_ai._sanitize_pulse_output(raw_out, data)
    assert "full 50-stock" not in clean_out.overview.lower()
    assert "false_full_coverage_claim" in meta["removed_reasons"]
    assert "47 of 50 constituents loaded, 94.0%; 3 missing" in clean_out.overview

    # 5. Confidence governance never returns High when NIFTY 50 coverage is incomplete
    conf, reasons = mkt_ai.compute_pulse_confidence(
        {**data, "index_comparison": {"relative_status": "in_line"}, "source_status": {"news": "available", "events": "available"}},
        [],
    )
    assert conf in ("Medium", "Low")
    assert conf != "High"
    assert any("47/50 loaded, 94.0%; 3 missing" in r for r in reasons)


def test_breadth_duplicate_and_invalid_constituents_and_nasdaq_regression() -> None:
    # 6 & 7. Duplicate & invalid symbols excluded from loaded count
    b_dup = mkt_ai.compute_breadth(
        PulseRequest(
            universe="NIFTY 50",
            constituents=[
                ConstituentIn(symbol="RELIANCE.NS", changePct=1.0),
                ConstituentIn(symbol="reliance.ns", changePct=1.0),
                ConstituentIn(symbol="BAD$SYM", changePct=2.0),
                ConstituentIn(symbol="   ", changePct=-1.0),
                ConstituentIn(symbol="TCS.NS", changePct=-0.5),
            ],
        )
    )
    assert b_dup["loaded_constituents"] == 2
    assert b_dup["expected_constituents"] == 50
    assert b_dup["missing_constituents"] == 48

    # 8. NASDAQ 91-stock approximate universe regression preserved
    b_ndx = mkt_ai.compute_breadth(
        PulseRequest(
            universe="Nasdaq 100",
            advancers=50,
            decliners=41,
            unchanged=0,
            total_constituents=91,
            is_approximate_universe=True,
        )
    )
    assert b_ndx["approximate_coverage"] is True
    assert b_ndx["partial_coverage"] is True
    assert b_ndx["coverage_pct"] is None

    # 9. Sector calculations remain consistent
    sa = mkt_ai.analyze_sectors([SectorIn(name="IT", changePct=1.2, weightPct=25.0)], benchmark_change_pct=0.4)
    assert sa["strongest"][0]["sector"] == "IT"
    assert sa["strongest"][0]["relative_to_benchmark_pp"] == 0.8


def test_nifty50_watchlist_isolation(monkeypatch) -> None:
    # 10. Watchlist symbols are excluded when include_watchlist=False
    monkeypatch.setattr(mkt_ai, "_quotes", lambda syms: _mock_quotes(syms))
    monkeypatch.setattr(mkt_ai, "_pulse_news", lambda *_a, **_kw: ([], "available"))
    monkeypatch.setattr(mkt_ai, "_pulse_events", lambda *_a, **_kw: ([], [], "available", None))
    monkeypatch.setattr(mkt_ai, "_corporate_events", lambda *_a, **_kw: [])
    monkeypatch.setattr(mkt_ai, "_period_returns", lambda *_a, **_kw: ({}, []))
    body = PulseRequest(universe="NIFTY 50", watchlist=["AAPL", "MSFT"], advancers=33, decliners=14, unchanged=0)
    data, warns, _latest = mkt_ai.pulse_context(SimpleNamespace(), body, include_watchlist=False)
    assert "watchlist_quotes" not in data
    assert data["breadth"]["expected_constituents"] == 50
    assert data["breadth"]["missing_constituents"] == 3
    assert any("3 constituents in NIFTY 50 were missing live quotes" in w for w in warns)
