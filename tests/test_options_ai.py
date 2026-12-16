import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.schemas.ai_insights import OptionsInsights, OptionsRequest
from app.services.ai import options as opt_ai


def _contract(
    option_type: str,
    strike: float,
    *,
    oi: int | None = 1000,
    vol: int | None = 200,
    iv: float | None = 30.0,
    bid: float | None = 2.0,
    ask: float | None = 2.2,
    expiry: str = "2026-12-18",
    exp_ts: int = 1797552000,
):
    return {
        "contractSymbol": f"AAPL_{option_type}_{strike}",
        "underlying": "AAPL",
        "optionType": option_type,
        "strike": strike,
        "expiration": exp_ts,
        "expiryDate": expiry,
        "lastPrice": 2.1,
        "change": 0.1,
        "changePct": 5.0,
        "bid": bid,
        "ask": ask,
        "volume": vol,
        "openInterest": oi,
        "impliedVolatility": iv,
        "inTheMoney": False,
    }


def _sample_items():
    return [
        _contract("call", 190.0, oi=1500, vol=300, iv=24.0, bid=5.0, ask=5.2),
        _contract("call", 200.0, oi=2500, vol=400, iv=26.0, bid=2.0, ask=2.2),
        _contract("call", 210.0, oi=1000, vol=100, iv=28.0, bid=0.8, ask=0.9),
        _contract("put", 190.0, oi=4000, vol=600, iv=32.0, bid=1.5, ask=1.6),
        _contract("put", 200.0, oi=3000, vol=500, iv=30.0, bid=2.4, ask=2.6),
        _contract("put", 210.0, oi=500, vol=100, iv=34.0, bid=9.0, ask=9.4),
    ]


def test_chain_metrics_ratios_skew_and_dte():
    # Monday Dec 14, 2026 00:00 UTC -> Thursday Dec 24, 2026 00:00 UTC = 10 cal days, 8 trading days
    now_ts = 1797206400.0
    exp_ts = int(now_ts + 10 * 86400)
    m = opt_ai.chain_metrics(_sample_items(), price=200.0, expiry_ts=exp_ts, now_ts=now_ts)
    assert m["call_open_interest"] == 5000
    assert m["put_open_interest"] == 7500
    assert m["total_open_interest"] == 12500
    assert m["put_call_oi_ratio"] == 1.5
    assert m["call_volume"] == 800
    assert m["put_volume"] == 1200
    assert m["total_volume"] == 2000
    assert m["put_call_volume_ratio"] == 1.5
    assert m["total_volume_to_oi_ratio"] == 0.16
    assert m["highest_call_oi_strike"] == {"strike": 200.0, "open_interest": 2500}
    assert m["highest_put_oi_strike"] == {"strike": 190.0, "open_interest": 4000}
    assert m["median_call_iv_pct"] == 26.0
    assert m["median_put_iv_pct"] == 32.0
    assert m["iv_skew_pct"] == 6.0
    assert m["calendar_days_to_expiry"] == 10.0
    assert m["trading_days_to_expiry"] == 8
    assert m["atm_strike"] == 200.0
    assert m["atm_iv_pct"] == 28.0
    assert m["share_missing_bid_ask_pct"] == 0.0


def test_invalid_and_duplicate_contracts_and_null_vs_zero():
    items = [
        _contract("call", 0.0, oi=999),  # invalid strike <= 0
        _contract("invalid", 100.0, oi=999),  # invalid side
        _contract("call", 100.0, oi=None, vol=None, iv=None, bid=None, ask=None),  # duplicate with less data
        _contract("call", 100.0, oi=0, vol=0, iv=None, bid=None, ask=None),  # genuine zero OI/vol
        _contract("put", 100.0, oi=None, vol=None, iv=None, bid=None, ask=None),
    ]
    m = opt_ai.chain_metrics(items, price=100.0, expiry_ts=1797552000, now_ts=1797206400.0)
    assert m["contracts"] == 2
    assert m["invalid_contracts_filtered"] == 2
    assert m["duplicate_contracts_removed"] == 1
    assert m["call_open_interest"] == 0
    assert "put_open_interest" not in m  # None pruned, never treated as genuine zero
    assert "put_call_oi_ratio" not in m


def test_independent_quality_liquidity_and_confidence():
    now_ts = 1797000000.0
    # SAIL-like thin chain with missing bid/ask and missing IV
    sail_items = [
        _contract("call", 110.0, oi=100, vol=5, iv=None, bid=None, ask=None),
        _contract("put", 110.0, oi=80, vol=0, iv=None, bid=0.0, ask=0.0),
    ]
    m = opt_ai.chain_metrics(sail_items, price=110.0, expiry_ts=int(now_ts + 5 * 86400), now_ts=now_ts)
    conf, quality, liq, factors = opt_ai.assess_data_quality(
        [{"expiration_date": "2026-12-18", "metrics": m}],
        as_of_ts=int(now_ts),
        now_ts=now_ts,
    )
    assert conf == "Low"
    assert quality == "Poor"
    assert liq == "Limited"
    assert factors["missing_bid_ask_pct"] == 100.0

    # Rich, fresh, liquid chain -> High confidence, Good source quality, Adequate liquidity
    rich_items = [_contract("call" if i % 2 == 0 else "put", 185.0 + i, oi=1000, vol=200, iv=25.0) for i in range(32)]
    rich_m = opt_ai.chain_metrics(rich_items, price=200.0, expiry_ts=int(now_ts + 10 * 86400), now_ts=now_ts)
    conf_hi, q_hi, liq_hi, _ = opt_ai.assess_data_quality(
        [{"expiration_date": "2026-12-18", "metrics": rich_m}],
        as_of_ts=int(now_ts - 600),
        now_ts=now_ts,
    )
    assert conf_hi == "High"
    assert q_hi == "Good"
    assert liq_hi == "Adequate"

    # Same rich chain when stale (> 4 days old) drops to Poor / Low
    conf_stale, q_stale, _, stale_factors = opt_ai.assess_data_quality(
        [{"expiration_date": "2026-12-18", "metrics": rich_m}],
        as_of_ts=int(now_ts - 5 * 86400),
        now_ts=now_ts,
    )
    assert conf_stale == "Low"
    assert q_stale == "Poor"
    assert stale_factors["freshness"] == "stale"


def test_verify_rejects_unverified_numbers_and_pcr_sentiment_contradictions():
    now_ts = 1797000000.0
    m = opt_ai.chain_metrics(_sample_items(), price=200.0, expiry_ts=int(now_ts + 10 * 86400), now_ts=now_ts)
    data = {"underlying": "AAPL", "underlying_price": 200.0, "expirations": [{"expiration_date": "2026-12-18", "metrics": m}]}

    bad_ai = OptionsInsights(
        summary="Put/Call OI ratio is 1.5. Strike 999 has 88888 open interest.",
        put_call_positioning=[
            "Put/Call OI ratio is 1.5.",
            "PCR above 1 signals bearish direction.",
            "Call open interest exceeds put open interest across the chain.",
        ],
        oi_concentration=["Highest put OI is at strike 190 with 4000 contracts.", "Fake strike 350 has 77777 OI."],
        iv_observations=["ATM IV is 28.0%.", "Call IV is 99.4% which is extreme.", "Call IV is higher than put IV."],
        liquidity=["Near-the-money spread is tight."],
        volume_vs_oi=["No unusual volume spikes."],
        expiration_notes=["Expiration is in 10.0 days."],
        risk_and_volatility=["Stock is guaranteed to rally tomorrow."],
        data_caveats=["Delayed chain."],
        confidence="High",
    )

    cleaned, warns, status = opt_ai.verify_and_sanitize(bad_ai, data, confidence="Medium")
    assert status == "Partially verified"
    assert cleaned.confidence == "Medium"
    assert "999" not in cleaned.summary
    assert "88888" not in cleaned.summary
    assert "1.5" in cleaned.summary
    assert all("signals bearish direction" not in x and "Call open interest exceeds put" not in x for x in cleaned.put_call_positioning)
    assert all("77777" not in x for x in cleaned.oi_concentration)
    assert all("99.4" not in x and "Call IV is higher than put IV" not in x for x in cleaned.iv_observations)
    assert cleaned.risk_and_volatility == []
    assert any("unverified" in w.lower() for w in warns)
    assert any("contradictory" in w.lower() for w in warns)


def test_verify_uses_deterministic_fallback_when_summary_fails():
    now_ts = 1797000000.0
    m = opt_ai.chain_metrics(_sample_items(), price=200.0, expiry_ts=int(now_ts + 10 * 86400), now_ts=now_ts)
    data = {"underlying": "AAPL", "underlying_price": 200.0, "expirations": [{"expiration_date": "2026-12-18", "metrics": m}]}

    all_bad = OptionsInsights(
        summary="AAPL will rally to 999 with 88.5% IV.",
        put_call_positioning=["Fake ratio 9.99."],
        confidence="High",
    )
    cleaned, warns, status = opt_ai.verify_and_sanitize(all_bad, data, confidence="Low")
    assert status == "Failed"
    assert "Deterministic summary" in cleaned.summary
    assert cleaned.confidence == "Low"
    assert any("deterministic summary" in w.lower() for w in warns)


def test_empty_options_chain_raises_404(monkeypatch):
    monkeypatch.setattr(
        opt_ai.ms,
        "get_options_chain",
        lambda *a, **kw: SimpleNamespace(
            items=[],
            selectedExpiration=None,
            underlyingPrice=200.0,
            currency="USD",
            dataKind="delayed",
            source="Yahoo",
            asOf=int(time.time()),
        ),
    )
    with pytest.raises(HTTPException) as exc:
        opt_ai.insights(None, None, OptionsRequest(underlying="AAPL"))
    assert exc.value.status_code == 404
