"""Derived statement rows and financial ratios, computed from normalised statements.

Rules: a value is calculated only when every required input is reported for the same period and currency;
zero/missing denominators give None; nothing is assumed to be zero. Quarterly ratios are per-quarter (not
annualised); market-dependent valuation uses trailing-four-quarter figures and is latest-period only.
"""

from dataclasses import dataclass, field
from datetime import date

from app.fundamentals.types import NormalizedStatement, ProviderRatios

Values = dict[str, float | None]


def sdiv(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _v(vals: Values | None, key: str) -> float | None:
    return None if vals is None else vals.get(key)


# ---------------------------------------------------------------- building blocks


def revenue(inc: Values | None) -> tuple[float | None, str | None]:
    """Total Revenue, else Operating Revenue (disclosed in the note) when the provider omits the total."""
    if (t := _v(inc, "total_revenue")) is not None:
        return t, None
    if (o := _v(inc, "operating_revenue")) is not None:
        return o, "Operating Revenue used (Total Revenue not reported)"
    return None, None


def total_debt(bs: Values | None) -> tuple[float | None, str | None]:
    parts = {
        "short_term_debt": "short-term debt",
        "current_portion_ltd": "current portion of LTD",
        "long_term_debt": "long-term debt",
    }
    have = [k for k in parts if _v(bs, k) is not None]
    if not have:
        return None, None
    missing = [parts[k] for k in parts if k not in have]
    note = f"Excludes unreported: {', '.join(missing)}" if missing else None
    return sum(_v(bs, k) for k in have), note  # type: ignore[misc]


def cash_like(bs: Values | None) -> tuple[float | None, str | None]:
    cash = _v(bs, "cash_and_equivalents")
    if cash is None:
        return None, None
    sti = _v(bs, "short_term_investments")
    return cash + (sti or 0.0), (None if sti is not None else "Short-term investments not reported")


def free_cash_flow(cf: Values | None) -> float | None:
    ocf, capex = _v(cf, "operating_cash_flow"), _v(cf, "capex")
    return None if ocf is None or capex is None else ocf - abs(capex)


def ebitda(inc: Values | None, cf: Values | None) -> tuple[float | None, str | None]:
    if (e := _v(inc, "ebitda")) is not None:
        return e, None
    oi = _v(inc, "operating_income")
    da = _v(inc, "depreciation_amortization")
    if da is None:
        da = _v(cf, "depreciation_amortization")
    if oi is not None and da is not None:
        return oi + da, "Operating income + D&A (EBITDA not reported)"
    return None, None


def prior_year_index(stmts: list[NormalizedStatement], i: int) -> int | None:
    """Index of the period ~one year before stmts[i] (newest-first list); never substitutes a different gap."""
    for j in range(i + 1, len(stmts)):
        gap = (stmts[i].period_end_date - stmts[j].period_end_date).days
        if 335 <= gap <= 395:
            return j
        if gap > 395:
            return None
    return None


def ttm_indices(stmts: list[NormalizedStatement], i: int) -> list[int] | None:
    """Four consecutive quarters ending at i (each ~one quarter apart), else None."""
    idx = [i]
    for j in range(i + 1, len(stmts)):
        if len(idx) == 4:
            break
        gap = (stmts[idx[-1]].period_end_date - stmts[j].period_end_date).days
        if not 75 <= gap <= 110:
            return None
        idx.append(j)
    return idx if len(idx) == 4 else None


def currencies_consistent(stmts: list[NormalizedStatement]) -> bool:
    return len({s.currency for s in stmts}) <= 1


# ---------------------------------------------------------------- derived statement rows


@dataclass
class DerivedRow:
    key: str
    label: str
    section: str
    fmt: str
    methodology: str
    values: list[float | None]
    notes: list[str | None] = field(default_factory=list)


def derived_rows(
    statement: str, stmts: list[NormalizedStatement], cashflow_by_date: dict[date, Values] | None = None
) -> list[DerivedRow]:
    n = len(stmts)
    vals = [s.values for s in stmts]
    out: list[DerivedRow] = []

    def row(key, label, fmt, how, fn, section="Derived Metrics"):
        cells, notes = [], []
        for i in range(n):
            r = fn(i)
            v, note = r if isinstance(r, tuple) else (r, None)
            cells.append(v)
            notes.append(note)
        out.append(DerivedRow(key, label, section, fmt, how, cells, notes))

    if statement == "income":

        def growth(i):
            j = prior_year_index(stmts, i)
            if j is None:
                return None, None
            cur, note = revenue(vals[i])
            prev, _ = revenue(vals[j])
            g = sdiv(None if cur is None or prev is None else cur - prev, abs(prev) if prev else None)
            return g, note

        def margin(num_key):
            def f(i):
                rev, note = revenue(vals[i])
                return sdiv(vals[i].get(num_key), rev), note

            return f

        row(
            "revenue_growth",
            "Revenue Growth (YoY)",
            "percent",
            "(Revenue − Revenue one year earlier) / |Revenue one year earlier|; only against the period ~12 months before.",
            growth,
        )
        row("gross_margin", "Gross Profit Margin", "percent", "Gross Profit / Revenue", margin("gross_profit"))
        row("operating_margin", "Operating Margin", "percent", "Operating Income / Revenue", margin("operating_income"))
        row("net_margin", "Net Profit Margin", "percent", "Net Income / Revenue", margin("net_income"))
    elif statement == "balance":

        def wc(i):
            a, b = vals[i].get("total_current_assets"), vals[i].get("total_current_liabilities")
            return None if a is None or b is None else a - b

        def net_debt(i):
            d, dn = total_debt(vals[i])
            c, cn = cash_like(vals[i])
            if d is None or c is None:
                return None, None
            return d - c, "; ".join(x for x in (dn, cn) if x) or None

        row("working_capital", "Working Capital", "currency", "Total Current Assets − Total Current Liabilities", wc)
        row(
            "net_debt",
            "Net Debt",
            "currency",
            "(Short-term debt + current portion of LTD + long-term debt) − (cash & equivalents + short-term investments)",
            net_debt,
        )
        row("book_value", "Book Value", "currency", "Total Shareholders' Equity", lambda i: vals[i].get("total_equity"))
    elif statement == "cashflow":
        row(
            "free_cash_flow",
            "Free Cash Flow",
            "currency",
            "Net Cash from Operating Activities − |Capital Expenditures|; calculated only when both are reported.",
            lambda i: free_cash_flow(vals[i]),
        )
    return out


def balance_checks(stmts: list[NormalizedStatement]) -> list[dict]:
    """Accounting equation per period: Assets = Liabilities + Equity."""
    out = []
    for s in stmts:
        v = s.values
        a, tle, tl, te = (
            v.get("total_assets"),
            v.get("total_liabilities_and_equity"),
            v.get("total_liabilities"),
            v.get("total_equity"),
        )
        if a is None:
            out.append({"status": "unavailable", "difference": None, "detail": "Total assets not reported"})
        elif tle is not None:
            d = a - tle
            ok = abs(d) <= abs(a) * 0.001
            out.append(
                {
                    "status": "ok" if ok else "mismatch",
                    "difference": d,
                    "detail": "Assets vs reported Total Liabilities & Equity",
                }
            )
        elif tl is not None and te is not None:
            d = a - (tl + te)
            ok = abs(d) <= abs(a) * 0.01
            out.append(
                {
                    "status": "ok" if ok else "mismatch",
                    "difference": d,
                    "detail": "Assets vs Liabilities + Equity (1% tolerance; minority interest may explain gaps)",
                }
            )
        else:
            out.append({"status": "unavailable", "difference": None, "detail": "Liabilities or equity not reported"})
    return out


# ---------------------------------------------------------------- ratios


@dataclass
class RatioDef:
    key: str
    label: str
    group: str
    fmt: str  # percent | ratio | multiple | currency | per_share
    description: str
    methodology: str
    market: bool = False


RATIO_DEFS: list[RatioDef] = [
    RatioDef(
        "gross_margin",
        "Gross Profit Margin",
        "Profitability",
        "percent",
        "Share of revenue left after the direct cost of sales.",
        "Gross Profit / Revenue",
    ),
    RatioDef(
        "operating_margin",
        "Operating Profit Margin",
        "Profitability",
        "percent",
        "Profit from operations per unit of revenue, before interest and tax.",
        "Operating Income / Revenue",
    ),
    RatioDef(
        "net_margin",
        "Net Profit Margin",
        "Profitability",
        "percent",
        "Share of revenue that ends up as net profit.",
        "Net Income / Revenue",
    ),
    RatioDef(
        "roa",
        "Return on Assets (ROA)",
        "Profitability",
        "percent",
        "How efficiently total assets generate profit.",
        "Net Income / Total Assets (period-end; quarterly not annualised)",
    ),
    RatioDef(
        "roe",
        "Return on Equity (ROE)",
        "Profitability",
        "percent",
        "Profit earned on shareholders' capital.",
        "Net Income / Total Shareholders' Equity (period-end; quarterly not annualised)",
    ),
    RatioDef(
        "roic",
        "Return on Invested Capital (ROIC)",
        "Profitability",
        "percent",
        "Return on all capital invested in operations.",
        "Operating Income × (1 − tax rate) / (Equity + Total Debt − Cash & ST Investments). "
        "Tax rate = Income Tax / Pre-tax Income, only when 0–100%.",
    ),
    RatioDef(
        "current_ratio",
        "Current Ratio",
        "Liquidity",
        "ratio",
        "Ability to cover short-term obligations with short-term assets.",
        "Total Current Assets / Total Current Liabilities",
    ),
    RatioDef(
        "quick_ratio",
        "Quick Ratio",
        "Liquidity",
        "ratio",
        "Liquidity excluding inventory.",
        "(Cash + Short-Term Investments + Accounts Receivable) / Total Current Liabilities",
    ),
    RatioDef(
        "cash_ratio",
        "Cash Ratio",
        "Liquidity",
        "ratio",
        "Most conservative liquidity test.",
        "(Cash + Short-Term Investments) / Total Current Liabilities",
    ),
    RatioDef(
        "debt_to_equity",
        "Debt-to-Equity",
        "Leverage",
        "ratio",
        "Debt funding relative to shareholders' funding.",
        "Total Debt / Total Shareholders' Equity (Total Debt = short-term + current LTD + long-term debt)",
    ),
    RatioDef(
        "debt_to_assets",
        "Debt-to-Assets",
        "Leverage",
        "ratio",
        "Share of assets financed by debt.",
        "Total Debt / Total Assets",
    ),
    RatioDef(
        "net_debt_to_ebitda",
        "Net Debt to EBITDA",
        "Leverage",
        "multiple",
        "Years of EBITDA needed to repay net debt.",
        "(Total Debt − Cash & ST Investments) / EBITDA (annual; quarterly view uses trailing four quarters). "
        "EBITDA = reported, else Operating Income + D&A.",
    ),
    RatioDef(
        "interest_coverage",
        "Interest Coverage",
        "Leverage",
        "multiple",
        "How many times earnings cover interest expense.",
        "EBIT / |Interest Expense|; EBIT = reported, else Pre-tax Income + Interest Expense",
    ),
    RatioDef(
        "asset_turnover",
        "Asset Turnover",
        "Efficiency",
        "ratio",
        "Revenue generated per unit of assets.",
        "Revenue / Total Assets (period-end; quarterly not annualised)",
    ),
    RatioDef(
        "inventory_turnover",
        "Inventory Turnover",
        "Efficiency",
        "ratio",
        "How many times inventory is sold and replaced.",
        "Cost of Revenue / Inventory (period-end)",
    ),
    RatioDef(
        "receivables_turnover",
        "Receivables Turnover",
        "Efficiency",
        "ratio",
        "How quickly receivables are collected.",
        "Revenue / Accounts Receivable (period-end)",
    ),
    RatioDef(
        "eps",
        "Earnings Per Share (EPS)",
        "Valuation",
        "per_share",
        "Net profit per share.",
        "Reported diluted EPS (basic EPS if diluted is not reported)",
    ),
    RatioDef(
        "bvps",
        "Book Value Per Share",
        "Valuation",
        "per_share",
        "Accounting equity per share.",
        "Total Shareholders' Equity / Weighted Avg Shares Outstanding (proxy for period-end shares)",
    ),
    RatioDef(
        "pe",
        "Price-to-Earnings (P/E)",
        "Valuation",
        "multiple",
        "Price paid per unit of earnings.",
        "Current price / diluted EPS (latest fiscal year, or trailing four quarters). Not shown for non-positive EPS.",
        True,
    ),
    RatioDef(
        "pb",
        "Price-to-Book (P/B)",
        "Valuation",
        "multiple",
        "Market value relative to accounting equity.",
        "Market cap / Total Shareholders' Equity (latest period). Not shown for non-positive equity.",
        True,
    ),
    RatioDef(
        "ps",
        "Price-to-Sales (P/S)",
        "Valuation",
        "multiple",
        "Market value per unit of revenue.",
        "Market cap / Revenue (latest fiscal year, or trailing four quarters)",
        True,
    ),
    RatioDef(
        "ev",
        "Enterprise Value",
        "Valuation",
        "currency",
        "Value of the whole business, debt included.",
        "Market cap + Total Debt − Cash & ST Investments",
        True,
    ),
    RatioDef(
        "ev_ebitda",
        "EV / EBITDA",
        "Valuation",
        "multiple",
        "Enterprise value per unit of operating cash earnings.",
        "Enterprise Value / EBITDA (latest fiscal year, or trailing four quarters)",
        True,
    ),
    RatioDef(
        "fcf_yield",
        "Free Cash Flow Yield",
        "Valuation",
        "percent",
        "Free cash flow generated per unit of market value.",
        "Free Cash Flow / Market cap (latest fiscal year, or trailing four quarters)",
        True,
    ),
]


@dataclass
class Cell:
    value: float | None = None
    kind: str = "unavailable"  # calculated | reported | unavailable
    note: str | None = None
    provider_value: float | None = None


@dataclass
class Market:
    price: float | None
    market_cap: float | None
    currency: str | None
    source: str
    as_of: str | None = None


def _calc(value, note=None) -> Cell:
    return Cell(value, "calculated", note) if value is not None else Cell()


def compute_ratios(
    income: list[NormalizedStatement],
    balance: list[NormalizedStatement],
    cashflow: list[NormalizedStatement],
    period: str,
    market: Market | None,
    provider: list[ProviderRatios] | None,
    limit: int,
) -> tuple[list[date], dict[str, list[Cell]], list[str]]:
    """Returns (period end dates newest-first, ratio key -> cells aligned to dates, warnings)."""
    warnings: list[str] = []
    for name, lst in (("income", income), ("balance", balance), ("cash flow", cashflow)):
        if not currencies_consistent(lst):
            warnings.append(f"{name} statements mix reporting currencies; ratios were not calculated for them")
            lst.clear()
    dates = sorted({s.period_end_date for s in income + balance + cashflow}, reverse=True)[:limit]
    inc_by = {s.period_end_date: s for s in income}
    bs_by = {s.period_end_date: s for s in balance}
    cf_by = {s.period_end_date: s for s in cashflow}
    cur = {s.currency for s in income + balance + cashflow}
    if len(cur) > 1:
        warnings.append("Statements use different reporting currencies; cross-statement ratios were not calculated")
        return dates, {d.key: [Cell() for _ in dates] for d in RATIO_DEFS}, warnings
    prov = {p.period_end_date: p for p in (provider or [])}
    inc_idx = {s.period_end_date: i for i, s in enumerate(income)}
    cf_idx = {s.period_end_date: i for i, s in enumerate(cashflow)}

    def ttm(stmts, idx, d, fn):
        """Sum fn(values) over the four quarters ending at d; None unless all four are present."""
        i = idx.get(d)
        if i is None:
            return None
        ids = ttm_indices(stmts, i)
        if ids is None:
            return None
        parts = [fn(stmts[j].values) for j in ids]
        return None if any(p is None for p in parts) else sum(parts)

    cells: dict[str, list[Cell]] = {d.key: [] for d in RATIO_DEFS}
    for n, d in enumerate(dates):
        inc = inc_by[d].values if d in inc_by else None
        bs = bs_by[d].values if d in bs_by else None
        cf = cf_by[d].values if d in cf_by else None
        out: dict[str, Cell] = {}
        rev, rnote = revenue(inc)
        debt, dnote = total_debt(bs)
        cash, cnote = cash_like(bs)
        equity = _v(bs, "total_equity")
        assets = _v(bs, "total_assets")
        cl = _v(bs, "total_current_liabilities")

        out["gross_margin"] = _calc(sdiv(_v(inc, "gross_profit"), rev), rnote)
        out["operating_margin"] = _calc(sdiv(_v(inc, "operating_income"), rev), rnote)
        out["net_margin"] = _calc(sdiv(_v(inc, "net_income"), rev), rnote)
        out["roa"] = _calc(sdiv(_v(inc, "net_income"), assets))
        out["roe"] = _calc(sdiv(_v(inc, "net_income"), equity))
        tax, pretax, oi = _v(inc, "income_tax_expense"), _v(inc, "income_before_tax"), _v(inc, "operating_income")
        rate = sdiv(tax, pretax)
        if rate is not None and 0 <= rate <= 1 and oi is not None and None not in (equity, debt, cash):
            ic = equity + debt - cash  # type: ignore[operator]
            out["roic"] = _calc(sdiv(oi * (1 - rate), ic if ic > 0 else None), dnote)
        out["current_ratio"] = _calc(sdiv(_v(bs, "total_current_assets"), cl))
        ar, sti = _v(bs, "accounts_receivable"), _v(bs, "short_term_investments")
        cash_only = _v(bs, "cash_and_equivalents")
        if None not in (cash_only, sti, ar):
            out["quick_ratio"] = _calc(sdiv(cash_only + sti + ar, cl))  # type: ignore[operator]
        out["cash_ratio"] = _calc(sdiv(cash, cl), cnote)
        out["debt_to_equity"] = _calc(sdiv(debt, equity), dnote)
        out["debt_to_assets"] = _calc(sdiv(debt, assets), dnote)

        # EBITDA / EBIT
        if period == "annual":
            e, enote = ebitda(inc, cf)
        else:
            i = inc_idx.get(d)
            ids = ttm_indices(income, i) if i is not None else None
            parts = (
                [
                    ebitda(
                        income[j].values,
                        cf_by[income[j].period_end_date].values if income[j].period_end_date in cf_by else None,
                    )
                    for j in ids
                ]
                if ids
                else []
            )
            e = sum(p[0] for p in parts) if parts and all(p[0] is not None for p in parts) else None
            enote = "Trailing four quarters" if e is not None else None
        if debt is not None and cash is not None and e is not None and e > 0:
            out["net_debt_to_ebitda"] = _calc(
                (debt - cash) / e, "; ".join(x for x in (dnote, cnote, enote) if x) or None
            )
        interest = _v(inc, "interest_expense")
        ebit = _v(inc, "ebit")
        if ebit is None and pretax is not None and interest is not None:
            ebit = pretax + abs(interest)
        out["interest_coverage"] = _calc(sdiv(ebit, abs(interest) if interest else None))
        out["asset_turnover"] = _calc(sdiv(rev, assets), rnote)
        out["inventory_turnover"] = _calc(sdiv(_v(inc, "cost_of_revenue"), _v(bs, "inventory")))
        out["receivables_turnover"] = _calc(sdiv(rev, ar), rnote)

        eps = _v(inc, "eps_diluted")
        eps_note = None
        if eps is None and (eps := _v(inc, "eps_basic")) is not None:
            eps_note = "Basic EPS (diluted not reported)"
        out["eps"] = _calc(eps, eps_note)
        sh = _v(inc, "shares_basic")
        sh_note = None
        if sh is None and (sh := _v(inc, "shares_diluted")) is not None:
            sh_note = "Diluted share count used"
        out["bvps"] = _calc(sdiv(equity, sh), sh_note)

        # Market-dependent: only the latest period, and only when price and statements share a currency.
        if n == 0 and market is not None:
            stmt_cur = next(iter(cur), None)
            if market.currency and stmt_cur and market.currency != stmt_cur:
                msg = f"Price currency {market.currency} differs from reporting currency {stmt_cur}; not converted"
                for k in ("pe", "pb", "ps", "ev", "ev_ebitda", "fcf_yield"):
                    out[k] = Cell(note=msg)
            else:
                annual = period == "annual"
                eps_ttm = eps if annual else ttm(income, inc_idx, d, lambda v: v.get("eps_diluted"))
                rev_ttm = rev if annual else ttm(income, inc_idx, d, lambda v: revenue(v)[0])
                fcf_ttm = free_cash_flow(cf) if annual else ttm(cashflow, cf_idx, d, free_cash_flow)
                basis = "Latest fiscal year" if annual else "Trailing four quarters"
                if market.price is not None and eps_ttm is not None:
                    out["pe"] = (
                        _calc(market.price / eps_ttm, basis) if eps_ttm > 0 else Cell(note="Earnings are not positive")
                    )
                mc = market.market_cap
                if mc:
                    if equity is not None:
                        out["pb"] = (
                            _calc(mc / equity, "Latest period") if equity > 0 else Cell(note="Equity is not positive")
                        )
                    out["ps"] = _calc(sdiv(mc, rev_ttm), basis)
                    out["fcf_yield"] = _calc(sdiv(fcf_ttm, mc), basis)
                    if debt is not None and cash is not None:
                        ev = mc + debt - cash
                        out["ev"] = _calc(ev, "; ".join(x for x in (dnote, cnote) if x) or None)
                        ebitda_ttm = e
                        if ebitda_ttm is not None and ebitda_ttm > 0:
                            out["ev_ebitda"] = _calc(ev / ebitda_ttm, basis)
        elif n > 0:
            for k in ("pe", "pb", "ps", "ev", "ev_ebitda", "fcf_yield"):
                out[k] = Cell(note="Needs the price at that date; shown for the latest period only")

        # Provider-reported overlay: fills gaps, and is attached for cross-checking where we also calculated.
        p = prov.get(d)
        for key in cells:
            c = out.get(key) or Cell()
            pv = p.values.get(key) if p else None
            if pv is not None:
                if c.value is None:
                    c = Cell(pv, "reported", f"Reported by {p.source}")
                else:
                    c.provider_value = pv
            cells[key].append(c)
    return dates, cells, warnings
