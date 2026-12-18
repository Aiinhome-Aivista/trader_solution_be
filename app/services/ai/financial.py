"""Financial Statements intelligence: health digest and statement Q&A, grounded in the loaded FinancialSummaryResponse."""
import logging

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.llm.prompts import build
from app.models import User
from app.schemas.ai_insights import (
    Envelope,
    FinancialAnalysis,
    FinancialAnswer,
    FinancialAskRequest,
    FinancialRequest,
)
from app.schemas.fundamentals import FinancialSummaryResponse
from app.services import fundamentals_service as fs
from app.services.ai import runtime
from app.services.ai.adapters.financial_adapter import (
    evaluate_fin_analyze_output,
    prepare_fin_analyze_prompt,
)
from app.services.ai.common import age_warning, iso, prune, valid_symbol
from app.services.fundamentals_provider import FundamentalsProviderError

log = logging.getLogger("app.ai")

INCOME = ["totalRevenue", "costOfRevenue", "grossProfit", "totalOperatingExpenses", "operatingIncome", "ebitda", "ebit", "interestExpense",
          "netIncome", "dilutedEps", "revenueGrowthPct", "netIncomeGrowthPct", "operatingIncomeGrowthPct", "epsGrowthPct"]
BALANCE = ["cashAndEquivalents", "inventory", "totalAssets", "totalLiabilities", "totalEquity", "totalDebt", "netDebt", "debtToEquity",
           "currentRatio", "totalCurrentAssets", "totalCurrentLiabilities", "longTermDebt"]
CASH = ["operatingCashFlow", "capitalExpenditures", "freeCashFlow", "investingCashFlow", "financingCashFlow", "dividendsPaid",
        "stockRepurchased", "netChangeInCash"]
RATIOS = ["grossMargin", "operatingMargin", "netMargin", "roa", "roe", "roic", "currentRatio", "quickRatio", "debtToEquity",
          "netDebtToEbitda", "interestCoverage", "peRatio", "pbRatio", "psRatio", "evToEbitda", "fcfYield"]


def _pick(row, fields: list[str]) -> dict:
    d = row.model_dump()
    return prune({"period_end": d["periodEndDate"], "fiscal": f"{d['fiscalPeriod']} {d['fiscalYear']}", "currency": d.get("currency"),
                  **{f: d.get(f) for f in fields}})


def _derived(summary: FinancialSummaryResponse) -> list[dict]:
    """Ratios the model must not compute itself. Returned per period so it can cite them verbatim."""
    inc = {r.periodEndDate: r for r in summary.income}
    out = []
    for cf in summary.cashflow:
        i = inc.get(cf.periodEndDate)
        row = {"period_end": cf.periodEndDate}
        if cf.freeCashFlow is not None and i and i.netIncome:
            row["fcf_to_net_income_pct"] = round(cf.freeCashFlow / i.netIncome * 100, 1)
        if cf.freeCashFlow is not None and i and i.totalRevenue:
            row["fcf_margin_pct"] = round(cf.freeCashFlow / i.totalRevenue * 100, 1)
        if cf.operatingCashFlow is not None and i and i.netIncome:
            row["ocf_to_net_income_pct"] = round(cf.operatingCashFlow / i.netIncome * 100, 1)
        if len(row) > 1:
            out.append(row)
    return out


def load(db: Session, symbol: str, period: str, limit: int) -> FinancialSummaryResponse:
    sym = valid_symbol(symbol)
    try:
        return fs.get_summary(db, sym, period_type=period, limit=limit)  # type: ignore[arg-type]
    except FundamentalsProviderError:
        raise HTTPException(502, f"Financial data unavailable for {sym}") from None


def context(s: FinancialSummaryResponse) -> tuple[dict, list[str], str | None]:
    p = s.profile
    data = {
        "company": prune({"symbol": p.symbol, "name": p.companyName, "sector": p.sector, "industry": p.industry, "currency": p.currency,
                          "market_cap": p.marketCap, "price": p.price}),
        "period_type": s.periodType,
        "periods_available": len(s.income),
        "income_statement": [_pick(r, INCOME) for r in s.income],
        "balance_sheet": [_pick(r, BALANCE) for r in s.balance],
        "cash_flow": [_pick(r, CASH) for r in s.cashflow],
        "ratios": [_pick(r, RATIOS) for r in s.ratios],
        "derived_by_code": _derived(s),
        "units_note": "Statement amounts are in the stated currency, as reported by the data provider; ratios ending in Pct or margins are percentages.",
    }
    warns = []
    if len(s.income) < 3:
        warns.append(f"Only {len(s.income)} {s.periodType} period(s) available, so multi-year trends are limited.")
    if not s.income and not s.balance and not s.cashflow:
        raise HTTPException(404, "No financial statements are available for this symbol.")
    for name, rows in (("income statement", s.income), ("balance sheet", s.balance), ("cash flow", s.cashflow)):
        if not rows:
            warns.append(f"No {name} data is available.")
    if not s.ratios:
        warns.append("No ratio data is available.")
    if (w := age_warning(s.fetchedAt, 7 * 86400, "Financial data")):
        warns.append(w)
    return data, warns, iso(s.fetchedAt)


FIN_ANALYZE_TASK_PROMPT = """Assess financial health from the statements in data. Cover: revenue growth and multi-year trend; gross/operating/net margin
trends; leverage (debtToEquity, netDebtToEbitda, interestCoverage); free cash flow generation and conversion (use derived_by_code);
ROE and ROIC; earnings quality (compare net income with operating cash flow); strengths; risks/red flags.
Mention the fiscal period and currency when citing a figure. 'reported' states the facts with periods; 'interpretation' is your reading.
If fewer than 3 periods exist, say trends are limited. List data you wanted but did not have in missing_data.
overall_assessment must be one of: Strong, Moderately Strong, Mixed, Moderately Weak, Weak, Insufficient Data."""

FIN_ANALYZE_SCHEMA_HINT = """{"overall_assessment": "...", "summary": "2-3 sentences", "strengths": ["..."], "risks": ["..."],
 "metrics_analysis": [{"metric": "...", "reported": "...", "interpretation": "..."}], "missing_data": ["..."],
 "confidence": "High|Medium|Low"}"""

ANALYZE = build(FIN_ANALYZE_TASK_PROMPT, FIN_ANALYZE_SCHEMA_HINT)

ASK = build(
    """Answer the user's question about this company using ONLY the statements in data. Quote the figures (with fiscal period and
currency) that support the answer in supporting_figures. If the data cannot answer it (for example it asks about news, other
companies, forecasts or anything not in data), set answerable=false and explain what is missing in limitations; do not guess.
Do not answer with outside or assumed figures.""",
    """{"answer": "...", "supporting_figures": [{"label": "...", "value": "...", "period": "..."}], "limitations": ["..."],
 "answerable": true, "confidence": "High|Medium|Low"}""",
)


def analyze(
    db: Session,
    user: User,
    body: FinancialRequest,
    *,
    use_composer: bool = False,
) -> Envelope[FinancialAnalysis]:
    s = load(db, body.symbol, body.period, body.limit)
    data, warns, ts = context(s)
    if use_composer:
        prepared = prepare_fin_analyze_prompt(
            s,
            task_prompt=FIN_ANALYZE_TASK_PROMPT,
            schema_hint=FIN_ANALYZE_SCHEMA_HINT,
            derived_rows=data["derived_by_code"],
        )
        post_failed = False

        def _post_hook(out: FinancialAnalysis, _d: dict) -> tuple[FinancialAnalysis, list[str]]:
            nonlocal post_failed
            try:
                updated, extra_warns, report = evaluate_fin_analyze_output(out, prepared)
            except Exception as exc:
                post_failed = True
                log.warning(
                    "ai fin_analyze failure capability=fin_analyze path=composer stage=post_validation error_type=%s",
                    type(exc).__name__,
                )
                raise
            downgrades = sum(1 for i in report.issues if i.action == "downgrade_confidence")
            log.info(
                "ai fin_analyze post_validation capability=fin_analyze path=composer executed=True "
                "overall_status=%s rejected_claims=%d unresolved_claims=%d confidence_downgrades=%d "
                "final_confidence=%s composition_hash=%s",
                report.overall_status,
                len(report.rejected_claim_ids),
                len(report.unresolved_claim_ids),
                downgrades,
                updated.confidence,
                prepared.composed_prompt.composition_hash,
            )
            return updated, extra_warns

        try:
            env = runtime.run(
                db,
                user,
                purpose="fin_analyze",
                task="Financial health and red-flag digest",
                data=data,
                schema=FinancialAnalysis,
                data_ts=ts,
                sources=[f"Financial statements: {s.source}"],
                warnings=warns,
                max_tokens=1800,
                regenerate=body.regenerate,
                post=_post_hook,  # type: ignore[arg-type]
                composed_prompt=prepared.composed_prompt,
            )
        except HTTPException as exc:
            if not post_failed:
                stage = "schema_validation" if "could not be validated" in str(exc.detail) else "llm_execution"
                log.warning(
                    "ai fin_analyze failure capability=fin_analyze path=composer stage=%s error_type=%s",
                    stage,
                    type(exc).__name__,
                )
            raise
        log.info(
            "ai fin_analyze composer cache capability=fin_analyze path=composer cache=%s composition_hash=%s",
            "hit" if env.meta.cached else "miss",
            prepared.composed_prompt.composition_hash,
        )
        return env
    return runtime.run(db, user, purpose="fin_analyze", system=ANALYZE, task="Financial health and red-flag digest", data=data,
                       schema=FinancialAnalysis, data_ts=ts, sources=[f"Financial statements: {s.source}"], warnings=warns,
                       max_tokens=1800, regenerate=body.regenerate)


def ask(db: Session, user: User, body: FinancialAskRequest) -> Envelope[FinancialAnswer]:
    s = load(db, body.symbol, body.period, body.limit)
    data, warns, ts = context(s)
    return runtime.run(db, user, purpose="fin_ask", system=ASK, task="Answer a question about the loaded financial statements", data=data,
                       schema=FinancialAnswer, data_ts=ts, sources=[f"Financial statements: {s.source}"], warnings=warns,
                       user_input=body.question, max_tokens=900, regenerate=body.regenerate)
