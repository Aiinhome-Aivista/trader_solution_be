"""Service + API behaviour with fake providers: fallback, persistence, caching, staleness, response shape."""

from dataclasses import replace
from datetime import date

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.fundamentals import cache, calc, service
from app.fundamentals.fields import KEYS
from app.fundamentals.providers.base import reset_cooldowns
from app.fundamentals.types import NoData, NormalizedProfile, NormalizedStatement, NotSupported, ProviderUnavailable
from app.models.fundamentals import FinancialStatement, Instrument


class Fake:
    """Scriptable provider. `script` maps (statement, period) -> list | Exception."""

    def __init__(self, name, script=None, profile=None, configured=True):
        self.name, self.script, self._profile, self._configured, self.calls = (
            name,
            script or {},
            profile,
            configured,
            [],
        )

    def configured(self):
        return self._configured

    def statements(self, symbol, statement, period, limit):
        self.calls.append((symbol, statement, period, limit))
        r = self.script.get((statement, period), NoData("none"))
        if isinstance(r, Exception):
            raise r
        return r[:limit]

    def profile(self, symbol):
        if isinstance(self._profile, Exception) or self._profile is None:
            raise self._profile or NoData("none")
        return self._profile

    def ratios(self, symbol, period, limit):
        raise NotSupported("fake")


def mk(kind, end, vals, src="fmp", cur="USD", period="annual", fy=None, fp=None):
    full = {k: None for k in KEYS[kind]}
    full.update(vals)
    return NormalizedStatement(kind, period, date.fromisoformat(end), cur, full, src, fy, fp, date.fromisoformat(end))


INCOME = [
    mk(
        "income",
        "2024-12-31",
        {
            "total_revenue": 1200.0,
            "gross_profit": 500.0,
            "operating_income": 300.0,
            "net_income": 224.0,
            "eps_diluted": 2.24,
        },
        fy=2024,
        fp="FY",
    ),
    mk(
        "income",
        "2023-12-31",
        {"total_revenue": 1000.0, "gross_profit": 400.0, "operating_income": 200.0, "net_income": 150.0},
        fy=2023,
        fp="FY",
    ),
]
BALANCE = [
    mk(
        "balance",
        "2024-12-31",
        {
            "total_assets": 2000.0,
            "total_liabilities": 1000.0,
            "total_equity": 1000.0,
            "total_liabilities_and_equity": 2000.0,
            "long_term_debt": 400.0,
            "short_term_debt": 100.0,
            "cash_and_equivalents": 300.0,
        },
        fy=2024,
        fp="FY",
    )
]
CASHFLOW = [mk("cashflow", "2024-12-31", {"operating_cash_flow": 350.0, "capex": -100.0}, fy=2024, fp="FY")]
ALL = {("income", "annual"): INCOME, ("balance", "annual"): BALANCE, ("cashflow", "annual"): CASHFLOW}
PROFILE = NormalizedProfile(
    "TST",
    "Test Corp",
    "fmp",
    exchange="NASDAQ",
    industry="Software",
    sector="Technology",
    country="US",
    website="https://t.test",
    currency="USD",
    market_cap=5e9,
    description="Makes tests.",
)


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    monkeypatch.setattr(cache, "_client", lambda: None)  # in-process cache only; never touch a real Redis
    cache.reset_local()
    reset_cooldowns()
    monkeypatch.setattr(service, "market_context", lambda s: calc.Market(22.4, 4480.0, "USD", "Yahoo Finance"))
    yield
    service.set_providers(None)


def use(*providers):
    service.set_providers(list(providers))
    return providers


def test_income_statement_response_shape_and_provenance(client):
    use(Fake("fmp", ALL))
    r = client.get("/api/v1/fundamentals/aapl/income-statement?period=annual&limit=5")
    assert r.status_code == 200
    j = r.json()
    assert j["symbol"] == "AAPL" and j["statement"] == "income" and j["period"] == "annual" and j["currency"] == "USD"
    assert (
        j["source"] == "fmp"
        and j["availability"] in ("available", "partial")
        and j["served_from"] == "provider"
        and j["last_updated"]
    )
    assert [p["fiscal_year"] for p in j["periods"]] == [2024, 2023]
    assert j["periods"][0]["period_end_date"] == "2024-12-31" and j["periods"][0]["source"] == "fmp"
    rows = {x["key"]: x for x in j["rows"]}
    assert rows["total_revenue"]["values"] == [1200.0, 1000.0] and rows["total_revenue"]["kind"] == "reported"
    assert rows["research_and_development"]["values"] == [None, None]  # missing stays null, not 0
    assert rows["revenue_growth"]["kind"] == "calculated" and rows["revenue_growth"]["values"] == [0.2, None]
    assert (
        "prior year" in rows["revenue_growth"]["methodology"].lower()
        or "earlier" in rows["revenue_growth"]["methodology"]
    )


def test_individual_endpoints_and_financials_endpoint_agree(client):
    use(Fake("fmp", ALL))
    for path, st in (("balance-sheet", "balance"), ("cash-flow", "cashflow")):
        a = client.get(f"/api/v1/fundamentals/TST/{path}").json()
        b = client.get(f"/api/v1/fundamentals/TST/financials?statement={st}&period=annual").json()
        assert a["statement"] == b["statement"] == st and a["rows"] == b["rows"]
    bal = client.get("/api/v1/fundamentals/TST/balance-sheet").json()
    rows = {x["key"]: x for x in bal["rows"]}
    assert rows["net_debt"]["values"] == [200.0] and rows["working_capital"]["values"] == [None]
    assert bal["checks"][0]["status"] == "ok"
    cf = {x["key"]: x for x in client.get("/api/v1/fundamentals/TST/cash-flow").json()["rows"]}
    assert cf["free_cash_flow"]["values"] == [250.0] and cf["free_cash_flow"]["kind"] == "calculated"


def test_validation(client):
    use(Fake("fmp", ALL))
    assert client.get("/api/v1/fundamentals/BAD$SYM/income-statement").status_code == 422
    assert client.get("/api/v1/fundamentals/TST/financials?statement=nope").status_code == 422
    assert client.get("/api/v1/fundamentals/TST/income-statement?period=weekly").status_code == 422
    assert client.get("/api/v1/fundamentals/TST/income-statement?limit=0").status_code == 422


def test_fallback_to_next_provider_when_primary_fails_or_lacks_data(client):
    primary = Fake("fmp", {("income", "annual"): NotSupported("402")})
    backup = Fake("finnhub", {("income", "annual"): [replace(INCOME[0], source="finnhub")]})
    use(primary, backup)
    j = client.get("/api/v1/fundamentals/TST/income-statement").json()
    assert j["source"] == "finnhub" and len(j["periods"]) == 1 and primary.calls and backup.calls
    # primary outage -> backup too
    service.set_providers(
        [
            Fake("fmp", {("balance", "annual"): ProviderUnavailable("down")}),
            Fake("yahoo", {("balance", "annual"): [replace(BALANCE[0], source="yahoo")]}),
        ]
    )
    assert client.get("/api/v1/fundamentals/TST/balance-sheet").json()["source"] == "yahoo"


def test_unconfigured_providers_are_skipped_and_all_failing_is_unavailable_not_500(client):
    skipped = Fake("fmp", ALL, configured=False)
    use(skipped, Fake("finnhub", {}))
    r = client.get("/api/v1/fundamentals/NOPE/income-statement")
    assert r.status_code == 200 and not skipped.calls
    j = r.json()
    assert j["availability"] == "unavailable" and j["rows"] == [] and "finnhub" in j["message"]


def test_one_unavailable_statement_does_not_break_the_others(client):
    use(Fake("fmp", {("income", "annual"): INCOME, ("cashflow", "annual"): CASHFLOW}))
    assert client.get("/api/v1/fundamentals/TST/balance-sheet").json()["availability"] == "unavailable"
    assert client.get("/api/v1/fundamentals/TST/income-statement").json()["availability"] != "unavailable"
    s = client.get("/api/v1/fundamentals/TST/summary").json()
    m = {x["key"]: x for x in s["metrics"]}
    assert s["availability"] == "partial" and m["revenue"]["value"] == 1200.0 and m["total_assets"]["value"] is None
    assert m["total_assets"]["kind"] == "unavailable" and m["free_cash_flow"]["value"] == 250.0


def test_persistence_then_db_serves_without_calling_providers(client, engine_session):
    p = Fake("fmp", ALL)
    use(p)
    client.get("/api/v1/fundamentals/TST/income-statement?limit=2")
    assert engine_session.scalar(select(func.count()).select_from(FinancialStatement)) == 2
    assert engine_session.scalar(select(Instrument.symbol)) == "TST"
    n = len(p.calls)
    cache.invalidate("TST")  # drop the response cache only: next answer must come from the database
    j = client.get("/api/v1/fundamentals/TST/income-statement?limit=2").json()
    assert j["served_from"] == "database" and len(p.calls) == n and len(j["periods"]) == 2
    j2 = client.get("/api/v1/fundamentals/TST/income-statement?limit=2").json()
    assert j2["served_from"] == "cache"


def test_duplicate_periods_are_upserted_not_duplicated(client, engine_session):
    use(Fake("fmp", ALL))
    client.get("/api/v1/fundamentals/TST/income-statement?limit=2")
    with sessionmaker(bind=engine_session.get_bind())() as fresh:
        service.raw_statements(fresh, "TST", "income", "annual", 6, force=True)
    assert engine_session.scalar(select(func.count()).select_from(FinancialStatement)) == 2
    with pytest.raises(IntegrityError):  # the DB itself rejects a second row for the same period
        engine_session.execute(
            text(
                "INSERT INTO financial_statements (instrument_id, statement_type, period_type, period_end_date, currency, "
                "financial_data, source, fetched_at) "
                "SELECT instrument_id, statement_type, period_type, period_end_date, currency, financial_data, source, fetched_at "
                "FROM financial_statements LIMIT 1"
            )
        )
    engine_session.rollback()


def test_incomplete_or_other_currency_refetch_never_overwrites_history(client, engine_session):
    use(Fake("fmp", ALL))
    client.get("/api/v1/fundamentals/TST/income-statement?limit=2")
    thin = mk("income", "2024-12-31", {"total_revenue": 9.0}, src="yahoo")
    eur = mk(
        "income",
        "2023-12-31",
        {k: 1.0 for k in ("total_revenue", "gross_profit", "operating_income", "net_income")},
        src="yahoo",
        cur="EUR",
    )
    inst = engine_session.scalar(select(Instrument))
    service.save_statements(engine_session, inst.id, [thin, eur])
    rows = {r.period_end_date.isoformat(): r for r in engine_session.scalars(select(FinancialStatement))}
    assert rows["2024-12-31"].financial_data["total_revenue"] == 1200.0 and rows["2024-12-31"].source == "fmp"
    assert rows["2023-12-31"].currency == "USD" and rows["2023-12-31"].financial_data["total_revenue"] == 1000.0
    fuller = mk(
        "income",
        "2024-12-31",
        {
            "total_revenue": 1201.0,
            "gross_profit": 500.0,
            "operating_income": 300.0,
            "net_income": 224.0,
            "eps_diluted": 2.24,
            "ebitda": 350.0,
        },
        src="yahoo",
    )
    service.save_statements(engine_session, inst.id, [fuller])
    engine_session.expire_all()
    r = engine_session.scalar(
        select(FinancialStatement).where(FinancialStatement.period_end_date == date(2024, 12, 31))
    )
    assert r.financial_data["total_revenue"] == 1201.0 and r.source == "yahoo"  # a more complete fetch does replace


def test_stale_database_served_when_providers_go_down(client, engine_session):
    use(Fake("fmp", ALL))
    client.get("/api/v1/fundamentals/TST/income-statement?limit=2")
    engine_session.execute(text("UPDATE financial_statements SET fetched_at = fetched_at - INTERVAL 3 DAY"))
    engine_session.commit()
    cache.reset_local()
    use(Fake("fmp", {("income", "annual"): ProviderUnavailable("down")}))
    j = client.get("/api/v1/fundamentals/TST/income-statement?limit=2").json()
    assert (
        j["stale"] is True
        and j["served_from"] == "database"
        and len(j["periods"]) == 2
        and "unavailable" in j["message"]
    )
    assert j["availability"] != "unavailable"


def test_mixed_currency_history_is_not_combined(client, engine_session):
    old_eur = mk("income", "2022-12-31", {"total_revenue": 5.0, "net_income": 1.0}, src="fmp", cur="EUR")
    use(Fake("fmp", {("income", "annual"): [INCOME[0], old_eur]}))
    j = client.get("/api/v1/fundamentals/TST/income-statement").json()
    assert [p["currency"] for p in j["periods"]] == ["USD"] and any("different currency" in w for w in j["warnings"])


def test_pagination_and_limits(client):
    many = [mk("income", f"{2024 - i}-12-31", {"total_revenue": 100.0 + i}, fy=2024 - i) for i in range(8)]
    use(Fake("fmp", {("income", "annual"): many}))
    p1 = client.get("/api/v1/fundamentals/TST/income-statement?limit=3&page=1").json()
    p2 = client.get("/api/v1/fundamentals/TST/income-statement?limit=3&page=2").json()
    assert [p["fiscal_year"] for p in p1["periods"]] == [2024, 2023, 2022] and p1["has_more"]
    assert [p["fiscal_year"] for p in p2["periods"]] == [2021, 2020, 2019]


def test_ratios_endpoint_methodology_and_market_data(client):
    use(Fake("fmp", ALL))
    j = client.get("/api/v1/fundamentals/TST/ratios?period=annual&limit=2").json()
    by = {r["key"]: r for r in j["ratios"]}
    assert j["market"]["price"] == 22.4 and j["periods"][0]["period_end_date"] == "2024-12-31"
    assert (
        by["gross_margin"]["latest"]["value"] == pytest.approx(500 / 1200)
        and by["gross_margin"]["latest"]["kind"] == "calculated"
    )
    assert by["gross_margin"]["methodology"] and by["gross_margin"]["description"]
    assert (
        by["current_ratio"]["latest"]["kind"] == "unavailable"
    )  # current assets/liabilities never reported -> not invented
    assert by["pe"]["latest"]["value"] == pytest.approx(10.0) and by["pe"]["market_dependent"]
    assert by["pe"]["values"][1]["value"] is None
    assert len(j["ratios"]) == len(calc.RATIO_DEFS)


def test_profile_endpoint_and_persistence(client, engine_session):
    use(Fake("fmp", ALL, profile=PROFILE))
    j = client.get("/api/v1/fundamentals/TST/profile").json()
    assert (
        j["company_name"] == "Test Corp"
        and j["sector"] == "Technology"
        and j["currency"] == "USD"
        and j["market_cap"] == 5e9
    )
    assert j["source"] == "fmp" and j["availability"] == "available"
    use(Fake("fmp", ALL, profile=NoData("x")))
    cache.reset_local()
    again = client.get("/api/v1/fundamentals/TST/profile").json()
    assert again["company_name"] == "Test Corp" and again["served_from"] == "database"
    nope = client.get("/api/v1/fundamentals/ZZZ/profile").json()
    assert nope["availability"] == "unavailable"


def test_summary_endpoint_metrics(client):
    use(Fake("fmp", ALL))
    j = client.get("/api/v1/fundamentals/TST/summary").json()
    m = {x["key"]: x for x in j["metrics"]}
    assert {
        "revenue",
        "revenue_growth",
        "gross_profit",
        "operating_income",
        "net_income",
        "eps",
        "total_assets",
        "total_liabilities",
        "operating_cash_flow",
        "free_cash_flow",
        "debt_to_equity",
        "roe",
        "roa",
    } <= set(m)
    assert m["revenue_growth"]["value"] == pytest.approx(0.2) and m["revenue_growth"]["kind"] == "calculated"
    assert m["debt_to_equity"]["value"] == pytest.approx(0.5) and m["roe"]["value"] == pytest.approx(0.224)
    assert (
        m["revenue"]["currency"] == "USD"
        and m["revenue"]["period_end_date"] == "2024-12-31"
        and m["revenue"]["source"] == "fmp"
    )
    assert j["period"] == "annual" and j["fiscal_year"] == 2024


def test_refresh_task_function_forces_providers_and_invalidates_cache(client, engine_session):
    p = Fake(
        "fmp",
        {**ALL, ("income", "quarterly"): [mk("income", "2024-12-31", {"total_revenue": 300.0}, period="quarterly")]},
        profile=PROFILE,
    )
    use(p)
    client.get("/api/v1/fundamentals/TST/income-statement?limit=2")
    before = len(p.calls)
    out = service.refresh_symbol(engine_session, "TST", limit=4)
    assert len(p.calls) >= before + 6 and out["income:quarterly"] == 1 and out["balance:annual"] == 1
    j = client.get("/api/v1/fundamentals/TST/income-statement?limit=2").json()
    assert j["served_from"] != "cache"
