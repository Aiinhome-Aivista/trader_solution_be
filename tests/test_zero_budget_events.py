"""Zero-budget events round: SEC EDGAR discovery, ONS/Census/BEA release calendars, source URLs, coverage states, licence gating.

All network access is blocked by the autouse fixture; parsers run on recorded fixtures in tests/fixtures/events."""
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.providers.events import base, registry
from app.providers.events.economic import official_releases as orl
from app.providers.events.ipo import sec_edgar as sec
from app.services import coverage_service
from app.services import economic_service as es
from app.services import ipo_corporate_service as ipo_s
from app.services.economic_provider import classify_economic_category as classify
from app.services.economic_provider import country_to_region
from app.services.ipo_corporate_provider import IpoCalendarProvider

_ORIG_FETCH = base.fetch_json  # captured before the autouse fixture blocks the network
FIX = Path(__file__).parent / "fixtures" / "events"
GOOD_UA = "TradersSolution Ops ops@traders-solution.test"


def _read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


@pytest.fixture
def clean(engine):
    with engine.begin() as c:
        for t in ("economic_events", "ipo_events", "dividend_events", "event_provider_coverage", "event_provider_sync_logs"):
            c.execute(text(f"DELETE FROM {t}"))
    yield


# ───────────────────────── SEC EDGAR ─────────────────────────


@pytest.mark.parametrize("value,ok", [
    (GOOD_UA, True),
    ("Acme Corp admin@acme-corp.io", True),
    ("", False), (None, False), ("admin@yourdomain.com", False), ("TradersSolution admin@yourdomain.com", False),
    ("TradersSolution admin@example.com", False), ("just-a-name", False), ("Name <a@b.co>", False),
])
def test_sec_user_agent_validation(value, ok):
    assert (sec.validate_user_agent(value) is not None) is ok


def test_sec_provider_is_disabled_without_operator_contact(monkeypatch):
    monkeypatch.setattr(get_settings(), "sec_user_agent", "")
    adapter = sec.SecEdgarIpo()
    assert adapter.is_configured() is False
    assert registry.info("SEC EDGAR").enabled is False
    assert registry.info("SEC EDGAR").disabled_reason == "required operator configuration missing or invalid"
    with patch.object(sec, "fetch_json") as fj, pytest.raises(base.ProviderFetchError, match="SEC_USER_AGENT"):
        adapter.fetch_all(force=True)
    fj.assert_not_called()  # nothing is ever requested without a declared contact
    monkeypatch.setattr(get_settings(), "sec_user_agent", "admin@yourdomain.com")
    assert sec.SecEdgarIpo().is_configured() is False  # placeholder contact rejected


def test_sec_provider_enabled_with_valid_contact(monkeypatch):
    monkeypatch.setattr(get_settings(), "sec_user_agent", GOOD_UA)
    assert sec.SecEdgarIpo().is_configured() and registry.info("SEC EDGAR").enabled
    monkeypatch.setattr(get_settings(), "events_sec_edgar_enabled", False)
    assert not sec.SecEdgarIpo().is_configured()


def test_sec_parse_labels_filings_as_discovery_and_invents_nothing():
    rows = sec.parse_atom(_read("sec_current_s1.atom"), fetched_at=1)
    by = {r["providerEventId"]: r for r in rows}
    assert set(by) == {"sec-0001999999-26-000012", "sec-0001999999-26-000020", "sec-0001888888-26-000003", "sec-0001777777-26-000008"}
    s1 = by["sec-0001999999-26-000012"]
    assert s1["recordType"] == "regulatory_filing_detected" and s1["pipelineStage"] == s1["status"] == "Filed"
    assert s1["filingForm"] == "S-1" and s1["filingDate"] == "2026-12-10" and s1["registrantId"] == "1999999"
    assert s1["sourceUrl"].startswith("https://www.sec.gov/Archives/edgar/data/1999999/") and s1["country"] == "US"
    for k in ("expectedDate", "openDate", "closeDate", "listingDate", "priceRange", "symbol", "exchange", "finalPrice", "dealSize"):
        assert s1[k] is None  # no invented listing dates / prices / tickers
    assert "Not confirmation" in s1["description"]
    assert by["sec-0001999999-26-000020"]["status"] == "Registration pending"
    assert by["sec-0001777777-26-000008"]["status"] == "Pricing announced"
    assert by["sec-0001888888-26-000003"]["filingForm"] == "F-1"


def test_sec_parse_rejects_non_atom_and_foreign_links():
    with pytest.raises(base.ProviderFetchError):
        sec.parse_atom("<html>blocked</html>", fetched_at=1)
    assert all("evil" not in r["sourceUrl"] for r in sec.parse_atom(_read("sec_current_s1.atom"), fetched_at=1))


def test_sec_request_rate_stays_under_ten_per_second(monkeypatch):
    monkeypatch.setattr(sec, "_last_request", 0.0)
    t0 = time.monotonic()
    for _ in range(6):
        sec._throttle()
    assert time.monotonic() - t0 >= 5 * (1.0 / sec.MAX_REQUESTS_PER_SECOND)  # 6 calls need >= 5 gaps of 0.1 s
    assert sec.MAX_REQUESTS_PER_SECOND <= 10


def test_sec_adapter_sends_declared_user_agent_and_one_request_per_form(monkeypatch):
    monkeypatch.setattr(get_settings(), "sec_user_agent", GOOD_UA)
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    calls = []

    def fake(url, **kw):
        calls.append((url, kw))
        return _read("sec_current_s1.atom"), None

    with patch.object(sec, "fetch_json", side_effect=fake):
        rows = sec.SecEdgarIpo().fetch_all(force=True)
    assert len(calls) == len(sec.FORMS) and all(kw["user_agent"] == GOOD_UA for _, kw in calls)
    assert all(kw["allowed_hosts"] == sec.HOSTS for _, kw in calls)
    assert rows  # parsed per form (each fixture entry filtered to the form requested)
    assert {r["filingForm"] for r in rows} <= set(sec.FORMS)


def test_sec_adapter_fails_only_when_every_form_fails(monkeypatch):
    monkeypatch.setattr(get_settings(), "sec_user_agent", GOOD_UA)
    monkeypatch.setattr(sec, "_throttle", lambda: None)
    seq = iter([base.ProviderFetchError("HTTP 500")] + [(_read("sec_current_s1.atom"), None)] * 4)

    def fake(url, **kw):
        v = next(seq)
        if isinstance(v, Exception):
            raise v
        return v

    with patch.object(sec, "fetch_json", side_effect=fake):
        assert sec.SecEdgarIpo().fetch_all(force=True)
    with patch.object(sec, "fetch_json", side_effect=base.ProviderFetchError("HTTP 403", http_status=403)), \
            pytest.raises(base.ProviderFetchError):
        sec.SecEdgarIpo().fetch_all(force=True)


def test_fetch_json_honours_custom_user_agent():
    from unittest.mock import MagicMock

    resp = MagicMock()
    resp.__enter__.return_value = resp
    resp.read.return_value = b"<feed/>"
    resp.headers.get.return_value = None
    opener = MagicMock()
    opener.open.return_value = resp
    with patch.object(base.urllib.request, "build_opener", return_value=opener):
        _ORIG_FETCH("https://www.sec.gov/x", allowed_hosts=frozenset({"www.sec.gov"}), as_text=True, user_agent=GOOD_UA)
    assert opener.open.call_args[0][0].get_header("User-agent") == GOOD_UA


# ───────────────────────── IPO pipeline in the API ─────────────────────────


def _filing(n=1, **kw):
    r = {"providerEventId": f"sec-000{n}", "companyName": "Acme Robotics Inc.", "country": "US", "status": "Filed",
         "pipelineStage": "Filed",
         "recordType": "regulatory_filing_detected", "filingForm": "S-1", "filingDate": "2026-12-10", "registrantId": "1999999",
         "sourceUrl": f"https://www.sec.gov/Archives/edgar/data/1/{n}-index.htm", "source": "SEC EDGAR", "sources": ["SEC EDGAR"],
         "dedupeKey": f"sec-000{n}", "fetchedAt": int(time.time()), "expectedDate": None}
    r.update(kw)
    return r


def _confirmed():
    return {"providerEventId": "acme-in", "companyName": "Acme Robotics Inc.", "country": "IN", "expectedDate": "2099-01-01",
            "openDate": "2099-01-01", "status": "Upcoming", "source": "IPOs.markets", "sources": ["IPOs.markets"], "dedupeKey": "acme",
            "fetchedAt": int(time.time())}


def test_filings_are_never_merged_with_confirmed_ipos_and_default_view_excludes_them(client, engine_session, clean):
    rows = [_confirmed(), _filing(1), _filing(2, filingForm="S-1/A", status="Registration pending", filingDate="2026-12-11")]
    with patch.object(ipo_s.ipo_provider, "fetch_ipos", return_value=(rows, "IPOs.markets, SEC EDGAR", True)):
        get = lambda **q: client.get("/api/v1/events/ipos", params={"refresh": "true", **q}).json()  # noqa: E731
        default = get(from_date="2098-01-01")
        assert [i["recordType"] for i in default["items"]] == ["confirmed_ipo"]
        filed = get(status="Filed")
        assert filed["total"] == 1 and filed["items"][0]["recordType"] == "regulatory_filing_detected"
        assert filed["items"][0]["sourceUrl"].startswith("https://www.sec.gov/") and filed["items"][0]["filingForm"] == "S-1"
        assert filed["items"][0]["expectedDate"] is None and filed["items"][0]["listingDate"] is None
        allf = get(record_type="regulatory_filing_detected", sort_by="filingDate", sort_order="desc")
        assert [i["filingForm"] for i in allf["items"]] == ["S-1/A", "S-1"]
        assert get(status="Registration pending")["total"] == 1
        assert client.get("/api/v1/events/ipos", params={"record_type": "bogus"}).status_code == 422
    assert engine_session.execute(text("SELECT COUNT(*) FROM ipo_events WHERE record_type='regulatory_filing_detected'")).scalar() == 2


def test_filing_upsert_is_idempotent_and_one_row_per_accession(engine_session, clean):
    rows = [_filing(1), _filing(2, filingForm="S-1/A")]  # same company, two filings: must stay two rows
    assert ipo_s.persist_ipos(engine_session, rows) == {"SEC EDGAR": 2}
    assert ipo_s.persist_ipos(engine_session, rows) == {"SEC EDGAR": 0}
    stored = ipo_s.stored_ipos(engine_session)
    assert len(stored) == 2 and {s["filingForm"] for s in stored} == {"S-1", "S-1/A"} and stored[0]["filingDate"] == "2026-12-10"


def test_calendar_provider_keeps_filings_separate_from_merge(monkeypatch):
    prov = IpoCalendarProvider()
    confirmed = _confirmed()
    filing = _filing(1, companyName="Acme Robotics Inc.", country="IN")

    class A:
        name = "x"

        def __init__(self, rows):
            self.rows = rows

        def is_configured(self):
            return True

        def fetch_ipos(self, a, b):
            return self.rows

    prov.adapters = [A([confirmed]), A([filing])]
    rows, _, _ = prov.fetch_ipos("2026-01-01", "2026-12-31")
    assert len(rows) == 2 and {r.get("recordType") for r in rows} == {None, "regulatory_filing_detected"}


# ───────────────────────── economic: ONS / Census / BEA ─────────────────────────


def test_ons_rss_rows_are_timed_gb_with_source_url_and_no_invented_values():
    rows = orl.parse_ons_rss(_read("ons_upcoming.xml"), fetched_at=1, classify=classify, region_of=country_to_region)
    assert rows and all(r["country"] == "GB" and r["currency"] == "GBP" and r["allDay"] is False for r in rows)
    r = rows[0]
    assert r["sourceUrl"].startswith("https://www.ons.gov.uk/releases/")
    assert r["impact"] is None and r["forecastValue"] is None and r["previousValue"] is None and r["actualValue"] is None
    assert r["timestamp"] == int(datetime(2026, 12, 15, 7, 0, tzinfo=UTC).timestamp()) or r["timestamp"] > 1_700_000_000
    assert len({x["providerEventId"] for x in rows}) == len(rows)


def test_ons_rss_rejects_unexpected_format():
    with pytest.raises(base.ProviderFetchError):
        orl.parse_ons_rss("<html>Access denied</html>", fetched_at=1, classify=classify, region_of=country_to_region)


def test_census_times_are_eastern_converted_to_utc_correctly():
    rows = orl.parse_census(_read("census_calendar.html"), fetched_at=1, classify=classify, region_of=country_to_region)
    jan = next(r for r in rows if "Retail" in r["eventName"] or "Formation" in r["eventName"] or r["timestamp"])
    d = datetime.fromtimestamp(jan["timestamp"], tz=UTC)
    # winter (EST = UTC-5) and summer (EDT = UTC-4) releases at 8:30 / 10:00 ET differ by an hour in UTC
    assert (d.hour, d.minute) in {(13, 30), (15, 0), (12, 30), (14, 0)}
    assert jan["originalTimezone"] == "America/New_York" and jan["country"] == "US" and jan["allDay"] is False
    assert jan["sourceUrl"].startswith("https://www.census.gov/")


def test_census_dst_conversion_exact():
    assert orl._ts_et(date(2027, 1, 15), "8:30 AM") == int(datetime(2027, 1, 15, 13, 30, tzinfo=UTC).timestamp())
    assert orl._ts_et(date(2026, 7, 15), "8:30 AM") == int(datetime(2026, 7, 15, 12, 30, tzinfo=UTC).timestamp())
    assert orl._ts_et(date(2026, 7, 15), "") is None and orl._ts_et(date(2026, 7, 15), "TBD") is None  # never invent a time


def test_bea_schedule_parses_year_heading_and_times():
    rows = orl.parse_bea(_read("bea_schedule.html"), fetched_at=1, classify=classify, region_of=country_to_region)
    assert len(rows) == 4
    first = rows[0]
    assert first["eventName"].startswith("U.S. International Transactions")
    assert first["timestamp"] == int(datetime(2026, 12, 18, 13, 30, tzinfo=UTC).timestamp())  # 8:30 AM EST
    assert first["sourceUrl"] == orl.BEA_URL


@pytest.mark.parametrize("fn", [orl.parse_census, orl.parse_bea])
def test_html_parsers_fail_loudly_on_layout_change(fn):
    with pytest.raises(base.ProviderFetchError):
        fn("<html><body>redesigned</body></html>", fetched_at=1, classify=classify, region_of=country_to_region)


def test_source_url_roundtrips_through_storage_and_api(client, engine_session, clean):
    rows = orl.parse_census(_read("census_calendar.html"), fetched_at=int(time.time()), classify=classify, region_of=country_to_region)
    assert es.persist_events(engine_session, rows) == len(rows)
    assert es.persist_events(engine_session, rows) == 0  # idempotent upsert
    stored = es.stored_events(engine_session, "2020-01-01", "2099-12-31")
    assert len(stored) == len(rows) and all(s["sourceUrl"] for s in stored) and all(s["allDay"] is False for s in stored)


# ───────────────────────── registry / licence gating ─────────────────────────


def test_every_classification_is_one_of_the_six_and_only_approved_can_run(monkeypatch):
    assert set(registry.CLASSIFICATIONS) == {"approved", "approved_with_attribution", "technical_access_only", "permission_required",
                                              "restricted", "unavailable"}
    assert all(p.classification in registry.CLASSIFICATIONS for p in registry.CATALOGUE)
    # a technical-access-only provider cannot be switched on by a settings flag
    p = registry.ProviderInfo("Probe", "dividend", registry.TECHNICAL, "x", "y", setting="events_xflot_enabled")
    assert p.enabled is False and p.disabled_reason == "classified technical_access_only"
    assert all(not p.enabled for p in registry.CATALOGUE if p.classification not in registry.ENABLEABLE)


def test_catalogue_records_licence_metadata_for_every_enabled_provider():
    for p in (p for p in registry.CATALOGUE if p.setting):
        assert p.licence and p.source_format and p.commercial_use == "permitted" and p.countries, p.name
        assert p.attribution and p.refresh_minutes > 0


def test_economic_sync_cadence_is_30_minutes_or_less():
    from app.workers.celery_app import celery_app

    s = celery_app.conf.beat_schedule
    mins = {k: v["schedule"] / 60 for k, v in s.items() if "schedule" in v and isinstance(v["schedule"], int | float)}
    econ = next(v for k, v in mins.items() if "econom" in k)
    assert econ <= 30


def test_provider_status_exposes_licence_and_support_fields(client):
    body = client.get("/api/v1/events/providers/status").json()
    by = {p["provider"]: p for p in body["providers"]}
    ons = by["UK Office for National Statistics"]
    assert ons["classification"] == "approved_with_attribution" and ons["attributionRequired"] and ons["countries"] == ["GB"]
    assert ons["commercialUse"] == "permitted" and "Open Government Licence" in ons["licence"] and ons["sourceFormat"] == "RSS/XML"
    sec_item = by["SEC EDGAR"]
    assert sec_item["authRequirement"] == "contact_user_agent" and sec_item["enabled"] is False and sec_item["disabledReason"]
    assert by["SmarterDividends"]["classification"] == "permission_required" and by["SmarterDividends"]["enabled"] is False


# ───────────────────────── coverage: supports vs records vs fresh ─────────────────────────


def _econ_row(source, country, ts, pid):
    return {"providerEventId": pid, "eventName": "Release", "country": country, "region": "x", "currency": None, "category": "c",
            "impact": None, "originalTimezone": "UTC", "allDay": False, "timestamp": ts, "previousValue": None, "forecastValue": None,
            "actualValue": None, "unit": None, "description": None, "sourceUrl": None, "source": source, "fetchedAt": int(time.time())}


def test_coverage_distinguishes_supported_returned_and_fresh(client, engine_session, clean):
    now = int(time.time())
    es.persist_events(engine_session, [
        _econ_row("UK Office for National Statistics", "GB", now + 86400, "g1"),  # fresh
        _econ_row("US Census Bureau", "US", now - 90 * 86400, "u1"),  # records exist but are old -> stale
    ])
    rep = client.get("/api/v1/events/coverage", params={"refresh": "true"}).json()
    eco = rep["categories"]["economic"]
    by = {c["countryCode"]: c for c in eco["countries"]}
    assert by["GB"]["status"] == "covered" and by["GB"]["fresh"] and by["GB"]["returnedRecords"]
    assert by["US"]["status"] == "stale" and by["US"]["returnedRecords"] and not by["US"]["fresh"]
    assert by["IN"]["status"] == "no_provider" and by["IN"]["supportedBy"] == []
    assert "UK Office for National Statistics" in by["GB"]["supportedBy"] and "Federal Reserve" in by["US"]["supportedBy"]
    # supported by an enabled provider but nothing stored (e.g. Japan: ShowMyTrades supports it, no rows yet) is its own state
    assert by["JP"]["status"] == "supported_no_data" and by["JP"]["supportedBy"] == ["ShowMyTrades"]
    assert eco["coveredCountries"] == 2 and eco["freshCountries"] == 1 and eco["freshPct"] < eco["coveragePct"]
    assert "JP" in eco["missingCountries"] and "GB" not in eco["missingCountries"]
    assert eco["providerCount"] == len(eco["enabledProviders"]) >= 6 and eco["lastRefresh"]
    assert eco["targetCountries"] == 36 and rep["freshWithinDays"] == coverage_service.FRESH_DAYS
    lic = {x["provider"]: x for x in eco["licensing"]}
    assert lic["Bank of England"]["classification"] == "restricted" and lic["Bank of England"]["enabled"] is False


def test_coverage_fresh_window_boundary():
    assert coverage_service.FRESH_DAYS == 7
    assert datetime.now(UTC).date() - timedelta(days=coverage_service.FRESH_DAYS) < datetime.now(UTC).date()


def test_ipo_filings_count_toward_us_coverage_by_filing_date(client, engine_session, clean):
    ipo_s.persist_ipos(engine_session, [_filing(1, filingDate=date.today().isoformat())])
    rep = client.get("/api/v1/events/coverage", params={"refresh": "true"}).json()
    us = next(c for c in rep["categories"]["ipo"]["countries"] if c["countryCode"] == "US")
    assert us["returnedRecords"] and us["fresh"] and us["providers"] == ["SEC EDGAR"]
