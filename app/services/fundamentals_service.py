"""Fundamentals service: caching, DB persistence, growth & ratio calculations, accounting equation validation."""
import time
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.fundamentals import CompanyProfile, FinancialRatio, FinancialStatement
from app.schemas.fundamentals import (
    BalanceSheetPeriod,
    CashFlowPeriod,
    CompanyProfileResponse,
    FinancialRatioPeriod,
    FinancialRatiosResponse,
    FinancialStatementResponse,
    FinancialSummaryResponse,
    FxRateResponse,
    IncomeStatementPeriod,
    PeriodType,
    StatementType,
)
from app.services import market_service as ms
from app.services.events_cache import cache_get, cache_set
from app.services.fundamentals_provider import FundamentalsProvider, FundamentalsProviderError

provider = FundamentalsProvider()


def _growth(curr: float | None, prev: float | None) -> float | None:
    if curr is None or prev is None or prev == 0:
        return None
    return round((curr - prev) / abs(prev) * 100, 2)


def _div(a: float | None, b: float | None, *, pct: bool = False) -> float | None:
    if a is None or b is None or b == 0:
        return None
    val = (a / b) * (100 if pct else 1)
    return round(val, 2)


def _persist_profile(db: Session | None, p: dict) -> None:
    if db is None:
        return
    try:
        existing = db.execute(select(CompanyProfile).where(CompanyProfile.symbol == p["symbol"])).scalar_one_or_none()
        if existing is None:
            db.add(
                CompanyProfile(
                    instrument_id=p["symbol"],
                    symbol=p["symbol"],
                    company_name=p["companyName"][:255],
                    sector=p.get("sector"),
                    industry=p.get("industry"),
                    country=p.get("country"),
                    exchange=p.get("exchange"),
                    currency=p.get("currency"),
                    website=p.get("website"),
                    description=p.get("description"),
                    market_cap=p.get("marketCap"),
                    source=p["source"],
                )
            )
        else:
            existing.company_name = p["companyName"][:255]
            existing.sector = p.get("sector") or existing.sector
            existing.industry = p.get("industry") or existing.industry
            existing.country = p.get("country") or existing.country
            existing.exchange = p.get("exchange") or existing.exchange
            existing.currency = p.get("currency") or existing.currency
            existing.market_cap = p.get("marketCap") if p.get("marketCap") is not None else existing.market_cap
            existing.source = p["source"]
        db.commit()
    except (IntegrityError, SQLAlchemyError):
        db.rollback()


def _persist_statements(db: Session | None, symbol: str, stmt_type: str, period_type: str, rows: list[dict]) -> None:
    if db is None or not rows:
        return
    try:
        for r in rows:
            p_end = date.fromisoformat(r["periodEndDate"])
            exists = db.execute(
                select(FinancialStatement.id).where(
                    FinancialStatement.instrument_id == symbol,
                    FinancialStatement.statement_type == stmt_type,
                    FinancialStatement.period_type == period_type,
                    FinancialStatement.period_end_date == p_end,
                    FinancialStatement.source == r["source"],
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            db.add(
                FinancialStatement(
                    instrument_id=symbol,
                    statement_type=stmt_type,
                    period_type=period_type,
                    fiscal_year=r["fiscalYear"],
                    fiscal_period=r["fiscalPeriod"],
                    period_end_date=p_end,
                    currency=r.get("currency"),
                    financial_data=r,
                    source=r["source"],
                    fetched_at=datetime.fromtimestamp(r["fetchedAt"], tz=UTC).replace(tzinfo=None),
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
    except SQLAlchemyError:
        db.rollback()


def _persist_ratios(db: Session | None, symbol: str, period_type: str, rows: list[FinancialRatioPeriod]) -> None:
    if db is None or not rows:
        return
    try:
        for r in rows:
            p_end = date.fromisoformat(r.periodEndDate)
            exists = db.execute(
                select(FinancialRatio.id).where(
                    FinancialRatio.instrument_id == symbol,
                    FinancialRatio.period_type == period_type,
                    FinancialRatio.period_end_date == p_end,
                    FinancialRatio.source == r.source,
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            db.add(
                FinancialRatio(
                    instrument_id=symbol,
                    period_type=period_type,
                    fiscal_year=r.fiscalYear,
                    period_end_date=p_end,
                    ratio_data=r.model_dump(),
                    source=r.source,
                    fetched_at=datetime.fromtimestamp(r.fetchedAt, tz=UTC).replace(tzinfo=None),
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
    except SQLAlchemyError:
        db.rollback()


def get_profile(db: Session | None, symbol: str, *, refresh: bool = False) -> CompanyProfileResponse:
    sym = symbol.strip().upper()
    key = f"fund:prof:{sym}"
    cached = None if refresh else cache_get(key)
    if cached:
        return CompanyProfileResponse(**cached)
    prof = provider.fetch_profile(sym)
    cache_set(key, prof, ttl=get_settings().ttl_fundamentals_seconds)
    _persist_profile(db, prof)
    return CompanyProfileResponse(**prof)


def _enrich_income(rows: list[dict]) -> list[IncomeStatementPeriod]:
    ordered = sorted(rows, key=lambda x: x["periodEndDate"], reverse=True)
    out: list[IncomeStatementPeriod] = []
    for i, r in enumerate(ordered):
        prev = ordered[i + 1] if i + 1 < len(ordered) else {}
        out.append(
            IncomeStatementPeriod(
                **r,
                revenueGrowthPct=_growth(r.get("totalRevenue"), prev.get("totalRevenue")),
                grossProfitGrowthPct=_growth(r.get("grossProfit"), prev.get("grossProfit")),
                operatingIncomeGrowthPct=_growth(r.get("operatingIncome"), prev.get("operatingIncome")),
                netIncomeGrowthPct=_growth(r.get("netIncome"), prev.get("netIncome")),
                epsGrowthPct=_growth(r.get("dilutedEps"), prev.get("dilutedEps")),
            )
        )
    return out


def _enrich_balance(rows: list[dict]) -> list[BalanceSheetPeriod]:
    ordered = sorted(rows, key=lambda x: x["periodEndDate"], reverse=True)
    out: list[BalanceSheetPeriod] = []
    for r in ordered:
        ca = r.get("totalCurrentAssets")
        cl = r.get("totalCurrentLiabilities")
        ta = r.get("totalAssets")
        tl = r.get("totalLiabilities")
        eq = r.get("totalEquity")
        debt = r.get("totalDebt")
        cash = r.get("cashAndEquivalents")

        wc = (ca - cl) if (ca is not None and cl is not None) else None
        net_debt = (debt - cash) if (debt is not None and cash is not None) else None
        d_to_e = _div(debt, eq) if (eq is not None and eq > 0) else None
        curr_ratio = _div(ca, cl) if (cl is not None and cl > 0) else None
        eq_diff: float | None = None
        eq_valid: bool | None = None
        if ta is not None and tl is not None and eq is not None:
            eq_diff = round(ta - (tl + eq), 2)
            eq_valid = abs(eq_diff) <= max(1.0, abs(ta) * 0.005)

        out.append(
            BalanceSheetPeriod(
                **r,
                workingCapital=wc,
                netDebt=net_debt,
                bookValue=eq,
                debtToEquity=d_to_e,
                currentRatio=curr_ratio,
                accountingEquationValid=eq_valid,
                equationDiff=eq_diff,
            )
        )
    return out


def _enrich_cashflow(rows: list[dict]) -> list[CashFlowPeriod]:
    ordered = sorted(rows, key=lambda x: x["periodEndDate"], reverse=True)
    return [CashFlowPeriod(**r) for r in ordered]


def get_statement(
    db: Session | None,
    symbol: str,
    statement_type: StatementType,
    period_type: PeriodType = "annual",
    limit: int = 8,
    *,
    refresh: bool = False,
) -> FinancialStatementResponse:
    sym = symbol.strip().upper()
    key = f"fund:stmt:{sym}:{statement_type}:{period_type}:{limit}"
    cached = None if refresh else cache_get(key)
    if cached:
        rows = cached
    else:
        rows = provider.fetch_statement(sym, statement_type, period_type, limit=limit)
        if rows:
            cache_set(key, rows, ttl=get_settings().ttl_fundamentals_seconds)
            _persist_statements(db, sym, statement_type, period_type, rows)

    if statement_type == "income":
        periods = _enrich_income(rows)
    elif statement_type == "balance":
        periods = _enrich_balance(rows)
    else:
        periods = _enrich_cashflow(rows)

    try:
        prof = get_profile(db, sym)
        comp_name = prof.companyName
    except Exception:
        comp_name = sym

    currency = next((p.currency for p in periods if p.currency), None)
    src = periods[0].source if periods else "Yahoo Finance"
    fetched_at = max((p.fetchedAt for p in periods), default=int(time.time()))

    return FinancialStatementResponse(
        symbol=sym,
        companyName=comp_name,
        statementType=statement_type,
        periodType=period_type,
        currency=currency,
        periods=periods,
        source=src,
        fetchedAt=fetched_at,
        available=len(periods) > 0,
    )


def compute_ratios_from_statements(
    income: list[IncomeStatementPeriod],
    balance: list[BalanceSheetPeriod],
    cashflow: list[CashFlowPeriod],
    *,
    price: float | None = None,
    market_cap: float | None = None,
) -> list[FinancialRatioPeriod]:
    bal_by_date = {b.periodEndDate: b for b in balance}
    cf_by_date = {c.periodEndDate: c for c in cashflow}
    out: list[FinancialRatioPeriod] = []

    for i, inc in enumerate(income):
        b = bal_by_date.get(inc.periodEndDate)
        cf = cf_by_date.get(inc.periodEndDate)

        rev = inc.totalRevenue
        gp = inc.grossProfit
        op_inc = inc.operatingIncome
        ni = inc.netIncome
        ebitda = inc.ebitda
        ebit = inc.ebit or op_inc
        int_exp = abs(inc.interestExpense) if inc.interestExpense is not None else None
        cogs = inc.costOfRevenue

        ta = b.totalAssets if b else None
        tl = b.totalLiabilities if b else None
        ca = b.totalCurrentAssets if b else None
        cl = b.totalCurrentLiabilities if b else None
        inv = b.inventory if b else None
        ar = b.accountsReceivable if b else None
        cash = b.cashAndEquivalents if b else None
        eq = b.totalEquity if b else None
        debt = b.totalDebt if b else None
        net_debt = b.netDebt if b else None

        fcf = cf.freeCashFlow if cf else None
        shares = inc.dilutedShares or inc.basicShares

        quick_num = (ca - (inv or 0.0)) if ca is not None else None
        invested_cap = (eq + debt - (cash or 0.0)) if (eq is not None and debt is not None) else None

        bvps = _div(eq, shares) if shares else None
        pe = _div(price, inc.dilutedEps) if (i == 0 and price is not None and inc.dilutedEps and inc.dilutedEps > 0) else None
        pb = _div(market_cap, eq) if (i == 0 and market_cap is not None and eq and eq > 0) else None
        ps = _div(market_cap, rev) if (i == 0 and market_cap is not None and rev and rev > 0) else None
        ev = (market_cap + net_debt) if (i == 0 and market_cap is not None and net_debt is not None) else None
        ev_ebitda = _div(ev, ebitda) if (ev is not None and ebitda and ebitda > 0) else None
        fcf_yield = _div(fcf, market_cap, pct=True) if (i == 0 and fcf is not None and market_cap and market_cap > 0) else None

        out.append(
            FinancialRatioPeriod(
                periodEndDate=inc.periodEndDate,
                fiscalYear=inc.fiscalYear,
                fiscalPeriod=inc.fiscalPeriod,
                currency=inc.currency,
                source="Calculated",
                fetchedAt=inc.fetchedAt,
                grossMargin=_div(gp, rev, pct=True),
                operatingMargin=_div(op_inc, rev, pct=True),
                netMargin=_div(ni, rev, pct=True),
                roa=_div(ni, ta, pct=True),
                roe=_div(ni, eq, pct=True) if (eq and eq > 0) else None,
                roic=_div(op_inc, invested_cap, pct=True) if (invested_cap and invested_cap > 0) else None,
                currentRatio=_div(ca, cl) if (cl and cl > 0) else None,
                quickRatio=_div(quick_num, cl) if (cl and cl > 0) else None,
                cashRatio=_div(cash, cl) if (cl and cl > 0) else None,
                debtToEquity=_div(debt, eq) if (eq and eq > 0) else None,
                debtToAssets=_div(tl, ta) if (ta and ta > 0) else None,
                netDebtToEbitda=_div(net_debt, ebitda) if (ebitda and ebitda > 0) else None,
                interestCoverage=_div(ebit, int_exp) if (int_exp and int_exp > 0) else None,
                assetTurnover=_div(rev, ta) if (ta and ta > 0) else None,
                inventoryTurnover=_div(cogs, inv) if (inv and inv > 0) else None,
                receivablesTurnover=_div(rev, ar) if (ar and ar > 0) else None,
                eps=inc.dilutedEps or inc.basicEps,
                bookValuePerShare=bvps,
                peRatio=pe,
                pbRatio=pb,
                psRatio=ps,
                enterpriseValue=ev,
                evToEbitda=ev_ebitda,
                fcfYield=fcf_yield,
            )
        )
    return out


def get_ratios(
    db: Session | None,
    symbol: str,
    period_type: PeriodType = "annual",
    limit: int = 8,
    *,
    refresh: bool = False,
) -> FinancialRatiosResponse:
    sym = symbol.strip().upper()
    inc = get_statement(db, sym, "income", period_type, limit, refresh=refresh)
    bal = get_statement(db, sym, "balance", period_type, limit, refresh=refresh)
    cf = get_statement(db, sym, "cashflow", period_type, limit, refresh=refresh)

    price: float | None = None
    mcap: float | None = None
    try:
        q = ms.provider.get_batch_quotes([sym]).get(sym) or {}
        price = q.get("price")
        mcap = q.get("marketCap")
    except Exception:
        pass

    ratios = compute_ratios_from_statements(
        inc.periods,  # type: ignore[arg-type]
        bal.periods,  # type: ignore[arg-type]
        cf.periods,  # type: ignore[arg-type]
        price=price,
        market_cap=mcap,
    )
    _persist_ratios(db, sym, period_type, ratios)

    return FinancialRatiosResponse(
        symbol=sym,
        companyName=inc.companyName,
        periodType=period_type,
        currency=inc.currency,
        periods=ratios,
        source=inc.source,
        fetchedAt=inc.fetchedAt,
        available=len(ratios) > 0,
    )


def get_summary(
    db: Session | None,
    symbol: str,
    period_type: PeriodType = "annual",
    limit: int = 5,
    *,
    refresh: bool = False,
) -> FinancialSummaryResponse:
    sym = symbol.strip().upper()
    prof = get_profile(db, sym, refresh=refresh)
    inc = get_statement(db, sym, "income", period_type, limit, refresh=refresh)
    bal = get_statement(db, sym, "balance", period_type, limit, refresh=refresh)
    cf = get_statement(db, sym, "cashflow", period_type, limit, refresh=refresh)
    ratios = compute_ratios_from_statements(
        inc.periods,  # type: ignore[arg-type]
        bal.periods,  # type: ignore[arg-type]
        cf.periods,  # type: ignore[arg-type]
        price=prof.price,
        market_cap=prof.marketCap,
    )
    return FinancialSummaryResponse(
        profile=prof,
        periodType=period_type,
        income=inc.periods,  # type: ignore[arg-type]
        balance=bal.periods,  # type: ignore[arg-type]
        cashflow=cf.periods,  # type: ignore[arg-type]
        ratios=ratios,
        source=prof.source,
        fetchedAt=inc.fetchedAt,
    )


def _fx_price(quotes: dict[str, dict], pair: str) -> float | None:
    q = quotes.get(pair) or {}
    p = q.get("price")
    return float(p) if isinstance(p, (int, float)) and p > 0 else None


def get_fx_rate(from_currency: str, to_currency: str) -> FxRateResponse:
    src = from_currency.strip().upper()
    dst = to_currency.strip().upper()
    if len(src) != 3 or len(dst) != 3 or not src.isalpha() or not dst.isalpha():
        raise FundamentalsProviderError("Invalid currency code")
    if src == dst:
        return FxRateResponse(fromCurrency=src, toCurrency=dst, rate=1.0, source="Identity", fetchedAt=int(time.time()))

    ck = f"fundamentals:fx:{src}:{dst}"
    cached = cache_get(ck)
    if cached:
        return FxRateResponse.model_validate(cached)

    rate: float | None = None
    quotes = ms.provider.get_batch_quotes([f"{src}{dst}=X", f"{dst}{src}=X"])
    direct = _fx_price(quotes, f"{src}{dst}=X")
    if direct is not None:
        rate = direct
    else:
        inv = _fx_price(quotes, f"{dst}{src}=X")
        if inv is not None:
            rate = 1.0 / inv

    if rate is None and src != "USD" and dst != "USD":
        cross_q = ms.provider.get_batch_quotes([f"{src}USD=X", f"USD{src}=X", f"USD{dst}=X", f"{dst}USD=X"])
        to_usd = _fx_price(cross_q, f"{src}USD=X")
        if to_usd is None:
            usd_src = _fx_price(cross_q, f"USD{src}=X")
            to_usd = (1.0 / usd_src) if usd_src else None
        from_usd = _fx_price(cross_q, f"USD{dst}=X")
        if from_usd is None:
            dst_usd = _fx_price(cross_q, f"{dst}USD=X")
            from_usd = (1.0 / dst_usd) if dst_usd else None
        if to_usd is not None and from_usd is not None:
            rate = to_usd * from_usd

    if rate is None:
        raise FundamentalsProviderError(f"FX rate unavailable for {src}/{dst}")

    res = FxRateResponse(
        fromCurrency=src,
        toCurrency=dst,
        rate=round(rate, 8),
        source="Yahoo Finance",
        fetchedAt=int(time.time()),
    )
    cache_set(ck, res.model_dump(), 900)
    return res
