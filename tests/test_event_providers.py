"""Keyless event providers: HTTP layer, parsers, normalisation, merge/dedupe, persistence, fallback, API."""
import io
import json
import time
import urllib.error
from datetime import date
from unittest.mock import patch

import pytest
from sqlalchemy import text

from app.providers.events import base, registry
from app.providers.events.economic import showmytrades as smt
from app.providers.events.ipo import ipos_markets as ipom
from app.providers.events.ipo import xflot
from app.providers.events.ipo._common import band_bounds, norm_name
from app.services import economic_service as es
from app.services import event_sync
from app.services import ipo_corporate_service as ipo_s
from app.services.economic_provider import EconomicProviderError, classify_economic_category, country_to_region
from app.services.ipo_corporate_provider import EventProviderError, merge_ipo_rows

_ORIG = base.fetch_json  # captured at import, before the autouse fixture blocks the network
HOSTS = frozenset({"example.test"})
TODAY = date(2026, 12, 12)


# ───────────────────────── HTTP layer ─────────────────────────


class _Resp:
    def __init__(self, body: bytes, status=200, headers=None):
        self._b, self.status, self.headers = body, status, headers or {}

    def read(self, n=-1):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(script):
    """Opener whose successive calls play ``script`` (a response or an exception to raise)."""
    calls = []

    class _O:
        def open(self, req, timeout=None):
            calls.append((req, timeout))
            item = script[min(len(calls) - 1, len(script) - 1)]
            if isinstance(item, Exception):
                raise item
            return item

    return _O(), calls


def _http_err(code, headers=None):
    return urllib.error.HTTPError("https://example.test/x", code, "err", headers or {}, io.BytesIO(b""))


def _fetch(script, **kw):
    o, calls = _opener(script)
    with patch.object(base.urllib.request, "build_opener", return_value=o):
        out = _ORIG("https://example.test/x", allowed_hosts=HOSTS, sleep=lambda s: None, **kw)
    return out, calls




def test_fetch_success_returns_json_and_etag():
    (data, etag), calls = _fetch([_Resp(b'{"a": 1}', headers={"ETag": '"v1"'})])
    assert data == {"a": 1} and etag == '"v1"'
    assert calls[0][0].get_header("User-agent").startswith("TradersSolution")
    assert calls[0][0].get_header("Cookie") is None and calls[0][0].get_header("Authorization") is None  # keyless


def test_fetch_retries_5xx_then_succeeds_with_bounded_attempts():
    (data, _), calls = _fetch([_http_err(503), _http_err(502), _Resp(b"[1]")])
    assert data == [1] and len(calls) == 3
    with pytest.raises(base.ProviderFetchError):
        _fetch([_http_err(500)])  # never loops forever: 1 + max_retries attempts
    o, calls = _opener([_http_err(500)])
    with patch.object(base.urllib.request, "build_opener", return_value=o), pytest.raises(base.ProviderFetchError):
        _ORIG("https://example.test/x", allowed_hosts=HOSTS, sleep=lambda s: None)
    assert len(calls) == 3  # default events_http_max_retries=2


def test_fetch_rate_limit_honours_retry_after_then_gives_up():
    sleeps = []
    o, calls = _opener([_http_err(429, {"Retry-After": "2"}), _Resp(b"{}")])
    with patch.object(base.urllib.request, "build_opener", return_value=o):
        _ORIG("https://example.test/x", allowed_hosts=HOSTS, sleep=sleeps.append)
    assert len(calls) == 2 and sleeps and sleeps[0] >= 2


@pytest.mark.parametrize("code", [401, 403, 404])
def test_fetch_auth_and_client_errors_are_not_retried(code):
    o, calls = _opener([_http_err(code)])
    with patch.object(base.urllib.request, "build_opener", return_value=o), pytest.raises(base.ProviderFetchError) as ei:
        _ORIG("https://example.test/x", allowed_hosts=HOSTS, sleep=lambda s: None)
    assert len(calls) == 1 and ei.value.http_status == code


def test_fetch_timeout_invalid_json_and_not_modified():
    with pytest.raises(base.ProviderFetchError, match="network error"):
        _fetch([TimeoutError()])
    with pytest.raises(base.ProviderFetchError, match="invalid JSON"):
        _fetch([_Resp(b"<html>nope</html>")])
    with pytest.raises(base.NotModified):
        _fetch([_http_err(304)], etag='"v1"')


def test_fetch_rejects_non_allowlisted_hosts_and_schemes():
    for url in ("https://evil.test/x", "http://example.test/x", "https://user:pw@example.test/x", "file:///etc/passwd"):
        with pytest.raises(base.ProviderFetchError, match="allow-listed"):
            _ORIG(url, allowed_hosts=HOSTS)


def test_clean_text_strips_html_and_control_chars():
    assert base.clean_text("<script>alert(1)</script>Hello\x00 <b>World</b>") == "alert(1) Hello World"
    assert base.clean_text("   ") is None and base.clean_text(None) is None
    assert base.to_float("") is None and base.to_float(None) is None and base.to_float("x") is None and base.to_float(0) == 0.0


# ───────────────────────── ShowMyTrades ─────────────────────────

SMT_PAYLOAD = {
    "generated_at": "2026-12-12T08:51:51Z",
    "events": [
        {"ts": 1797197400, "time": "2026-12-13T21:30:00Z", "currency": "NZD", "impact": "medium", "title": "Business NZ PSI",
         "forecast": "", "previous": "51.7", "actual": "", "id": "nzd-business-nz-psi.20261213T2130", "status": "scheduled"},
        {"ts": 1797204000, "currency": "USD", "impact": "holiday", "title": "<b>Bank Holiday</b>", "forecast": "", "previous": "",
         "actual": "", "id": "usd-holiday", "status": "tentative"},
        {"ts": 1797210000, "currency": "XXX", "impact": "high", "title": "Unknown currency", "id": "x"},
        {"currency": "EUR", "impact": "high", "title": "No timestamp", "id": "y"},
        {"ts": 1797220000, "currency": "EUR", "impact": "high", "title": "CPI YoY", "forecast": "2.1%", "previous": "2.0%",
         "actual": "0%", "id": "eur-cpi", "status": "moved", "moved_from": "2026-12-12T10:00:00Z"},
        "garbage",
    ],
}


def _smt(payload=SMT_PAYLOAD):
    return smt.parse_events(payload, fetched_at=1796990000, classify=classify_economic_category, region_of=country_to_region)


def test_smt_normalisation_missing_values_impact_and_utc():
    rows, data_ts = _smt()
    by_id = {r["providerEventId"]: r for r in rows}
    assert set(by_id) == {"nzd-business-nz-psi.20261213T2130", "usd-holiday", "eur-cpi"}  # malformed rows skipped, not guessed
    nz = by_id["nzd-business-nz-psi.20261213T2130"]
    assert nz["impact"] == "Medium" and nz["country"] == "NZ" and nz["currency"] == "NZD" and nz["timestamp"] == 1797197400
    assert nz["forecastValue"] is None and nz["actualValue"] is None and nz["previousValue"] == "51.7"  # "" -> None, never 0
    holiday = by_id["usd-holiday"]
    assert holiday["impact"] is None and holiday["eventName"] == "Bank Holiday"  # holiday = unknown impact; tags stripped
    assert by_id["usd-holiday"]["description"] == "Date/time tentative"
    cpi = by_id["eur-cpi"]
    assert cpi["actualValue"] == "0%" and cpi["category"] == "Inflation / CPI" and cpi["country"] == "EU"  # a real "0%" is preserved
    assert cpi["description"].startswith("Rescheduled from")
    assert data_ts and data_ts > 1.7e9


def test_smt_schema_change_raises_provider_error():
    for bad in ({"events": "nope"}, {"data": []}, [], None):
        with pytest.raises(base.ProviderFetchError, match="unexpected response format"):
            _smt(bad)


def test_smt_covers_nine_currencies():
    assert set(smt.CURRENCY_COUNTRY) == {"USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "CNY"}


def test_adapter_records_health_and_serves_snapshot_within_interval():
    a = smt.ShowMyTradesEconomic()
    with patch.object(smt, "fetch_json", return_value=(SMT_PAYLOAD, '"e1"')) as fj:
        assert len(a.fetch_events("2026-12-12", "2026-12-20")) == 3
        assert len(a.fetch_events("2026-12-12", "2026-12-20")) == 3
        assert fj.call_count == 1  # rate-polite: second call served from snapshot
    h = base.get_health("ShowMyTrades")
    assert h.last_success and h.consecutive_failures == 0


def test_adapter_failure_is_recorded_and_unexpected_parse_error_is_contained():
    a = smt.ShowMyTradesEconomic()
    err = base.ProviderFetchError("HTTP 503", http_status=503)
    with patch.object(smt, "fetch_json", side_effect=err), pytest.raises(base.ProviderFetchError):
        a.fetch_events("a", "b")
    h = base.get_health("ShowMyTrades")
    assert h.consecutive_failures == 1 and h.last_error == "HTTP 503"
    with patch.object(smt, "fetch_json", return_value=({"events": [{"ts": 1, "currency": "USD", "title": "x"}]}, None)), \
            patch.object(smt, "parse_events", side_effect=KeyError("boom")), pytest.raises(base.ProviderFetchError, match="unexpected"):
        smt.ShowMyTradesEconomic().fetch_events("a", "b")


# ───────────────────────── IPO providers ─────────────────────────


def _issue(**kw):
    d = {"slug": "acme-limited", "name": "Acme Limited", "board": "sme", "stage": "listed", "symbol": "ACME", "open": "2026-12-01",
         "close": "2026-12-03", "listing": "2026-12-08", "band": "Rs.175 to Rs.180", "price": 191.0, "size": None, "sub": 26.71,
         "gain": 9.95, "sector": None, "note": None}
    d.update(kw)
    return d


def _parse_issues(issues):
    return ipom.parse_issues({"issues": issues}, fetched_at=1796990000, today=TODAY)


def test_ipos_markets_status_from_dates():
    cases = {
        "upcoming": dict(stage="rhp_filed", open="2026-12-15", close="2026-12-17", listing=None, sub=None, gain=None, price=None),
        "open": dict(stage="open", open="2026-12-10", close="2026-12-15", listing=None),
        "closing": dict(stage="open", open="2026-12-10", close="2026-12-13", listing=None),
        "closed": dict(stage="closed", open="2026-12-05", close="2026-12-09", listing=None),
        "listed": dict(stage="post_listing"),
    }
    rows = {k: _parse_issues([_issue(slug=k, name=k, **v)])[0] for k, v in cases.items()}
    assert {k: r["status"] for k, r in rows.items()} == {
        "upcoming": "Upcoming", "open": "Open", "closing": "Closing Soon", "closed": "Closed", "listed": "Listed"}


def test_ipos_markets_fields_missing_values_and_filters():
    rows = _parse_issues([
        _issue(),
        _issue(slug="undated", name="Undated", open=None, close=None, listing=None, stage="drhp_filed"),  # pipeline: not a calendar event
        _issue(slug="old", name="Old", open="2010-01-01", close="2010-01-03", listing="2010-01-08"),  # outside 24-month history
        _issue(slug="nulls", name="Nulls Ltd", band=None, price=None, sub=None, gain=None, symbol=None),
    ])
    assert [r["providerEventId"] for r in rows] == ["acme-limited", "nulls"]
    a, n = rows
    assert (a["priceBandLow"], a["priceBandHigh"], a["priceRange"]) == (175.0, 180.0, "₹175 – ₹180")
    assert a["country"] == "IN" and a["exchange"] is None and a["board"] == "SME" and a["lotSize"] is None and a["gmp"] is None
    assert n["priceBandLow"] is None and n["priceRange"] is None and n["subscriptionX"] is None and n["symbol"] is None  # None, not 0


def test_band_parsing_and_name_normalisation():
    assert band_bounds("Rs.99") == (99.0, 99.0)
    assert band_bounds("120.00 - 127.00") == (120.0, 127.0)
    assert band_bounds("TBA") == (None, None) and band_bounds(None) == (None, None)
    assert norm_name("Mahanadi Coalfields Ltd.") == norm_name("MAHANADI COALFIELDS LIMITED") == "mahanadi coalfields"


XFLOT = {"ok": True, "ipos": [
    {"slug": "acme-ipo", "name": "Acme", "board": "SME", "status": "LISTED", "exchange": "nse", "symbol": "acme", "priceMin": 175,
     "priceMax": 180, "lotSize": 800, "issueSizeCr": 45.5, "openDate": "2026-12-01T00:00:00.000Z", "closeDate": "2026-12-03T00:00:00.000Z",
     "listingDate": "2026-12-08T00:00:00.000Z", "lastGmp": 12, "lastGmpPct": 6.6, "gmpDisputed": True, "lastSubX": 20.0},
    {"slug": "nogmp", "name": "No Gmp", "status": "UPCOMING", "openDate": "2026-12-20T00:00:00.000Z", "lastGmp": None, "priceMin": None},
    {"name": "no slug or dates"},
]}


def test_xflot_parse_gmp_is_unofficial_and_nulls_stay_null():
    rows = xflot.parse_ipos(XFLOT, fetched_at=1)
    assert [r["providerEventId"] for r in rows] == ["acme-ipo", "nogmp"]
    a, n = rows
    assert a["gmp"] == 12.0 and a["gmpClassification"] == "unofficial" and a["gmpDisputed"] is True
    assert (a["exchange"], a["symbol"], a["lotSize"], a["openDate"]) == ("NSE", "ACME", 800, "2026-12-01")
    assert n["gmp"] is None and n["gmpClassification"] is None and n["gmpPct"] is None and n["priceBandLow"] is None
    with pytest.raises(base.ProviderFetchError):
        xflot.parse_ipos({"ok": True}, fetched_at=1)


def test_merge_dedupes_across_providers_and_keeps_original_records():
    im = _parse_issues([_issue(name="Acme Limited"), _issue(slug="solo", name="Solo Ltd", symbol="SOLO")])
    xf = xflot.parse_ipos(XFLOT, fetched_at=2)
    merged = {m["companyName"]: m for m in merge_ipo_rows(im + xf)}
    acme = merged["Acme Limited"]
    assert len(merged) == 3 and acme["sources"] == ["IPOs.markets", "Xflot"] and acme["source"] == "IPOs.markets + Xflot"
    assert acme["lotSize"] == 800 and acme["exchange"] == "NSE" and acme["gmp"] == 12.0  # gaps filled from Xflot
    assert acme["priceBandLow"] == 175.0 and acme["subscriptionX"] == 26.71  # facts keep the higher-priority provider
    assert len(acme["_parts"]) == 2 and {p["source"] for p in acme["_parts"]} == {"IPOs.markets", "Xflot"}
    assert merged["Solo Ltd"]["gmp"] is None and merged["Solo Ltd"]["gmpClassification"] is None
    reordered = {m["companyName"]: m for m in merge_ipo_rows(xf + im)}
    assert reordered["Acme Limited"]["dedupeKey"] == acme["dedupeKey"] and reordered["Acme Limited"]["lotSize"] == 800  # order-independent


# ───────────────────────── persistence / fallback / API ─────────────────────────


@pytest.fixture
def clean_events(engine):
    with engine.begin() as c:
        for t in ("economic_events", "ipo_events", "event_provider_sync_logs"):
            c.execute(text(f"DELETE FROM {t}"))
    yield


def _econ(i=1, **kw):
    ev = {"providerEventId": f"id-{i}", "eventName": f"Event {i}", "country": "US", "region": "North America", "currency": "USD",
          "category": "Macro / Other", "impact": "High", "originalTimezone": "UTC", "timestamp": 1797197400 + i * 3600,
          "previousValue": "1.0", "forecastValue": None, "actualValue": None, "unit": None, "description": None,
          "source": "ShowMyTrades", "fetchedAt": int(time.time())}
    ev.update(kw)
    return ev


def test_economic_upsert_is_idempotent_updates_actuals_and_never_deletes(engine_session, clean_events):
    s = engine_session
    assert es.persist_events(s, [_econ(1), _econ(2)]) == 2
    assert es.persist_events(s, [_econ(1), _econ(2)]) == 0  # idempotent
    assert es.persist_events(s, [_econ(1, actualValue="2.5", forecastValue="2.4")]) == 1  # actual arrives later -> update, not duplicate
    assert es.persist_events(s, []) == 0
    rows = s.execute(text("SELECT event_name, actual_value FROM economic_events ORDER BY event_name")).fetchall()
    assert rows == [("Event 1", "2.5"), ("Event 2", None)]  # empty provider response did not delete anything; missing stays NULL


def test_economic_provider_failure_serves_stored_data_flagged_stale(engine_session, clean_events):
    es.persist_events(engine_session, [_econ(1, timestamp=1797197400)])
    with patch.object(es.provider, "fetch_events", side_effect=EconomicProviderError("HTTP 503")):
        r = es.get_economic_events(engine_session, from_date="2026-12-13", to_date="2026-12-14", refresh=True)
    assert r.total == 1 and r.stale is True and "last stored" in r.warning and r.items[0].eventName == "Event 1"


def test_economic_failure_without_stored_data_raises(engine_session, clean_events):
    with patch.object(es.provider, "fetch_events", side_effect=EconomicProviderError("HTTP 503")), pytest.raises(EconomicProviderError):
        es.get_economic_events(engine_session, from_date="2026-12-13", to_date="2026-12-14", refresh=True)


def test_economic_merges_stored_history_with_fresh_rows(engine_session, clean_events):
    es.persist_events(engine_session, [_econ(1, actualValue="9.9", timestamp=1797197400)])
    fresh = [_econ(2, timestamp=1797197400 + 7200)]
    with patch.object(es.provider, "fetch_events", return_value=(fresh, "ShowMyTrades", True)):
        r = es.get_economic_events(engine_session, from_date="2026-12-13", to_date="2026-12-14", refresh=True)
    assert r.total == 2 and r.stale is False
    assert {i.actualValue for i in r.items} == {"9.9", None}
    assert r.attributions and r.attributions[0].provider == "ShowMyTrades"


def _ipo_row(name, **kw):
    r = {"providerEventId": name.lower().replace(" ", "-"), "companyName": name, "symbol": None, "exchange": None, "country": "IN",
         "expectedDate": "2026-12-20", "openDate": "2026-12-20", "closeDate": "2026-12-22", "listingDate": None, "status": "Upcoming",
         "source": "IPOs.markets", "fetchedAt": int(time.time()), "board": "SME"}
    r.update(kw)
    return r


def _provider_returns(rows):
    return patch.object(ipo_s.ipo_provider, "fetch_ipos", return_value=(merge_ipo_rows(rows), "IPOs.markets", True))


def test_ipo_persist_idempotent_and_never_deletes(engine_session, clean_events):
    beta = _ipo_row("Beta Ltd", openDate="2026-12-10", expectedDate="2026-12-10", closeDate="2026-12-12")
    rows = merge_ipo_rows([_ipo_row("Alpha Ltd"), beta])
    assert ipo_s.persist_ipos(engine_session, rows) == {"IPOs.markets": 2}
    assert ipo_s.persist_ipos(engine_session, rows) == {"IPOs.markets": 0}
    assert ipo_s.persist_ipos(engine_session, []) == {}
    assert engine_session.execute(text("SELECT COUNT(*) FROM ipo_events")).scalar() == 2


def test_ipo_endpoint_filters_pagination_sorting_and_status(client, engine_session, clean_events):
    rows = [
        _ipo_row("Alpha Ltd", symbol="ALPHA", exchange="NSE", openDate="2026-12-20", expectedDate="2026-12-20"),
        _ipo_row("Beta Ltd", symbol="BETA", exchange="BSE", openDate="2026-12-10", closeDate="2026-12-13", expectedDate="2026-12-10"),
        _ipo_row("Gamma Ltd", symbol="GAMMA", exchange="NSE", openDate="2026-12-01", closeDate="2026-12-03", listingDate="2026-12-09",
                 expectedDate="2026-12-01", status="Listed", gmp=15.0, gmpClassification="unofficial", source="Xflot"),
        _ipo_row("Delta Ltd", symbol="DELTA", openDate="2025-01-01", closeDate="2025-01-03", listingDate="2025-01-08",
                 expectedDate="2025-01-01", status="Listed"),
    ]
    today = date(2026, 12, 12)
    with _provider_returns(rows), patch.object(ipo_s, "datetime") as dt:
        dt.now.return_value.date.return_value = today
        dt.fromtimestamp = __import__("datetime").datetime.fromtimestamp
        get = lambda **q: client.get("/api/v1/events/ipos", params={"refresh": "true", **q}).json()  # noqa: E731
        body = get(status="Upcoming")
        assert [i["companyName"] for i in body["items"]] == ["Alpha Ltd"]
        assert [i["companyName"] for i in get(status="Closing Soon")["items"]] == ["Beta Ltd"]  # closes tomorrow (IST date)
        assert [i["companyName"] for i in get(status="Recently Listed")["items"]] == ["Gamma Ltd"]
        assert [i["companyName"] for i in get(status="Historical")["items"]] == ["Delta Ltd"]
        gamma = get(symbol="gamma")["items"][0]
        assert gamma["gmp"] == 15.0 and gamma["gmpClassification"] == "unofficial"
        assert get(exchange="BSE")["total"] == 1 and get(country="IN", status="Upcoming")["total"] == 1
        page = get(status="Listed", page_size=1, page=2, sort_by="companyName", sort_order="asc")
        assert page["total"] == 2 and page["pageSize"] == 1 and page["items"][0]["companyName"] == "Gamma Ltd"
        assert client.get("/api/v1/events/ipos", params={"page_size": 500}).status_code == 422  # sensible maximum
        assert client.get("/api/v1/events/ipos", params={"sort_by": "bogus"}).status_code == 422
        assert body["attributions"] and body["stale"] is False


def test_ipo_provider_failure_falls_back_to_stored_rows_and_flags_stale(client, engine_session, clean_events):
    ipo_s.persist_ipos(engine_session, merge_ipo_rows([_ipo_row("Alpha Ltd", openDate="2099-01-10", expectedDate="2099-01-10")]))
    with patch.object(ipo_s.ipo_provider, "fetch_ipos", side_effect=EventProviderError("HTTP 500")):
        r = client.get("/api/v1/events/ipos", params={"refresh": "true", "status": "Upcoming"})
    body = r.json()
    assert r.status_code == 200 and body["stale"] is True and body["total"] == 1 and "stored" in body["warning"]


def test_ipo_provider_failure_without_data_is_502_not_mock(client, clean_events):
    with patch.object(ipo_s.ipo_provider, "fetch_ipos", side_effect=EventProviderError("HTTP 500")):
        r = client.get("/api/v1/events/ipos", params={"refresh": "true"})
    assert r.status_code == 502 and "Traceback" not in r.text


def test_provider_status_endpoint(client, engine_session, clean_events):
    base.record_result("ShowMyTrades", "economic", ok=True, started=1.0, fetched=5, data_ts=1797000000)
    base.record_result("Xflot", "ipo", ok=False, started=1.0, error="HTTP 503", http_status=503)
    event_sync.flush_sync_logs(engine_session)
    body = client.get("/api/v1/events/providers/status").json()
    by = {p["provider"]: p for p in body["providers"]}
    assert by["ShowMyTrades"]["availability"] == "available" and by["ShowMyTrades"]["latestDataTimestamp"] == 1797000000
    assert by["Xflot"]["availability"] == "unavailable" and by["Xflot"]["latestError"] == "HTTP 503" and by["Xflot"]["lastFailedSync"]
    for name in ("XOOMAR", "PipAtlas", "Bank of England", "oanor IPO API"):
        assert by[name]["enabled"] is False and by[name]["availability"] == "disabled"
    assert by["IPOs.markets"]["availability"] == "unknown"  # enabled, never synced
    assert "raw" not in json.dumps(body).lower()


def test_only_approved_providers_can_be_enabled():
    enabled = {p.name for p in registry.CATALOGUE if p.enabled}
    assert enabled <= {"ShowMyTrades", "Federal Reserve", "European Central Bank", "IPOs.markets", "Xflot",
                       "UK Office for National Statistics",
                       "US Census Bureau", "US Bureau of Economic Analysis"}  # SEC EDGAR stays off without SEC_USER_AGENT
    assert all(p.classification in registry.ENABLEABLE for p in registry.CATALOGUE if p.setting)


def test_provider_can_be_disabled_by_configuration(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "events_xflot_enabled", False)
    assert xflot.XflotIpo().is_configured() is False and registry.info("Xflot").enabled is False
    assert [a.name for a in ipo_s.ipo_provider.adapters if a.is_configured()] == ["IPOs.markets"]


def test_economic_endpoint_currency_filter_pagination_and_facets(client, engine_session, clean_events):
    evs = [_econ(1, currency="USD"), _econ(2, currency="EUR", country="EU"), _econ(3, currency="EUR", country="EU", impact="Low")]
    with patch.object(es.provider, "fetch_events", return_value=(evs, "ShowMyTrades", True)):
        get = lambda **q: client.get("/api/v1/events/economic", params={"from_date": "2026-12-13", "to_date": "2026-12-14", "refresh": "true", **q}).json()  # noqa: E731,E501
        body = get(currency="EUR", impact="Low")
        assert [i["providerEventId"] for i in body["items"]] == ["id-3"]
        assert body["currencies"] == ["EUR", "USD"] and get()["total"] == 3
        assert get(page_size=2, page=2)["items"][0]["providerEventId"] == "id-3"
        assert client.get("/api/v1/events/economic", params={"page_size": 1000}).status_code == 422
