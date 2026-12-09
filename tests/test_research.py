import httpx
import pytest
from fastapi.testclient import TestClient

from app.analytics import research as R
from app.llm.verify import unverified_numbers
from app.main import app
from app.providers.yahoo_fundamentals import FundamentalsError, SymbolNotFound, YahooFundamentals
from app.services import research_service as rs


def series(vals, dates):
    return [{"date": d, "value": v} for d, v in zip(dates, vals, strict=True)]


QD = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def company(sector="Technology", **over):
    c = {
        "symbol": "TST",
        "price": {"longName": "Test Inc.", "currency": "USD", "regularMarketPrice": 120.0, "marketCap": 2.5e11},
        "profile": {"sector": sector, "industry": "Software", "country": "US", "longBusinessSummary": "Makes software. " * 60},
        "summary": {"trailingPE": 30.0, "forwardPE": 25.0, "fiftyTwoWeekHigh": 125.0, "fiftyTwoWeekLow": 80.0,
                    "fiftyDayAverage": 115.0, "twoHundredDayAverage": 100.0},
        "stats": {"priceToBook": 8.0},
        "fin": {"operatingMargins": 0.30, "profitMargins": 0.22, "returnOnEquity": 0.28, "debtToEquity": 40.0, "currentRatio": 2.0,
                "targetMeanPrice": 140.0, "numberOfAnalystOpinions": 30, "recommendationKey": "buy"},
        "reco": {"buy": 20, "hold": 8},
        "series": {"revenue_q": series([100, 105, 110, 115, 125], QD), "net_income_q": series([20, 21, 22, 23, 25], QD),
                   "op_income_q": series([30, 31, 33, 34, 37], QD),
                   "revenue_y": series([300, 360, 420], ["2023-12-31", "2024-12-31", "2025-12-31"]),
                   "fcf_y": series([50, 60, 70], ["2023-12-31", "2024-12-31", "2025-12-31"])},
    }
    c.update(over)
    return c


def peer(sym, pe, ind="Software"):
    return {"symbol": sym, "price": {"shortName": sym, "marketCap": 1e11}, "profile": {"industry": ind},
            "summary": {"trailingPE": pe, "forwardPE": pe - 3}, "stats": {"priceToBook": 5.0},
            "fin": {"operatingMargins": 0.2, "returnOnEquity": 0.15}}


def test_note_growth_flags_and_peer_discount():
    n = R.build(company(), [peer("A", 40.0), peer("B", 45.0), peer("C", 50.0)])
    assert round(n["results"]["yoy"]["revenue"], 3) == 0.25 and round(n["results"]["yoy"]["net_income"], 3) == 0.25
    titles = {f["title"] for f in n["flags"]}
    assert {"Growing sales", "High operating margin", "Cheaper than peers", "Above 200-day average", "Low debt"} <= titles
    pe = next(x for x in n["valuation"]["vs_peers"] if x["key"] == "pe")
    assert pe["peer_median"] == 45.0 and round(pe["diff_pct"], 3) == round(30 / 45 - 1, 3)
    assert n["business"]["summary"].endswith(".") and len(n["business"]["summary"]) <= 600


def test_peer_median_needs_three_peers():
    n = R.build(company(), [peer("A", 40.0), peer("B", 45.0)])
    assert next(x for x in n["valuation"]["vs_peers"] if x["key"] == "pe")["peer_median"] is None


def test_score_is_bounded_and_transparent():
    n = R.build(company(), [peer("A", 40.0), peer("B", 45.0), peer("C", 50.0)])
    s = n["score"]
    assert 0 <= s["total"] <= 100 and len(s["factors"]) == 5
    assert all(f["score"] is None or 0 <= f["score"] <= 10 for f in s["factors"])
    assert all(f["inputs"] for f in s["factors"] if f["score"] is not None)


def test_financial_companies_skip_leverage():
    n = R.build(company(sector="Financial Services", fin={"debtToEquity": 900.0, "currentRatio": 0.2, "operatingMargins": 0.4,
                                                          "profitMargins": 0.3, "returnOnEquity": 0.16}), [])
    assert n["health"]["debt_to_equity"] is None and n["business"]["financial"] is True
    assert not {"Heavy debt", "Tight liquidity"} & {f["title"] for f in n["flags"]}
    assert next(f for f in n["score"]["factors"] if f["key"] == "health")["score"] is None


def test_yoy_is_date_based_so_a_skipped_quarter_gives_none_not_a_wrong_number():
    # 2025-09-30 is missing, as Yahoo does for some NSE stocks
    dates = ["2025-06-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    c = company()
    c["series"]["revenue_q"] = series([100, 110, 120, 130, 140], dates)
    assert R.build(c, [])["results"]["yoy"]["revenue"] is None


def test_loss_making_and_shrinking_are_flagged():
    c = company()
    c["series"]["revenue_q"] = series([200, 190, 180, 170, 160], QD)
    c["series"]["net_income_q"] = series([10, 5, 0, -5, -10], QD)
    titles = {f["title"] for f in R.build(c, [])["flags"]}
    assert {"Shrinking sales", "Falling profit", "Loss-making"} <= titles


def test_empty_data_does_not_crash_and_gives_no_score():
    n = R.build({"symbol": "X", "price": {}, "profile": {}, "summary": {}, "stats": {}, "fin": {}, "reco": {}, "series": {}}, [])
    assert n["score"]["total"] is None and n["flags"] == [] and n["name"] == "X"


def test_facts_are_compact_and_formatted():
    f = R.facts(R.build(company(), [peer("A", 40.0), peer("B", 45.0), peer("C", 50.0)]))
    assert f["market_cap"] == "250.00 billion USD" and f["revenue_yoy_pct"] == 25.0 and f["strengths"]


# ---- number guard ----
def test_unverified_numbers():
    facts = {"pe": 30.0, "market_cap": "250.00 billion USD", "revenue_yoy_pct": 25.0, "latest_quarter": "2026-09-30"}
    assert unverified_numbers("P/E is 30.0, market cap 250 billion USD, sales up 25% as of 2026.", facts) == []
    assert unverified_numbers("Sales up 31.5% and P/E 30", facts) == ["31.5"]
    assert unverified_numbers("Score 72 out of 100", {"score_out_of_100": 72}) == []


# ---- provider ----
def make_transport(calls, summary_status=(200,), body=None):
    codes = list(summary_status)

    def handler(req: httpx.Request):
        calls.append(str(req.url).split("?")[0])
        u = str(req.url)
        if "fc.yahoo.com" in u:
            return httpx.Response(404)
        if "getcrumb" in u:
            return httpx.Response(200, text=f"crumb{sum('getcrumb' in c for c in calls)}")
        if "quoteSummary" in u:
            code = codes.pop(0) if codes else 200
            ok = {"quoteSummary": {"result": [{"price": {"longName": {"raw": None}, "marketCap": {"raw": 5}}}]}}
            return httpx.Response(code, json=body or ok)
        return httpx.Response(200, json={"timeseries": {"result": []}})

    return httpx.MockTransport(handler)


def test_provider_unwraps_raw_values_and_reuses_crumb():
    calls: list[str] = []
    y = YahooFundamentals(make_transport(calls))
    assert y.company("AAPL")["price"]["marketCap"] == 5
    y.company("MSFT")
    assert sum("getcrumb" in c for c in calls) == 1


def test_provider_refreshes_crumb_once_on_401():
    calls: list[str] = []
    y = YahooFundamentals(make_transport(calls, summary_status=(401, 200)))
    y.company("AAPL")
    assert sum("getcrumb" in c for c in calls) == 2


def test_provider_not_found_and_errors():
    assert pytest.raises(SymbolNotFound, YahooFundamentals(make_transport([], (404,))).company, "ZZZ")
    assert pytest.raises(FundamentalsError, YahooFundamentals(make_transport([], (500,))).company, "ZZZ")
    assert YahooFundamentals(make_transport([], (500,))).peer_stats("ZZZ") is None


# ---- API ----
def test_research_endpoint(monkeypatch):
    monkeypatch.setattr(rs, "_yf", type("Y", (), {"company": lambda self, s: company(), "peer_stats": lambda self, s: peer(s, 40.0)})())
    rs._cache.clear()
    cl = TestClient(app)
    r = cl.get("/api/v1/research/tst")
    assert r.status_code == 200 and r.json()["symbol"] == "TST" and r.json()["score"]["total"] is not None
    assert cl.get("/api/v1/research/bad symbol!").status_code in (404, 422)


def test_research_endpoint_maps_errors(monkeypatch):
    def boom(self, s):
        raise SymbolNotFound(s)

    monkeypatch.setattr(rs, "_yf", type("Y", (), {"company": boom})())
    rs._cache.clear()
    assert TestClient(app).get("/api/v1/research/ZZZ").status_code == 404
