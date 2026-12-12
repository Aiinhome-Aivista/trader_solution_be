"""Global events round: official central-bank calendars, all-day events, dividends, coverage."""
import time
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.providers.events import base, registry
from app.providers.events.coverage import TARGET_COUNTRIES, to_alpha2
from app.providers.events.economic import central_banks as cb
from app.services import coverage_service
from app.services import dividend_service as ds
from app.services import economic_service as es
from app.services.dividend_provider import DividendProviderError, YahooDividendProvider
from app.services.economic_provider import collapse_all_day, country_to_region

FED_HTML = """
<h4><a>2026 FOMC Meetings</a></h4>
<div class="row fomc-meeting"><div class="fomc-meeting__month col"><strong>January</strong></div>
<div class="fomc-meeting__date col">27-28</div></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month col"><strong>March</strong></div>
<div class="fomc-meeting__date col">17-18*</div></div>
<div class="row fomc-meeting"><div class="fomc-meeting__month col"><strong>October/November</strong></div>
<div class="fomc-meeting__date col">31-1</div></div>
<h4><a>2027 FOMC Meetings</a></h4>
<div class="row fomc-meeting"><div class="fomc-meeting__month col"><strong>January</strong></div>
<div class="fomc-meeting__date col">26-27</div></div>
"""

ECB_HTML = """<dl>
<dt> 16/12/2026 </dt><dd> Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 1)<br></dd>
<dt> 17/12/2026 </dt><dd> Governing Council of the ECB: monetary policy meeting in Frankfurt (Day 2), followed by press conference<br></dd>
<dt> 17/12/2026 </dt><dd> Press conference following the Governing Council meeting of the ECB in Frankfurt<br></dd>
<dt> 24/02/2027 </dt><dd> Governing Council of the ECB: non-monetary policy meeting (virtual)<br></dd>
<dt> 31/02/2027 </dt><dd> Governing Council of the ECB: monetary policy meeting (impossible date)<br></dd>
</dl>"""


def test_fed_parse_dates_years_and_markers():
    rows = cb.parse_fed(FED_HTML, fetched_at=1, region_of=country_to_region)
    ids = [r["providerEventId"] for r in rows]
    # the Oct/Nov meeting is dated by its final day (1 Nov)
    assert ids == ["fed-fomc-2026-01-28", "fed-fomc-2026-03-18", "fed-fomc-2026-11-01", "fed-fomc-2027-01-27"]
    mar = rows[1]
    assert mar["allDay"] is True and mar["impact"] is None and mar["country"] == "US" and mar["currency"] == "USD"
    assert mar["forecastValue"] is None and mar["actualValue"] is None  # source publishes none: never invented
    assert "Summary of Economic Projections" in mar["description"] and "Meeting March 17-18, 2026" in mar["description"]
    assert datetime.fromtimestamp(mar["timestamp"], tz=UTC) == datetime(2026, 3, 18, tzinfo=UTC)


def test_ecb_parse_keeps_only_market_relevant_valid_rows():
    rows = cb.parse_ecb(ECB_HTML, fetched_at=1, region_of=country_to_region)
    assert len(rows) == 3  # non-monetary meeting and the impossible date are dropped
    assert all(r["country"] == "EU" and r["currency"] == "EUR" and r["allDay"] for r in rows)
    assert rows[0]["eventName"] == "Governing Council of the ECB: monetary policy meeting (Day 1)"
    assert rows[0]["category"] == "Interest Rate Decisions" and rows[2]["category"] == "Central Bank Speeches"
    assert len({r["providerEventId"] for r in rows}) == 3  # two entries on 17/12 do not collide


@pytest.mark.parametrize("fn,bad", [(cb.parse_fed, "<html>redesigned</html>"), (cb.parse_ecb, "<html></html>"), (cb.parse_fed, None)])
def test_calendar_layout_change_is_a_provider_error_not_empty_success(fn, bad):
    with pytest.raises(base.ProviderFetchError, match="unexpected response format"):
        fn(bad, fetched_at=1, region_of=country_to_region)


def test_official_calendar_adapters_fetch_text_from_allowlisted_hosts():
    a = cb.FedFomcCalendar()
    with patch.object(cb, "fetch_json", return_value=(FED_HTML, None)) as fj:
        assert len(a.fetch_events("a", "b")) == 4
        a.fetch_events("a", "b")
    kw = fj.call_args.kwargs
    assert fj.call_count == 1 and kw["as_text"] is True and kw["allowed_hosts"] == frozenset({"www.federalreserve.gov"})


def _ev(country, day_ts, category="Interest Rate Decisions", all_day=False, name="x"):
    return {"country": country, "timestamp": day_ts, "category": category, "allDay": all_day, "eventName": name}


def test_official_all_day_row_collapses_into_timed_provider_row_only():
    day = 1797206400  # a UTC midnight
    timed = _ev("US", day + 18 * 3600, name="Fed Interest Rate Decision")
    official = _ev("US", day, all_day=True, name="FOMC Meeting")
    other_country = _ev("EU", day, all_day=True, name="ECB meeting")
    out = collapse_all_day([timed, official, other_country])
    assert official not in out and timed in out and other_country in out


def test_all_day_events_never_shift_date_across_timezones(engine_session):
    ev = {
        "providerEventId": "fed-fomc-2026-12-16", "eventName": "FOMC Meeting", "country": "US", "region": "North America",
        "currency": "USD",
        "category": "Interest Rate Decisions", "impact": None, "originalTimezone": "UTC", "allDay": True,
        "timestamp": int(datetime(2026, 12, 16, tzinfo=UTC).timestamp()), "previousValue": None, "forecastValue": None, "actualValue": None,
        "unit": None, "description": None, "source": "Federal Reserve", "fetchedAt": int(time.time()),
    }
    with patch.object(es.provider, "fetch_events", return_value=([ev], "Federal Reserve", True)):
        r = es.get_economic_events(None, from_date="2026-12-15", to_date="2026-12-17", tz="America/Los_Angeles", refresh=True)
    item = r.items[0]
    # UTC midnight would be Dec 15 in Los Angeles; date-only events must keep the published date
    assert item.allDay is True and item.eventDate == "2026-12-16" and item.eventTime == "" and item.impact is None


# ───────────────────────── dividends ─────────────────────────


@pytest.fixture
def clean_divs(engine):
    with engine.begin() as c:
        for t in ("dividend_events", "event_provider_coverage", "economic_events", "ipo_events", "event_provider_sync_logs"):
            c.execute(text(f"DELETE FROM {t}"))
    yield


def _div(sym, ex, **kw):
    r = {"symbol": sym, "companyName": f"{sym} Corp", "exchange": "NYSE", "country": "US", "sector": None, "dividendAmount": 0.5,
         "dividendYield": None, "trailingYield": None, "forwardYield": None, "exDividendDate": ex, "recordDate": None, "paymentDate": None,
         "declarationDate": None, "frequency": None, "currency": "USD", "dividendType": None, "source": "Licensed Test",
         "fetchedAt": int(time.time())}
    r.update(kw)
    return r


def _d(offset: int) -> str:
    return (datetime.now(UTC).date() + timedelta(days=offset)).isoformat()


def test_dividend_upsert_preserves_original_currency_and_updates_in_place(engine_session, clean_divs):
    s = engine_session
    row = _div("SAP.DE", _d(3), exchange="XETRA", country="DE", currency="EUR", dividendAmount=2.35)
    assert ds.persist_dividends(s, [row]) == 1
    assert ds.persist_dividends(s, [row]) == 0
    assert ds.persist_dividends(s, [dict(row, paymentDate=_d(30), dividendType="regular")]) == 1  # later announcement fills the date
    got = s.execute(text("SELECT currency, dividend_amount, payment_date, dividend_type, dividend_yield FROM dividend_events")).fetchall()
    assert len(got) == 1 and got[0][0] == "EUR" and got[0][1] == 2.35 and got[0][4] is None  # EUR kept; yield not invented
    assert ds.persist_dividends(s, []) == 0


def _run(rows, **q):
    with patch.object(ds.provider, "fetch_dividends", return_value=(rows, "Licensed Test")):
        return ds.get_dividend_events(None, refresh=True, **q)


def test_dividend_filters_buckets_and_sorting():
    rows = [
        _div("AAA", _d(0), paymentDate=_d(20), declarationDate=_d(-2), country="US"),
        _div("BBB", _d(5), exchange="NSE", country="IN", currency="INR", dividendType="special"),
        _div("CCC", _d(40), exchange="LSE", country="GB", currency="GBP", paymentDate=_d(60)),
        _div("DDD", _d(-120), country="US"),
        _div("EEE", _d(-10), country="US", paymentDate=_d(-1)),
    ]
    sym = lambda r: [i.symbol for i in r.items]  # noqa: E731
    assert sym(_run(rows, bucket="today")) == ["AAA"]
    assert sorted(sym(_run(rows, bucket="week"))) == ["AAA", "BBB"]
    assert sym(_run(rows, bucket="announced")) == ["AAA"]
    assert sorted(sym(_run(rows, bucket="payments"))) == ["AAA", "CCC"]
    assert sym(_run(rows, bucket="historical")) == ["DDD"]
    assert sym(_run(rows, country="IN")) == ["BBB"] and sym(_run(rows, exchange="LSE")) == ["CCC"]
    assert sym(_run(rows, dividend_type="special")) == ["BBB"]
    assert sym(_run(rows, ex_date=_d(5))) == ["BBB"] and sym(_run(rows, payment_date=_d(60))) == ["CCC"]
    r = _run(rows, sort_by="paymentDate", sort_dir="desc", page_size=2)
    assert sym(r) == ["CCC", "AAA"] and r.total == 5 and r.dividendTypes == ["special"]  # nulls last
    assert {i.symbol: i.currency for i in r.items} == {"CCC": "GBP", "AAA": "USD"}  # original currency never converted
    assert sym(_run(rows, sort_by="notAField", page_size=1)) == ["DDD"]  # unknown sort falls back to ex-date


def test_dividend_provider_failure_serves_stored_rows_flagged_stale(engine_session, clean_divs):
    ds.persist_dividends(engine_session, [_div("AAA", _d(3))])
    with patch.object(ds.provider, "fetch_dividends", side_effect=DividendProviderError("HTTP 503")):
        r = ds.get_dividend_events(engine_session, refresh=True)
    assert r.total == 1 and r.stale is True and "stored" in r.warning
    with patch.object(ds.provider, "fetch_dividends", return_value=([], "x")):  # empty response must not erase anything
        assert ds.get_dividend_events(engine_session, refresh=True).total == 1
    assert engine_session.execute(text("SELECT COUNT(*) FROM dividend_events")).scalar() == 1


def test_dividend_failure_with_nothing_stored_raises(engine_session, clean_divs):
    err = DividendProviderError("HTTP 503")
    with patch.object(ds.provider, "fetch_dividends", side_effect=err), pytest.raises(DividendProviderError):
        ds.get_dividend_events(engine_session, refresh=True)


def test_dividends_endpoint_validation(client):
    assert client.get("/api/v1/events/dividends", params={"ex_date": "12/12/2026"}).status_code == 422
    assert client.get("/api/v1/events/dividends", params={"sort_by": "bogus"}).status_code == 422
    assert client.get("/api/v1/events/dividends", params={"bucket": "everything"}).status_code == 422
    assert client.get("/api/v1/events/dividends", params={"page_size": 5000}).status_code == 422


def test_unlicensed_yahoo_runs_in_development_only(monkeypatch):
    st = get_settings()
    monkeypatch.setattr(st, "app_env", "production")
    monkeypatch.setattr(st, "events_allow_unlicensed_providers", None)
    assert YahooDividendProvider().is_configured() is False
    monkeypatch.setattr(st, "events_allow_unlicensed_providers", True)  # explicit operator opt-in
    assert YahooDividendProvider().is_configured() is True
    monkeypatch.setattr(st, "app_env", "development")
    monkeypatch.setattr(st, "events_allow_unlicensed_providers", None)
    assert YahooDividendProvider().is_configured() is True


# ───────────────────────── coverage ─────────────────────────


def test_country_normalisation_for_coverage():
    assert to_alpha2("United States") == "US" and to_alpha2("uk") == "GB" and to_alpha2("IN") == "IN" and to_alpha2("Euro area") == "EU"
    assert to_alpha2("Atlantis") is None and to_alpha2(None) is None


def test_coverage_is_measured_from_stored_data_never_declared(client, engine_session, clean_divs):
    from app.services import ipo_corporate_service as ipo_s
    from app.services.ipo_corporate_provider import merge_ipo_rows

    es.persist_events(engine_session, [
        {"providerEventId": "a", "eventName": "FOMC Meeting", "country": "US", "region": "x", "currency": "USD", "category": "c",
         "impact": None, "originalTimezone": "UTC", "allDay": True, "timestamp": int(time.time()) + 172800, "previousValue": None,
         "forecastValue": None,
         "actualValue": None, "unit": None, "description": None, "source": "Federal Reserve", "fetchedAt": int(time.time())},
    ])
    ds.persist_dividends(engine_session, [_div("RELIANCE.NS", _d(2), exchange="NSE", country="India", currency="INR")])
    ipo_s.persist_ipos(engine_session, merge_ipo_rows([{
        "providerEventId": "acme", "companyName": "Acme Ltd", "country": "IN",
        "expectedDate": (date.today() + timedelta(days=8)).isoformat(),
        "openDate": (date.today() + timedelta(days=8)).isoformat(),
        "status": "Upcoming", "source": "IPOs.markets", "fetchedAt": int(time.time())}]))
    rep = client.get("/api/v1/events/coverage", params={"refresh": "true"}).json()
    eco = rep["categories"]["economic"]
    by = {c["countryCode"]: c for c in eco["countries"]}
    assert by["US"]["status"] == "covered" and by["US"]["providers"] == ["Federal Reserve"]
    assert by["JP"]["status"] == "supported_no_data" and by["BR"]["status"] == "no_provider" and by["BR"]["records"] == 0  # target but nothing stored: reported as a gap
    assert eco["coveredCountries"] == 1 and eco["targetCountries"] == len(TARGET_COUNTRIES)
    assert eco["coveragePct"] == round(100 / len(TARGET_COUNTRIES), 1)
    div = {c["countryCode"]: c for c in rep["categories"]["dividend"]["countries"]}
    assert div["IN"]["status"] == "covered" and div["IN"]["exchanges"] == ["NSE"] and div["US"]["status"] == "no_provider"
    assert {c["countryCode"] for c in rep["categories"]["ipo"]["countries"] if c["status"] == "covered"} == {"IN"}
    q = "SELECT category, provider, country, record_count FROM event_provider_coverage ORDER BY category"
    rows = engine_session.execute(text(q)).fetchall()
    assert ("dividend", "Licensed Test", "IN", 1) in rows


def test_coverage_row_drops_to_zero_but_is_not_deleted_when_data_disappears(client, engine_session, clean_divs):
    ds.persist_dividends(engine_session, [_div("AAA", _d(2))])
    coverage_service.refresh_coverage(engine_session)
    engine_session.execute(text("DELETE FROM dividend_events"))
    engine_session.commit()
    coverage_service.refresh_coverage(engine_session)
    assert engine_session.execute(text("SELECT record_count FROM event_provider_coverage WHERE category='dividend'")).scalar() == 0


def test_registry_has_no_earnings_and_gates_unverified_providers():
    assert all(p.category != "earnings" for p in registry.CATALOGUE)
    states = {p.name: p.classification for p in registry.CATALOGUE}
    assert states["Federal Reserve"] == registry.APPROVED and states["European Central Bank"] == registry.APPROVED_ATTR
    assert states["Bank of England"] == registry.RESTRICTED
    assert not any(p.enabled for p in registry.CATALOGUE if p.category == "dividend")  # no approved dividend source exists
    assert date.today().year >= 2026
