"""Ratio and derived-row maths. Pure functions, hand-checked numbers."""

from datetime import date

from app.fundamentals import calc
from app.fundamentals.types import NormalizedStatement, ProviderRatios


def st(kind, end, values, cur="USD", period="annual", src="test"):
    return NormalizedStatement(kind, period, date.fromisoformat(end), cur, values, src)


INC = [
    st(
        "income",
        "2024-12-31",
        {
            "total_revenue": 1200.0,
            "cost_of_revenue": 700.0,
            "gross_profit": 500.0,
            "operating_income": 300.0,
            "income_before_tax": 280.0,
            "income_tax_expense": 56.0,
            "interest_expense": 20.0,
            "net_income": 224.0,
            "depreciation_amortization": 50.0,
            "eps_diluted": 2.24,
            "shares_basic": 100.0,
        },
    ),
    st(
        "income",
        "2023-12-31",
        {"total_revenue": 1000.0, "gross_profit": 400.0, "operating_income": 200.0, "net_income": 150.0},
    ),
]
BS = [
    st(
        "balance",
        "2024-12-31",
        {
            "total_assets": 2000.0,
            "total_equity": 1000.0,
            "total_liabilities": 1000.0,
            "total_current_assets": 800.0,
            "total_current_liabilities": 400.0,
            "cash_and_equivalents": 200.0,
            "short_term_investments": 100.0,
            "accounts_receivable": 150.0,
            "inventory": 100.0,
            "short_term_debt": 50.0,
            "long_term_debt": 450.0,
        },
    ),
]
CF = [st("cashflow", "2024-12-31", {"operating_cash_flow": 350.0, "capex": -100.0})]


def ratios(market=None, provider=None, period="annual", limit=2, inc=INC, bs=BS, cf=CF):
    dates, cells, warns = calc.compute_ratios(list(inc), list(bs), list(cf), period, market, provider, limit)
    return dates, cells, warns


def test_sdiv_guards_missing_and_zero_denominators():
    assert (
        calc.sdiv(1, 0) is None and calc.sdiv(None, 2) is None and calc.sdiv(2, None) is None and calc.sdiv(0, 4) == 0
    )


def test_core_ratios_hand_checked():
    _, c, _ = ratios()
    v = lambda k: c[k][0].value  # noqa: E731
    assert (
        v("gross_margin") == 500 / 1200
        and v("operating_margin") == 0.25
        and round(v("net_margin"), 6) == round(224 / 1200, 6)
    )
    assert v("roa") == 224 / 2000 and v("roe") == 0.224
    assert v("current_ratio") == 2.0 and v("quick_ratio") == (200 + 100 + 150) / 400 and v("cash_ratio") == 0.75
    assert v("debt_to_equity") == 0.5 and v("debt_to_assets") == 0.25  # debt = 50 + 450
    assert v("asset_turnover") == 0.6 and v("receivables_turnover") == 8.0
    assert v("inventory_turnover") == 7.0
    assert c["gross_margin"][0].kind == "calculated"


def test_inventory_turnover_and_roic_and_coverage():
    _, c, _ = ratios()
    # tax rate 56/280 = 20%; NOPAT = 300*0.8 = 240; invested = 1000 + 500 - 300 = 1200
    assert round(c["roic"][0].value, 6) == 0.2
    # EBIT = pretax + interest = 300; coverage = 300/20
    assert c["interest_coverage"][0].value == 15.0
    # EBITDA = 300 + 50 (calculated, disclosed); net debt = 500 - 300 = 200
    nd = c["net_debt_to_ebitda"][0]
    assert round(nd.value, 6) == round(200 / 350, 6) and "EBITDA not reported" in nd.note


def test_missing_inputs_give_unavailable_never_zero():
    _, c, _ = ratios(inc=[st("income", "2024-12-31", {"net_income": 10.0})], bs=[], cf=[])
    assert all(
        c[k][0].value is None and c[k][0].kind == "unavailable"
        for k in ("gross_margin", "roe", "current_ratio", "debt_to_equity")
    )
    # zero denominators
    _, c, _ = ratios(inc=[st("income", "2024-12-31", {"total_revenue": 0.0, "gross_profit": 5.0})])
    assert c["gross_margin"][0].value is None


def test_debt_components_missing_are_disclosed_not_assumed_zero():
    bs = [st("balance", "2024-12-31", {"total_equity": 100.0, "long_term_debt": 50.0})]
    _, c, _ = ratios(bs=bs)
    cell = c["debt_to_equity"][0]
    assert cell.value == 0.5 and "short-term debt" in cell.note
    assert calc.total_debt({"total_equity": 1.0}) == (None, None)


def test_market_valuation_latest_only_with_methodology_inputs():
    m = calc.Market(price=22.4, market_cap=4480.0, currency="USD", source="Yahoo Finance")
    _, c, _ = ratios(market=m)
    assert (
        round(c["pe"][0].value, 6) == 10.0
        and c["pb"][0].value == 4.48
        and round(c["ps"][0].value, 6) == round(4480 / 1200, 6)
    )
    ev = 4480 + 500 - 300
    assert c["ev"][0].value == ev and round(c["ev_ebitda"][0].value, 6) == round(ev / 350, 6)
    assert c["fcf_yield"][0].value == 250 / 4480
    assert c["pe"][1].value is None and "latest" in c["pe"][1].note  # no historical prices


def test_market_valuation_refuses_currency_mismatch_and_negative_earnings():
    _, c, _ = ratios(market=calc.Market(22.4, 4480.0, "TWD", "Yahoo Finance"))
    assert c["pe"][0].value is None and "not converted" in c["pe"][0].note
    loss = [st("income", "2024-12-31", {"total_revenue": 100.0, "eps_diluted": -1.0, "net_income": -10.0})]
    _, c, _ = ratios(market=calc.Market(5.0, 500.0, "USD", "Y"), inc=loss, bs=BS, cf=CF)
    assert c["pe"][0].value is None and "not positive" in c["pe"][0].note


def test_quarterly_ttm_needs_four_consecutive_quarters():
    qs = [
        st("income", d, {"total_revenue": 100.0, "eps_diluted": 1.0, "ebitda": 30.0}, period="quarterly")
        for d in ("2024-12-31", "2024-09-30", "2024-06-30", "2024-03-31")
    ]
    bs = [
        st(
            "balance",
            "2024-12-31",
            {"total_equity": 100.0, "short_term_debt": 10.0, "cash_and_equivalents": 5.0},
            period="quarterly",
        )
    ]
    m = calc.Market(20.0, 1000.0, "USD", "Y")
    _, c, _ = ratios(market=m, period="quarterly", inc=qs, bs=bs, cf=[], limit=1)
    assert c["pe"][0].value == 5.0 and c["ps"][0].value == 1000 / 400  # TTM eps = 4, TTM revenue = 400
    _, c, _ = ratios(market=m, period="quarterly", inc=qs[:3], bs=bs, cf=[], limit=1)
    assert c["pe"][0].value is None  # only 3 quarters: no trailing figure invented


def test_provider_ratios_fill_gaps_and_are_labelled_reported():
    p = [ProviderRatios(date(2024, 12, 31), {"roic": 0.31, "current_ratio": 9.9, "pe": 28.0}, "fmp")]
    _, c, _ = ratios(provider=p)
    assert (
        c["current_ratio"][0].value == 2.0 and c["current_ratio"][0].provider_value == 9.9
    )  # ours kept, theirs shown for cross-check
    assert c["pe"][0].kind == "reported" and c["pe"][0].value == 28.0 and "fmp" in c["pe"][0].note


def test_mixed_currency_statements_are_not_combined():
    bs = [st("balance", "2024-12-31", {"total_assets": 100.0, "total_equity": 50.0}, cur="EUR")]
    _, c, w = ratios(bs=bs)
    assert all(cell.value is None for cell in c["roe"]) and any("currenc" in x for x in w)


def test_derived_rows_growth_uses_same_period_prior_year_only():
    rows = {r.key: r for r in calc.derived_rows("income", INC)}
    assert rows["revenue_growth"].values == [0.2, None]  # oldest period has no prior year
    assert rows["operating_margin"].values[0] == 0.25
    gap = [INC[0], st("income", "2021-12-31", {"total_revenue": 500.0})]  # 3 years back is not "prior year"
    assert calc.derived_rows("income", gap)[0].values[0] is None
    op = [st("income", "2024-12-31", {"operating_revenue": 120.0, "net_income": 12.0})]
    r = {x.key: x for x in calc.derived_rows("income", op)}["net_margin"]
    assert r.values == [0.1] and "Operating Revenue" in r.notes[0]


def test_balance_and_cashflow_derived_and_accounting_check():
    rows = {r.key: r for r in calc.derived_rows("balance", BS)}
    assert (
        rows["working_capital"].values == [400.0]
        and rows["net_debt"].values == [200.0]
        and rows["book_value"].values == [1000.0]
    )
    assert calc.derived_rows("cashflow", CF)[0].values == [250.0]
    assert calc.derived_rows("cashflow", [st("cashflow", "2024-12-31", {"operating_cash_flow": 5.0})])[0].values == [
        None
    ]
    assert calc.balance_checks(BS)[0]["status"] == "ok"
    bad = [st("balance", "2024-12-31", {"total_assets": 2000.0, "total_liabilities": 500.0, "total_equity": 500.0})]
    chk = calc.balance_checks(bad)[0]
    assert chk["status"] == "mismatch" and chk["difference"] == 1000.0
    assert calc.balance_checks([st("balance", "2024-12-31", {"total_equity": 1.0})])[0]["status"] == "unavailable"
