"""Pure deterministic Financial Intelligence Engine adapter for fin_analyze (Phase 2D.2c.3)."""

from __future__ import annotations

from typing import Any

from app.intelligence.composer import (
    ComposedPrompt,
    PromptComposeRequest,
    PromptTokenBudget,
    compose_prompt,
)
from app.intelligence.context import resolve_context
from app.intelligence.contracts.common import IntelligenceModel
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceBundle, StaleEvidencePolicy
from app.intelligence.contracts.validation import ValidationReport
from app.intelligence.evidence import build_evidence_bundle, build_evidence_id
from app.intelligence.knowledge import KnowledgeBundle, get_knowledge_loader
from app.schemas.fundamentals import CompanyProfileResponse, FinancialSummaryResponse
from app.services.ai.common import iso

FIN_ANALYZE_PROMPT_VERSION = "1.0.0"
FIN_ANALYZE_DERIVED_FORMULA_CONTRACT_VERSION = "adapter-1.0.0"

_INCOME_METRICS = (
    "totalRevenue",
    "grossProfit",
    "operatingIncome",
    "ebitda",
    "netIncome",
    "dilutedEps",
    "revenueGrowthPct",
    "netIncomeGrowthPct",
    "operatingIncomeGrowthPct",
    "epsGrowthPct",
)
_BALANCE_METRICS = (
    "cashAndEquivalents",
    "totalAssets",
    "totalLiabilities",
    "totalEquity",
    "totalDebt",
    "netDebt",
    "debtToEquity",
    "currentRatio",
    "totalCurrentAssets",
    "totalCurrentLiabilities",
    "longTermDebt",
)
_CASH_METRICS = (
    "operatingCashFlow",
    "capitalExpenditures",
    "freeCashFlow",
    "investingCashFlow",
    "financingCashFlow",
    "dividendsPaid",
    "stockRepurchased",
    "netChangeInCash",
)
_RATIO_METRICS = (
    "grossMargin",
    "operatingMargin",
    "netMargin",
    "roa",
    "roe",
    "roic",
    "currentRatio",
    "quickRatio",
    "debtToEquity",
    "netDebtToEbitda",
    "interestCoverage",
    "peRatio",
    "pbRatio",
    "psRatio",
    "evToEbitda",
    "fcfYield",
)

_PCT_METRICS = frozenset({
    "revenueGrowthPct",
    "netIncomeGrowthPct",
    "operatingIncomeGrowthPct",
    "epsGrowthPct",
    "grossMargin",
    "operatingMargin",
    "netMargin",
    "roa",
    "roe",
    "roic",
    "fcfYield",
})
_RATIO_UNIT_METRICS = frozenset({
    "debtToEquity",
    "currentRatio",
    "quickRatio",
    "netDebtToEbitda",
    "interestCoverage",
    "peRatio",
    "pbRatio",
    "psRatio",
    "evToEbitda",
})

_DERIVED_FORMULAS: dict[str, tuple[str, str, str]] = {
    "fcf_to_net_income_pct": ("cash_flow", "freeCashFlow", "netIncome"),
    "fcf_margin_pct": ("cash_flow", "freeCashFlow", "totalRevenue"),
    "ocf_to_net_income_pct": ("cash_flow", "operatingCashFlow", "netIncome"),
}


class FinAnalyzeAdapterResult(IntelligenceModel):
    """Pure deterministic preparation bundle for fin_analyze."""

    context: ContextSpec
    evidence_bundle: EvidenceBundle
    validation_report: ValidationReport
    knowledge_bundle: KnowledgeBundle
    compose_request: PromptComposeRequest
    composed_prompt: ComposedPrompt


def resolve_fin_analyze_context(profile: CompanyProfileResponse) -> ContextSpec:
    """Resolve ContextSpec from authoritative CompanyProfileResponse metadata.

    Never infers market identity from currency alone (e.g., USD or INR).
    """
    ctx = resolve_context(
        symbol=profile.symbol,
        market=profile.country,
        exchange=profile.exchange,
        asset_class="equities",
    )
    if profile.currency and profile.currency.strip() and ctx.currency is None:
        ctx = ctx.model_copy(update={"currency": profile.currency.strip().upper()})
    return ctx


def _metric_unit(metric: str, currency: str | None) -> str:
    if metric in _PCT_METRICS:
        return "%"
    if metric in _RATIO_UNIT_METRICS:
        return "ratio"
    if metric == "dilutedEps":
        return f"{currency}/share" if currency else "currency_per_share"
    return currency or "amount"


def _period_timeframe(period_type: str, fiscal_period: str, fiscal_year: int, period_end: str) -> str:
    fp = fiscal_period.strip() or "UNKNOWN"
    return f"{period_type}:{fp}_{fiscal_year}:{period_end}"


def build_fin_analyze_evidence(
    summary: FinancialSummaryResponse,
    context: ContextSpec,
    *,
    derived_rows: list[dict[str, Any]] | None = None,
) -> tuple[EvidenceBundle, ValidationReport]:
    """Normalize FinancialSummaryResponse statements, ratios, and derived metrics into an EvidenceBundle."""
    symbol = summary.profile.symbol
    raw_observations: list[dict[str, Any]] = []
    obs_id_lookup: dict[tuple[str, str, str], tuple[str, str | None, float]] = {}

    statement_groups = (
        ("income_statement", summary.income, _INCOME_METRICS),
        ("balance_sheet", summary.balance, _BALANCE_METRICS),
        ("cash_flow", summary.cashflow, _CASH_METRICS),
        ("financial_ratios", summary.ratios, _RATIO_METRICS),
    )

    for category, periods, metrics in statement_groups:
        for period in periods:
            ccy = (period.currency or summary.profile.currency or "").strip().upper() or None
            tf = _period_timeframe(summary.periodType, period.fiscalPeriod, period.fiscalYear, period.periodEndDate)
            snap_id = f"{symbol}:{tf}:{period.fetchedAt}"
            ret_ts = iso(period.fetchedAt)
            for metric in metrics:
                val = getattr(period, metric, None)
                obs_kwargs: dict[str, Any] = {
                    "category": category,
                    "subject": symbol,
                    "metric": metric,
                    "value": val,
                    "source": period.source,
                    "source_symbol": symbol,
                    "unit": _metric_unit(metric, ccy),
                    "currency": ccy,
                    "observation_timestamp": None,
                    "retrieval_timestamp": ret_ts,
                    "snapshot_id": snap_id,
                    "timeframe": tf,
                    "missing_fields": [metric] if val is None else [],
                }
                raw_observations.append(obs_kwargs)
                if val is not None:
                    ev_id, _reusable, _diags = build_evidence_id(
                        category,
                        symbol,
                        metric,
                        period.source,
                        tf,
                        observation_timestamp=None,
                        snapshot_id=snap_id,
                    )
                    obs_id_lookup[(category, period.periodEndDate, metric)] = (ev_id, ccy, float(val))

    calculations: list[dict[str, Any]] = []
    cf_by_date = {p.periodEndDate: p for p in summary.cashflow}
    inc_by_date = {p.periodEndDate: p for p in summary.income}
    summary_ret_ts = iso(summary.fetchedAt)

    for row in derived_rows or []:
        p_end = row.get("period_end")
        if not p_end:
            continue
        cf_p = cf_by_date.get(p_end)
        inc_p = inc_by_date.get(p_end)
        if cf_p is None or inc_p is None:
            continue
        tf = _period_timeframe(summary.periodType, cf_p.fiscalPeriod, cf_p.fiscalYear, p_end)
        snap_id = f"{symbol}:{tf}:{summary.fetchedAt}"

        for metric, (num_cat, num_metric, den_metric) in _DERIVED_FORMULAS.items():
            if metric not in row:
                continue
            num_entry = obs_id_lookup.get((num_cat, p_end, num_metric))
            den_entry = obs_id_lookup.get(("income_statement", p_end, den_metric))
            if num_entry is None or den_entry is None:
                continue
            num_id, num_ccy, _num_val = num_entry
            den_id, den_ccy, den_val = den_entry
            if den_val == 0 or (num_ccy and den_ccy and num_ccy != den_ccy):
                continue
            calc_ccy = num_ccy or den_ccy
            calculations.append(
                {
                    "category": "derived_financial_metric",
                    "subject": symbol,
                    "metric": metric,
                    "value": row[metric],
                    "formula_id": f"financial._derived.{metric}",
                    "formula_version": FIN_ANALYZE_DERIVED_FORMULA_CONTRACT_VERSION,
                    "input_evidence_ids": [num_id, den_id],
                    "unit": "%",
                    "currency": calc_ccy,
                    "observation_timestamp": None,
                    "retrieval_timestamp": summary_ret_ts,
                    "snapshot_id": snap_id,
                    "timeframe": tf,
                }
            )

    stale_policy = StaleEvidencePolicy(
        allow_stale=True,
        allowed_categories=[
            "income_statement",
            "balance_sheet",
            "cash_flow",
            "financial_ratios",
            "derived_financial_metric",
        ],
        max_stale_age_s=7 * 86400,
        analytical_purpose="Multi-period fundamental financial statement analysis",
        intraday=False,
    )
    bundle, validation_report = build_evidence_bundle(
        context,
        raw_observations=raw_observations,
        calculations=calculations,
        stale_policy=stale_policy,
    )
    disclosure = (
        "Fundamental statement observations are anchored to periodEndDate and retrieval time (fetchedAt) "
        "because provider publication timestamps are unavailable or not consistently timezone-aware; "
        "observation freshness remains unknown and must be disclosed when interpreting these observations."
    )
    bundle = bundle.model_copy(update={"disclosures": [*bundle.disclosures, disclosure]})
    return bundle, validation_report


def select_fin_analyze_knowledge(
    context: ContextSpec,
    *,
    max_tokens_budget: int | None = None,
) -> KnowledgeBundle:
    """Select Phase 2A knowledge for fin_analyze based on resolved context."""
    market = (
        context.market
        if context.market is not None and "market" not in context.unresolved_fields
        else None
    )
    asset_class = (
        context.asset_class
        if context.asset_class is not None and "asset_class" not in context.unresolved_fields
        else None
    )
    return get_knowledge_loader().select(
        capability="fin_analyze",
        market=market,
        asset_class=asset_class,
        max_tokens_budget=max_tokens_budget,
    )


def build_fin_analyze_compose_request(
    *,
    task_prompt: str,
    schema_hint: str,
    context: ContextSpec,
    knowledge_bundle: KnowledgeBundle,
    evidence_bundle: EvidenceBundle,
    budget: PromptTokenBudget | None = None,
) -> PromptComposeRequest:
    """Build PromptComposeRequest for fin_analyze without Phase 2B.3 validation or Phase 2C examples."""
    return PromptComposeRequest(
        capability="fin_analyze",
        capability_prompt_version=FIN_ANALYZE_PROMPT_VERSION,
        task_prompt=task_prompt,
        schema_hint=schema_hint,
        context=context,
        knowledge_bundle=knowledge_bundle,
        evidence_bundle=evidence_bundle,
        budget=budget
        or PromptTokenBudget(
            total_max_tokens=4096,
            reserved_task_data_tokens=1536,
            examples_budget=0,
            max_examples=0,
        ),
        include_examples=False,
    )


def prepare_fin_analyze_prompt(
    summary: FinancialSummaryResponse,
    *,
    task_prompt: str,
    schema_hint: str,
    derived_rows: list[dict[str, Any]] | None = None,
    budget: PromptTokenBudget | None = None,
    max_knowledge_tokens: int | None = None,
) -> FinAnalyzeAdapterResult:
    """Run the pure deterministic fin_analyze intelligence preparation pipeline."""
    context = resolve_fin_analyze_context(summary.profile)
    evidence_bundle, validation_report = build_fin_analyze_evidence(
        summary,
        context,
        derived_rows=derived_rows,
    )
    knowledge_bundle = select_fin_analyze_knowledge(
        context,
        max_tokens_budget=max_knowledge_tokens,
    )
    compose_request = build_fin_analyze_compose_request(
        task_prompt=task_prompt,
        schema_hint=schema_hint,
        context=context,
        knowledge_bundle=knowledge_bundle,
        evidence_bundle=evidence_bundle,
        budget=budget,
    )
    composed_prompt = compose_prompt(compose_request, validation_report=validation_report)
    return FinAnalyzeAdapterResult(
        context=context,
        evidence_bundle=evidence_bundle,
        validation_report=validation_report,
        knowledge_bundle=knowledge_bundle,
        compose_request=compose_request,
        composed_prompt=composed_prompt,
    )
