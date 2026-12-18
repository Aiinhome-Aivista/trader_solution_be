"""Pure deterministic Financial Intelligence Engine adapter for fin_analyze (Phase 2D.2c.3)."""

from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from app.intelligence.composer import (
    ComposedPrompt,
    PromptComposeRequest,
    PromptTokenBudget,
    compose_prompt,
)
from app.intelligence.context import resolve_context
from app.intelligence.contracts.common import IntelligenceModel, ProvenanceRef
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import EvidenceBundle, EvidenceItem, StaleEvidencePolicy
from app.intelligence.contracts.post_validation import (
    ClaimValidationResult,
    GeneratedClaim,
    ResponseValidationStatus,
    SharedValidationReport,
    ValidationIssue,
    ValidationPolicy,
)
from app.intelligence.contracts.validation import ValidationReport
from app.intelligence.evidence import build_evidence_bundle, build_evidence_id
from app.intelligence.evidence.quality import assess_item_quality
from app.intelligence.knowledge import KnowledgeBundle, get_knowledge_loader
from app.intelligence.validation import (
    FIN_ANALYZE_POLICY,
    parse_claims,
    validate_generated_claims,
)
from app.schemas.ai_insights import FinancialAnalysis
from app.schemas.fundamentals import CompanyProfileResponse, FinancialSummaryResponse
from app.services.ai.common import iso

FIN_ANALYZE_PROMPT_VERSION = "1.1.0"
FIN_ANALYZE_DERIVED_FORMULA_CONTRACT_VERSION = "adapter-1.0.0"
log = logging.getLogger("app.ai")

_INCOME_METRICS = (
    "totalRevenue",
    "costOfRevenue",
    "grossProfit",
    "totalOperatingExpenses",
    "operatingIncome",
    "ebitda",
    "ebit",
    "interestExpense",
    "netIncome",
    "dilutedEps",
    "revenueGrowthPct",
    "netIncomeGrowthPct",
    "operatingIncomeGrowthPct",
    "epsGrowthPct",
)
_BALANCE_METRICS = (
    "cashAndEquivalents",
    "inventory",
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

_VALUATION_TEMPORAL_DISCLOSURE = (
    "Valuation ratios combine the available market profile snapshot with the latest available fiscal statement. "
    "Market-data observation time is unavailable, and market-data retrieval, statement retrieval, and statement "
    "publication times may differ. These ratios represent current-market/latest-reported calculations, not "
    "historically aligned point-in-time valuations."
)

_VALUATION_RATIO_FORMULAS: dict[str, tuple[str, tuple[tuple[str, str], ...]]] = {
    "peRatio": ("price", (("income_statement", "dilutedEps"),)),
    "pbRatio": ("marketCap", (("balance_sheet", "totalEquity"),)),
    "psRatio": ("marketCap", (("income_statement", "totalRevenue"),)),
    "evToEbitda": ("marketCap", (("balance_sheet", "netDebt"), ("income_statement", "ebitda"))),
    "fcfYield": ("marketCap", (("cash_flow", "freeCashFlow"),)),
}

_RATIO_FORMULAS: dict[str, tuple[tuple[str, str], ...]] = {
    "grossMargin": (("income_statement", "grossProfit"), ("income_statement", "totalRevenue")),
    "operatingMargin": (("income_statement", "operatingIncome"), ("income_statement", "totalRevenue")),
    "netMargin": (("income_statement", "netIncome"), ("income_statement", "totalRevenue")),
    "roa": (("income_statement", "netIncome"), ("balance_sheet", "totalAssets")),
    "roe": (("income_statement", "netIncome"), ("balance_sheet", "totalEquity")),
    "roic": (
        ("income_statement", "operatingIncome"),
        ("balance_sheet", "totalEquity"),
        ("balance_sheet", "totalDebt"),
        ("balance_sheet", "cashAndEquivalents"),
    ),
    "currentRatio": (("balance_sheet", "totalCurrentAssets"), ("balance_sheet", "totalCurrentLiabilities")),
    "quickRatio": (
        ("balance_sheet", "totalCurrentAssets"),
        ("balance_sheet", "inventory"),
        ("balance_sheet", "totalCurrentLiabilities"),
    ),
    "debtToEquity": (("balance_sheet", "totalDebt"), ("balance_sheet", "totalEquity")),
    "netDebtToEbitda": (("balance_sheet", "netDebt"), ("income_statement", "ebitda")),
    "interestCoverage": (("income_statement", "operatingIncome"),),
    "peRatio": (("income_statement", "dilutedEps"),),
    "pbRatio": (("balance_sheet", "totalEquity"),),
    "psRatio": (("income_statement", "totalRevenue"),),
    "evToEbitda": (("balance_sheet", "netDebt"), ("income_statement", "ebitda")),
    "fcfYield": (("cash_flow", "freeCashFlow"),),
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
    )

    prof_ccy = (summary.profile.currency or "").strip().upper() or None
    prof_snap_id = f"{symbol}:profile:{summary.profile.updatedAt}"
    prof_ret_ts = iso(summary.profile.updatedAt) or iso(summary.fetchedAt)
    prof_obs_ts = iso(summary.profile.observedAt) if (summary.profile.observedAt and summary.profile.observedAt > 0) else None
    market_obs_lookup: dict[str, tuple[str, str | None]] = {}
    for m_metric, m_val in (("price", summary.profile.price), ("marketCap", summary.profile.marketCap)):
        if m_val is None:
            continue
        raw_observations.append(
            {
                "category": "market_snapshot",
                "subject": symbol,
                "metric": m_metric,
                "value": m_val,
                "source": summary.profile.source,
                "source_symbol": symbol,
                "unit": prof_ccy or "amount",
                "currency": prof_ccy,
                "observation_timestamp": prof_obs_ts,
                "retrieval_timestamp": prof_ret_ts,
                "snapshot_id": prof_snap_id,
                "timeframe": None,
                "missing_fields": [],
            }
        )
        m_ev_id, _reusable, _diags = build_evidence_id(
            "market_snapshot",
            symbol,
            m_metric,
            summary.profile.source,
            None,
            observation_timestamp=prof_obs_ts,
            snapshot_id=prof_snap_id,
        )
        market_obs_lookup[m_metric] = (m_ev_id, prof_ccy)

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
    incomplete_calc_items: list[EvidenceItem] = []
    incomplete_calc_disclosures: list[str] = []
    for period in summary.ratios:
        ccy = (period.currency or summary.profile.currency or "").strip().upper() or None
        tf = _period_timeframe(summary.periodType, period.fiscalPeriod, period.fiscalYear, period.periodEndDate)
        snap_id = f"{symbol}:{tf}:{period.fetchedAt}"
        ret_ts = iso(period.fetchedAt)
        is_calculated = period.source.strip() == "Calculated"
        for metric in _RATIO_METRICS:
            val = getattr(period, metric, None)
            if is_calculated and val is not None:
                input_ids: list[str] = []
                missing_deps: list[str] = []
                if metric in _VALUATION_RATIO_FORMULAS:
                    mkt_metric, stmt_deps = _VALUATION_RATIO_FORMULAS[metric]
                    dep_currencies: list[str | None] = []
                    mkt_entry = market_obs_lookup.get(mkt_metric)
                    if mkt_entry is not None:
                        input_ids.append(mkt_entry[0])
                        dep_currencies.append(mkt_entry[1])
                    else:
                        missing_deps.append(f"market_snapshot.{mkt_metric}")
                    for dep_cat, dep_metric in stmt_deps:
                        dep_entry = obs_id_lookup.get((dep_cat, period.periodEndDate, dep_metric))
                        if dep_entry is not None:
                            if dep_entry[0] not in input_ids:
                                input_ids.append(dep_entry[0])
                            dep_currencies.append(dep_entry[1])
                        else:
                            missing_deps.append(f"{dep_cat}.{dep_metric}")
                    if any(c is None for c in dep_currencies):
                        missing_deps.append("missing_required_currency")
                    elif len({c for c in dep_currencies if c}) > 1:
                        missing_deps.append("currency_mismatch")
                elif metric == "interestCoverage":
                    ebit_entry = obs_id_lookup.get(("income_statement", period.periodEndDate, "ebit"))
                    op_entry = obs_id_lookup.get(("income_statement", period.periodEndDate, "operatingIncome"))
                    num_entry = ebit_entry if (ebit_entry is not None and ebit_entry[2] != 0) else op_entry
                    if num_entry is not None:
                        input_ids.append(num_entry[0])
                    else:
                        missing_deps.append("income_statement.ebit_or_operatingIncome")
                    int_entry = obs_id_lookup.get(("income_statement", period.periodEndDate, "interestExpense"))
                    if int_entry is not None:
                        if int_entry[0] not in input_ids:
                            input_ids.append(int_entry[0])
                    else:
                        missing_deps.append("income_statement.interestExpense")
                else:
                    dep_specs = _RATIO_FORMULAS.get(metric, ())
                    for dep_cat, dep_metric in dep_specs:
                        dep_entry = obs_id_lookup.get((dep_cat, period.periodEndDate, dep_metric))
                        if dep_entry is not None:
                            if dep_entry[0] not in input_ids:
                                input_ids.append(dep_entry[0])
                        else:
                            missing_deps.append(f"{dep_cat}.{dep_metric}")

                is_complete = bool(input_ids) and not missing_deps
                if is_complete:
                    calculations.append(
                        {
                            "category": "financial_ratios",
                            "subject": symbol,
                            "metric": metric,
                            "value": val,
                            "formula_id": f"fundamentals_service.compute_ratios.{metric}",
                            "formula_version": FIN_ANALYZE_DERIVED_FORMULA_CONTRACT_VERSION,
                            "input_evidence_ids": input_ids,
                            "unit": _metric_unit(metric, ccy),
                            "currency": ccy,
                            "observation_timestamp": None,
                            "retrieval_timestamp": ret_ts,
                            "snapshot_id": snap_id,
                            "timeframe": tf,
                        }
                    )
                    continue

                ev_id, reusable, id_diags = build_evidence_id(
                    "financial_ratios",
                    symbol,
                    metric,
                    "tradientx_python",
                    tf,
                    observation_timestamp=None,
                    snapshot_id=snap_id,
                )
                formula_id = f"fundamentals_service.compute_ratios.{metric}"
                miss_str = ", ".join(missing_deps) if missing_deps else "none"
                lim_msg = (
                    f"Incomplete calculation lineage for '{metric}' ({tf}): "
                    f"missing input evidence [{miss_str}]; cannot claim full formula verification."
                )
                incomplete_calc_items.append(
                    EvidenceItem(
                        evidence_id=ev_id,
                        category="financial_ratios",
                        subject=symbol,
                        metric=metric,
                        tier="interpretation",
                        verification_status="unverified",
                        value=val,
                        missing_fields=missing_deps,
                        unit=_metric_unit(metric, ccy),
                        currency=ccy,
                        source="tradientx_python",
                        source_symbol=symbol,
                        observation_timestamp=None,
                        retrieval_timestamp=ret_ts or iso(summary.fetchedAt) or "1970-01-01T00:00:00Z",
                        timeframe=tf,
                        context=context,
                        calculation=None,
                        provenance=[
                            ProvenanceRef(
                                source_id=formula_id,
                                source_type="internal_policy",
                                title=f"Calculated ratio {metric} (incomplete lineage)",
                                version=FIN_ANALYZE_DERIVED_FORMULA_CONTRACT_VERSION,
                            )
                        ],
                        related_evidence_ids=input_ids,
                        identity_reusable=reusable,
                        warnings=[*id_diags, f"incomplete_calculation_lineage: {miss_str}"],
                        limitations=[lim_msg],
                    )
                )
                incomplete_calc_disclosures.append(lim_msg)
                continue

            raw_observations.append(
                {
                    "category": "financial_ratios",
                    "subject": symbol,
                    "metric": metric,
                    "value": val,
                    "source": "tradientx_python" if is_calculated else period.source,
                    "source_symbol": symbol,
                    "unit": _metric_unit(metric, ccy),
                    "currency": ccy,
                    "observation_timestamp": None,
                    "retrieval_timestamp": ret_ts,
                    "snapshot_id": snap_id,
                    "timeframe": tf,
                    "missing_fields": [metric] if val is None else [],
                }
            )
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
    if incomplete_calc_items:
        extra_items = dict(bundle.items)
        extra_assessments = dict(bundle.assessments)
        extra_unverified = list(bundle.unverified_ids)
        extra_diags = list(bundle.diagnostics)
        for inc_it in incomplete_calc_items:
            assess, q_notes = assess_item_quality(inc_it, context, stale_policy=stale_policy)
            extra_items[inc_it.evidence_id] = inc_it
            extra_assessments[inc_it.evidence_id] = assess
            if inc_it.evidence_id not in extra_unverified:
                extra_unverified.append(inc_it.evidence_id)
            extra_diags.extend(q_notes)
            extra_diags.extend(inc_it.warnings)
        bundle = bundle.model_copy(
            update={
                "items": extra_items,
                "assessments": extra_assessments,
                "unverified_ids": extra_unverified,
                "diagnostics": extra_diags,
            }
        )
    disclosure = (
        "Fundamental statement observations are anchored to periodEndDate and retrieval time (fetchedAt) "
        "because provider publication timestamps are unavailable or not consistently timezone-aware; "
        "observation freshness remains unknown and must be disclosed when interpreting these observations."
    )
    bal_disclosures: list[str] = []
    bal_diagnostics: list[str] = []
    for period in summary.balance:
        p_label = f"{period.fiscalPeriod} {period.fiscalYear} ({period.periodEndDate})"
        diff_str = f" (equationDiff={period.equationDiff})" if period.equationDiff is not None else ""
        if period.accountingEquationValid is False:
            bal_disclosures.append(
                f"Balance-sheet integrity anomaly for {p_label}: "
                f"accountingEquationValid=False{diff_str}; "
                "totalAssets does not equal totalLiabilities + totalEquity within tolerance."
            )
            bal_diagnostics.append(
                f"Balance-sheet accounting equation check failed for {p_label}: "
                f"accountingEquationValid=False{diff_str}."
            )
        elif period.accountingEquationValid is True:
            bal_diagnostics.append(
                f"Balance-sheet accounting equation check passed for {p_label}: "
                f"accountingEquationValid=True{diff_str}."
            )
        else:
            bal_diagnostics.append(
                f"Balance-sheet accounting equation check unavailable for {p_label}: "
                "accountingEquationValid=None (unknown)."
            )

    mkt_ids = {eid for eid, _ccy in market_obs_lookup.values()}
    has_valuation_market_calc = any(
        c.get("category") == "financial_ratios"
        and c.get("metric") in _VALUATION_RATIO_FORMULAS
        and any(eid in mkt_ids for eid in c.get("input_evidence_ids", ()))
        for c in calculations
    )
    valuation_disclosures = [_VALUATION_TEMPORAL_DISCLOSURE] if has_valuation_market_calc else []

    bundle = bundle.model_copy(
        update={
            "disclosures": list(
                dict.fromkeys([*bundle.disclosures, disclosure, *valuation_disclosures, *incomplete_calc_disclosures, *bal_disclosures])
            ),
            "diagnostics": [*bundle.diagnostics, *bal_diagnostics],
        }
    )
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
    try:
        context = resolve_fin_analyze_context(summary.profile)
        evidence_bundle, validation_report = build_fin_analyze_evidence(
            summary,
            context,
            derived_rows=derived_rows,
        )
    except Exception as exc:
        log.warning(
            "ai fin_analyze failure capability=fin_analyze path=composer stage=evidence_preparation error_type=%s",
            type(exc).__name__,
        )
        raise

    try:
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
    except Exception as exc:
        log.warning(
            "ai fin_analyze failure capability=fin_analyze path=composer stage=prompt_preparation error_type=%s",
            type(exc).__name__,
        )
        raise
    return FinAnalyzeAdapterResult(
        context=context,
        evidence_bundle=evidence_bundle,
        validation_report=validation_report,
        knowledge_bundle=knowledge_bundle,
        compose_request=compose_request,
        composed_prompt=composed_prompt,
    )


_METRIC_ALIASES: dict[str, str] = {
    "totalrevenue": "totalRevenue",
    "total revenue": "totalRevenue",
    "revenue": "totalRevenue",
    "costofrevenue": "costOfRevenue",
    "cost of revenue": "costOfRevenue",
    "cost of goods sold": "costOfRevenue",
    "cogs": "costOfRevenue",
    "grossprofit": "grossProfit",
    "gross profit": "grossProfit",
    "totaloperatingexpenses": "totalOperatingExpenses",
    "total operating expenses": "totalOperatingExpenses",
    "operating expenses": "totalOperatingExpenses",
    "opex": "totalOperatingExpenses",
    "operatingincome": "operatingIncome",
    "operating income": "operatingIncome",
    "ebitda": "ebitda",
    "ebit": "ebit",
    "interestexpense": "interestExpense",
    "interest expense": "interestExpense",
    "netincome": "netIncome",
    "net income": "netIncome",
    "dilutedeps": "dilutedEps",
    "diluted eps": "dilutedEps",
    "eps": "dilutedEps",
    "revenuegrowthpct": "revenueGrowthPct",
    "revenue growth": "revenueGrowthPct",
    "netincomegrowthpct": "netIncomeGrowthPct",
    "net income growth": "netIncomeGrowthPct",
    "operatingincomegrowthpct": "operatingIncomeGrowthPct",
    "operating income growth": "operatingIncomeGrowthPct",
    "epsgrowthpct": "epsGrowthPct",
    "eps growth": "epsGrowthPct",
    "cashandequivalents": "cashAndEquivalents",
    "cash and equivalents": "cashAndEquivalents",
    "inventory": "inventory",
    "totalassets": "totalAssets",
    "total assets": "totalAssets",
    "totalliabilities": "totalLiabilities",
    "total liabilities": "totalLiabilities",
    "totalequity": "totalEquity",
    "total equity": "totalEquity",
    "totaldebt": "totalDebt",
    "total debt": "totalDebt",
    "netdebt": "netDebt",
    "net debt": "netDebt",
    "debttoequity": "debtToEquity",
    "debt to equity": "debtToEquity",
    "debt-to-equity": "debtToEquity",
    "currentratio": "currentRatio",
    "current ratio": "currentRatio",
    "totalcurrentassets": "totalCurrentAssets",
    "total current assets": "totalCurrentAssets",
    "totalcurrentliabilities": "totalCurrentLiabilities",
    "total current liabilities": "totalCurrentLiabilities",
    "longtermdebt": "longTermDebt",
    "long-term debt": "longTermDebt",
    "operatingcashflow": "operatingCashFlow",
    "operating cash flow": "operatingCashFlow",
    "ocf": "operatingCashFlow",
    "capitalexpenditures": "capitalExpenditures",
    "capital expenditures": "capitalExpenditures",
    "capex": "capitalExpenditures",
    "freecashflow": "freeCashFlow",
    "free cash flow": "freeCashFlow",
    "fcf": "freeCashFlow",
    "investingcashflow": "investingCashFlow",
    "investing cash flow": "investingCashFlow",
    "financingcashflow": "financingCashFlow",
    "financing cash flow": "financingCashFlow",
    "dividendspaid": "dividendsPaid",
    "dividends paid": "dividendsPaid",
    "stockrepurchased": "stockRepurchased",
    "stock repurchased": "stockRepurchased",
    "netchangeincash": "netChangeInCash",
    "net change in cash": "netChangeInCash",
    "grossmargin": "grossMargin",
    "gross margin": "grossMargin",
    "gross profit margin": "grossMargin",
    "operatingmargin": "operatingMargin",
    "operating margin": "operatingMargin",
    "operating income margin": "operatingMargin",
    "netmargin": "netMargin",
    "net margin": "netMargin",
    "net income margin": "netMargin",
    "net profit margin": "netMargin",
    "roa": "roa",
    "roe": "roe",
    "roic": "roic",
    "quickratio": "quickRatio",
    "quick ratio": "quickRatio",
    "netdebttoebitda": "netDebtToEbitda",
    "net debt to ebitda": "netDebtToEbitda",
    "interestcoverage": "interestCoverage",
    "interest coverage": "interestCoverage",
    "peratio": "peRatio",
    "pe ratio": "peRatio",
    "p/e": "peRatio",
    "pbratio": "pbRatio",
    "pb ratio": "pbRatio",
    "p/b": "pbRatio",
    "psratio": "psRatio",
    "ps ratio": "psRatio",
    "p/s": "psRatio",
    "evtoebitda": "evToEbitda",
    "ev/ebitda": "evToEbitda",
    "fcfyield": "fcfYield",
    "fcf yield": "fcfYield",
    "fcf_to_net_income_pct": "fcf_to_net_income_pct",
    "fcf to net income": "fcf_to_net_income_pct",
    "fcf_margin_pct": "fcf_margin_pct",
    "fcf margin": "fcf_margin_pct",
    "ocf_to_net_income_pct": "ocf_to_net_income_pct",
    "ocf to net income": "ocf_to_net_income_pct",
}

_SORTED_ALIAS_KEYS = tuple(sorted(_METRIC_ALIASES.keys(), key=len, reverse=True))
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_PERIOD_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(FY|Q[1-4]|TTM)(?![A-Za-z0-9])", re.I)
_COMPARATIVE_SPLIT_RE = re.compile(
    r"(?:,\s*(?:higher|lower|up|down|above|below|compared|vs\.?|versus)\b|"
    r"\b(?:higher than|lower than|above|below|compared to|compared with|versus|vs\.?)\b)",
    re.I,
)


def _make_issue_id(kind: str, claim_id: str, evidence_id: str | None = None) -> str:
    """Build a deterministic, <=160-char ValidationIssue ID from full claim and evidence IDs."""
    raw = f"{claim_id}|{evidence_id}" if evidence_id is not None else claim_id
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"fin_trace:{kind}:{digest}"


def _resolve_fundamental_metric(claim: GeneratedClaim) -> str | None:
    if claim.metric:
        key = claim.metric.strip().lower()
        if key in _METRIC_ALIASES:
            return _METRIC_ALIASES[key]
    low = claim.text.lower()
    for alias in _SORTED_ALIAS_KEYS:
        if re.search(rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])", low):
            return _METRIC_ALIASES[alias]
    return None


def _claimed_currency_code(claim: GeneratedClaim) -> str | None:
    low = claim.text.lower()
    if "$" in claim.text or " usd" in low:
        return "USD"
    if "₹" in claim.text or " inr" in low:
        return "INR"
    if "€" in claim.text or " eur" in low:
        return "EUR"
    if "£" in claim.text or " gbp" in low:
        return "GBP"
    return None


def _timeframe_matches(claim: GeneratedClaim, item: EvidenceItem) -> bool:
    primary_text = _COMPARATIVE_SPLIT_RE.split(claim.text, maxsplit=1)[0]
    primary_years = set(_YEAR_RE.findall(primary_text))
    primary_periods = {tok.upper() for tok in _PERIOD_TOKEN_RE.findall(primary_text)}
    all_periods = {tok.upper() for tok in _PERIOD_TOKEN_RE.findall(claim.text)}

    # Ambiguous multi-period phrasing in the primary clause (or unsplit claim) must fail closed.
    if len(primary_periods) > 1 or (not primary_periods and len(all_periods) > 1):
        return False

    has_explicit_period = bool(claim.timeframe or primary_years or primary_periods)
    if not item.timeframe:
        return not has_explicit_period

    if claim.timeframe:
        ct = claim.timeframe.strip().lower()
        it = item.timeframe.strip().lower()
        if ct != it and ct not in it:
            return False

    if primary_years and not any(y in item.timeframe for y in primary_years):
        return False

    if primary_periods:
        item_periods = {tok.upper() for tok in _PERIOD_TOKEN_RE.findall(item.timeframe)}
        if not item_periods or primary_periods != item_periods:
            return False
    return True


def _unit_and_currency_compatible(claim: GeneratedClaim, item: EvidenceItem) -> tuple[bool, str | None]:
    if claim.claimed_unit is not None and item.unit is not None:
        if claim.claimed_unit.strip().lower() != item.unit.strip().lower():
            return False, f"Unit mismatch: claimed '{claim.claimed_unit}' vs evidence '{item.unit}'."
    claimed_ccy = _claimed_currency_code(claim)
    if claimed_ccy and item.currency and claimed_ccy != item.currency.strip().upper():
        return False, f"Currency mismatch: claimed '{claimed_ccy}' vs evidence '{item.currency}'."
    return True, None


def validate_fin_analyze_fundamental_claim(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate a fundamental numerical claim against EvidenceBundle without promoting restricted items."""
    del policy
    matched_ids = [r.evidence_id for r in claim.evidence_refs]
    if claim.claimed_value is None:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="valid",
            issues=[],
            matched_evidence_ids=matched_ids,
        )

    canonical_metric = _resolve_fundamental_metric(claim)
    if canonical_metric is None:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="unresolved",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("no_metric", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="unresolved_fundamental_metric",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    message="Could not unambiguously identify a fundamental metric for numerical claim.",
                    action="downgrade_confidence",
                )
            ],
            matched_evidence_ids=matched_ids,
        )

    if claim.evidence_refs:
        candidates = [
            bundle.items[r.evidence_id]
            for r in claim.evidence_refs
            if r.evidence_id in bundle.items
            and bundle.items[r.evidence_id].metric.lower() == canonical_metric.lower()
        ]
    else:
        candidates = [
            it
            for it in bundle.items.values()
            if it.metric.lower() == canonical_metric.lower()
            and (claim.subject is None or it.subject.lower() == claim.subject.lower())
        ]

    if not candidates:
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="unresolved",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("no_evidence", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="no_supporting_fundamental_evidence",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    message=f"No evidence item found for fundamental metric '{canonical_metric}'.",
                    action="downgrade_confidence",
                )
            ],
            matched_evidence_ids=matched_ids,
        )

    conflicting_set = set(bundle.conflicting_ids)
    non_conflicting = [it for it in candidates if it.evidence_id not in conflicting_set]
    if not non_conflicting:
        c_ids = [it.evidence_id for it in candidates]
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="rejected",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("conflict", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="conflicting_fundamental_evidence",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=c_ids,
                    message=f"All candidate evidence for '{canonical_metric}' is in conflicting_ids.",
                    action="reject_claim",
                )
            ],
            matched_evidence_ids=c_ids,
        )

    non_null = [it for it in non_conflicting if it.value is not None and it.tier != "unknown"]
    if not non_null:
        m_ids = [it.evidence_id for it in non_conflicting]
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="rejected",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("missing_val", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="missing_value_not_zero",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=m_ids,
                    message=f"Evidence for '{canonical_metric}' is missing (None); cannot support numeric value {claim.claimed_value}.",
                    action="reject_claim",
                )
            ],
            matched_evidence_ids=m_ids,
        )

    tf_matched = [it for it in non_null if _timeframe_matches(claim, it)]
    if not tf_matched:
        tf_ids = [it.evidence_id for it in non_null]
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="rejected",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("period", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="fundamental_period_mismatch",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=tf_ids,
                    message=f"Claimed period/timeframe does not match supplied evidence for '{canonical_metric}'.",
                    action="reject_claim",
                )
            ],
            matched_evidence_ids=tf_ids,
        )

    dim_matched: list[EvidenceItem] = []
    dim_errors: list[str] = []
    for it in tf_matched:
        ok, err = _unit_and_currency_compatible(claim, it)
        if ok:
            dim_matched.append(it)
        elif err:
            dim_errors.append(err)

    if not dim_matched:
        d_ids = [it.evidence_id for it in tf_matched]
        return ClaimValidationResult(
            claim_id=claim.claim_id,
            status="rejected",
            issues=[
                ValidationIssue(
                    issue_id=_make_issue_id("dim", claim.claim_id),
                    validator_id="fin_fundamental_trace",
                    rule_code="fundamental_unit_or_currency_mismatch",
                    severity="warning",
                    affected_claim_ids=[claim.claim_id],
                    affected_evidence_ids=d_ids,
                    message=dim_errors[0] if dim_errors else "Unit or currency mismatch.",
                    action="reject_claim",
                )
            ],
            matched_evidence_ids=d_ids,
        )

    claimed = float(claim.claimed_value)
    accepted_set = set(bundle.accepted_ids)
    unverified_set = set(bundle.unverified_ids)

    def _is_unverified(it: EvidenceItem) -> bool:
        return (
            it.tier == "interpretation"
            or it.verification_status == "unverified"
            or it.evidence_id in unverified_set
        )

    eligible_dim = [it for it in dim_matched if not _is_unverified(it)]
    unverified_dim = [it for it in dim_matched if _is_unverified(it)]

    if eligible_dim:
        # Prefer accepted_ids over restricted-freshness items regardless of bundle insertion order.
        ordered_eligible = [
            *[it for it in eligible_dim if it.evidence_id in accepted_set],
            *[it for it in eligible_dim if it.evidence_id not in accepted_set],
        ]
        for it in ordered_eligible:
            if not isinstance(it.value, (int, float)) or isinstance(it.value, bool):
                continue
            obs = float(it.value)
            same_sign = (claimed > 0 and obs > 0) or (claimed < 0 and obs < 0) or (claimed == 0 and obs == 0)
            if same_sign and abs(claimed - obs) <= 1e-6:
                prov_kind = "deterministic_calc" if it.tier == "deterministic_calc" else "provider_observation"
                if it.evidence_id in accepted_set:
                    return ClaimValidationResult(
                        claim_id=claim.claim_id,
                        status="valid",
                        issues=[],
                        matched_evidence_ids=[it.evidence_id],
                    )
                assess = bundle.assessments.get(it.evidence_id)
                freshness = assess.freshness_status if assess is not None else "unknown"
                return ClaimValidationResult(
                    claim_id=claim.claim_id,
                    status="valid_with_disclosure",
                    issues=[
                        ValidationIssue(
                            issue_id=_make_issue_id("restricted", claim.claim_id, it.evidence_id),
                            validator_id="fin_fundamental_trace",
                            rule_code="traceable_restricted_evidence",
                            severity="warning",
                            affected_claim_ids=[claim.claim_id],
                            affected_evidence_ids=[it.evidence_id],
                            message=(
                                f"Value matches {prov_kind} '{it.evidence_id}' but freshness='{freshness}' "
                                "(restricted contextual evidence, not a verified fact)."
                            ),
                            action="downgrade_confidence",
                        )
                    ],
                    matched_evidence_ids=[it.evidence_id],
                )
        mismatch_pool = ordered_eligible
    else:
        for it in unverified_dim:
            if not isinstance(it.value, (int, float)) or isinstance(it.value, bool):
                continue
            obs = float(it.value)
            same_sign = (claimed > 0 and obs > 0) or (claimed < 0 and obs < 0) or (claimed == 0 and obs == 0)
            if same_sign and abs(claimed - obs) <= 1e-6:
                return ClaimValidationResult(
                    claim_id=claim.claim_id,
                    status="unresolved",
                    issues=[
                        ValidationIssue(
                            issue_id=_make_issue_id("unverified", claim.claim_id, it.evidence_id),
                            validator_id="fin_fundamental_trace",
                            rule_code="unverified_calculation_lineage",
                            severity="warning",
                            affected_claim_ids=[claim.claim_id],
                            affected_evidence_ids=[it.evidence_id],
                            message=(
                                f"Value matches unverified {it.tier} '{it.evidence_id}' with incomplete "
                                "calculation lineage; cannot substantiate factual claim."
                            ),
                            action="downgrade_confidence",
                        )
                    ],
                    matched_evidence_ids=[],
                )
        mismatch_pool = unverified_dim

    # Check whether failure was a sign mismatch vs magnitude mismatch
    sign_mismatch = any(
        isinstance(it.value, (int, float))
        and not isinstance(it.value, bool)
        and (
            (claimed > 0 and float(it.value) < 0)
            or (claimed < 0 and float(it.value) > 0)
            or ((claimed == 0) != (float(it.value) == 0))
        )
        for it in mismatch_pool
    )
    rule_code = "fundamental_sign_mismatch" if sign_mismatch else "fundamental_magnitude_mismatch"
    fail_ids = [it.evidence_id for it in mismatch_pool]
    return ClaimValidationResult(
        claim_id=claim.claim_id,
        status="rejected",
        issues=[
            ValidationIssue(
                issue_id=_make_issue_id(rule_code, claim.claim_id),
                validator_id="fin_fundamental_trace",
                rule_code=rule_code,
                severity="critical",
                affected_claim_ids=[claim.claim_id],
                affected_evidence_ids=fail_ids,
                message=f"Claimed value {claimed} for '{canonical_metric}' contradicts supplied evidence ({rule_code}).",
                action="reject_claim",
            )
        ],
        matched_evidence_ids=fail_ids,
    )


_FIN_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])([+-]?\d[\d,]*(?:\.\d+)?)\s*(%|pp\b|percentage points?\b)?", re.I)
_CONF_RANK: dict[str, int] = {"Low": 1, "Medium": 2, "High": 3}
_CONF_BY_RANK: dict[int, str] = {1: "Low", 2: "Medium", 3: "High"}


def _resolve_alias_from_text(text: str) -> str | None:
    low = text.strip().lower()
    if low in _METRIC_ALIASES:
        return _METRIC_ALIASES[low]
    for alias in _SORTED_ALIAS_KEYS:
        if re.search(rf"(?<![a-z0-9_]){re.escape(alias)}(?![a-z0-9_])", low):
            return _METRIC_ALIASES[alias]
    return None


def extract_fin_analyze_claims(
    out: FinancialAnalysis,
    bundle: EvidenceBundle,
) -> list[GeneratedClaim]:
    """Extract supported fundamental numerical claims from FinancialAnalysis.metrics_analysis."""
    claims: list[GeneratedClaim] = []
    for idx, note in enumerate(out.metrics_analysis):
        reported = (note.reported or "").strip()
        if not reported:
            continue
        canonical_metric = _resolve_alias_from_text(note.metric) or _resolve_alias_from_text(reported)
        if canonical_metric is None:
            continue

        primary_text = _COMPARATIVE_SPLIT_RE.split(reported, maxsplit=1)[0]
        primary_periods = {tok.upper() for tok in _PERIOD_TOKEN_RE.findall(primary_text)}
        all_periods = {tok.upper() for tok in _PERIOD_TOKEN_RE.findall(reported)}
        if len(primary_periods) > 1 or (not primary_periods and len(all_periods) > 1):
            continue

        year_matches = list(_YEAR_RE.finditer(primary_text))
        year_spans = [(m.start(), m.end()) for m in year_matches]
        non_year_nums = [
            m
            for m in _FIN_NUM_RE.finditer(primary_text)
            if not any(m.start(1) >= ys and m.end(1) <= ye for ys, ye in year_spans)
        ]
        if len(non_year_nums) != 1:
            continue

        num_match = non_year_nums[0]
        try:
            claimed_value = float(num_match.group(1).replace(",", ""))
        except ValueError:
            continue
        raw_unit = (num_match.group(2) or "").lower()
        claimed_unit = (
            "pp"
            if ("pp" in raw_unit or "percentage point" in raw_unit)
            else ("%" if "%" in raw_unit else None)
        )

        primary_years = {m.group(1) for m in year_matches}
        timeframe: str | None = None
        if len(primary_periods) == 1 and len(primary_years) == 1:
            timeframe = f"{next(iter(primary_periods))}_{next(iter(primary_years))}"

        cid_digest = hashlib.sha256(f"{idx}|{note.metric}|{reported}".encode()).hexdigest()[:12]
        claims.append(
            GeneratedClaim(
                claim_id=f"fin_metric[{idx}]:{cid_digest}",
                field_path=f"metrics_analysis[{idx}].reported",
                claim_type="numerical",
                causality_kind="observation",
                is_core=False,
                is_ambiguous=False,
                is_hypothesis=False,
                text=reported[:2000],
                subject=bundle.context.symbol,
                metric=canonical_metric,
                claimed_value=claimed_value,
                claimed_unit=claimed_unit,
                timeframe=timeframe,
                evidence_refs=[],
            )
        )
    return claims


def _merge_validation_reports(
    shared_report: SharedValidationReport,
    shared_claims: list[GeneratedClaim],
    custom_claims: list[GeneratedClaim],
    custom_results: list[ClaimValidationResult],
) -> SharedValidationReport:
    if not custom_results:
        return shared_report

    custom_paths = {c.field_path for c in custom_claims}
    superseded_ids = {
        c.claim_id
        for c in shared_claims
        if c.field_path in custom_paths and c.is_ambiguous and c.claim_type == "general"
    }

    kept_results = [r for r in shared_report.claim_results if r.claim_id not in superseded_ids]
    claim_results = [*kept_results, *custom_results]
    accepted_ids: list[str] = []
    rejected_ids: list[str] = []
    unresolved_ids: list[str] = []
    issues: list[ValidationIssue] = []

    for res in claim_results:
        if res.status in ("valid", "valid_with_disclosure"):
            accepted_ids.append(res.claim_id)
        elif res.status == "rejected":
            rejected_ids.append(res.claim_id)
        elif res.status == "unresolved":
            unresolved_ids.append(res.claim_id)
        issues.extend(res.issues)

    overall_status: ResponseValidationStatus = "valid"
    if rejected_ids or shared_report.overall_status == "rejected":
        overall_status = "rejected"
    elif (
        unresolved_ids
        or any(r.status == "valid_with_disclosure" for r in claim_results)
        or issues
    ):
        overall_status = "valid_with_warnings"

    prohibits_high = (
        overall_status == "rejected"
        or bool(rejected_ids)
        or any(r.status == "valid_with_disclosure" for r in claim_results)
        or any(i.action == "downgrade_confidence" for i in issues)
    )

    return shared_report.model_copy(
        update={
            "overall_status": overall_status,
            "claim_results": claim_results,
            "accepted_claim_ids": accepted_ids,
            "rejected_claim_ids": rejected_ids,
            "unresolved_claim_ids": unresolved_ids,
            "issues": issues,
            "prohibits_high_confidence": prohibits_high,
        }
    )


_BS_ANOMALY_RE = re.compile(
    r"^Balance-sheet integrity anomaly for (([A-Za-z0-9]+)\s+(\d{4})\s+\((\d{4}-\d{2}-\d{2})\)):\s+accountingEquationValid=False\b"
)


def _build_balance_sheet_anomaly_issues(
    bundle: EvidenceBundle,
    claim_results: list[ClaimValidationResult],
) -> list[ValidationIssue]:
    """Build at most one statement-level ValidationIssue per failed balance-sheet period relied upon by claims."""
    failed_periods: list[tuple[str, str, str]] = []
    seen_labels: set[str] = set()
    for disc in bundle.disclosures:
        m = _BS_ANOMALY_RE.match(disc)
        if not m:
            continue
        p_label, fp, fy, pend = m.group(1), m.group(2), m.group(3), m.group(4)
        if p_label in seen_labels:
            continue
        seen_labels.add(p_label)
        failed_periods.append((p_label, f"{fp}_{fy}:{pend}", disc))

    if not failed_periods:
        return []

    issues: list[ValidationIssue] = []
    for p_label, tf_key, disc in failed_periods:
        affected_claims: list[str] = []
        affected_eids: list[str] = []
        for res in claim_results:
            if res.status not in ("valid", "valid_with_disclosure"):
                continue
            matched_bs_eids: list[str] = []
            for eid in res.matched_evidence_ids:
                it = bundle.items.get(eid)
                if it is None:
                    continue
                if it.category == "balance_sheet" and it.timeframe is not None and tf_key in it.timeframe:
                    if eid not in matched_bs_eids:
                        matched_bs_eids.append(eid)
                for rel_id in it.related_evidence_ids:
                    rel_it = bundle.items.get(rel_id)
                    if (
                        rel_it is not None
                        and rel_it.category == "balance_sheet"
                        and rel_it.timeframe is not None
                        and tf_key in rel_it.timeframe
                        and rel_id not in matched_bs_eids
                    ):
                        matched_bs_eids.append(rel_id)
            if matched_bs_eids:
                if res.claim_id not in affected_claims:
                    affected_claims.append(res.claim_id)
                for eid in matched_bs_eids:
                    if eid not in affected_eids:
                        affected_eids.append(eid)
        if affected_claims:
            issues.append(
                ValidationIssue(
                    issue_id=_make_issue_id("bs_integrity", p_label),
                    validator_id="fin_balance_integrity",
                    rule_code="balance_sheet_integrity_anomaly",
                    severity="warning",
                    affected_claim_ids=affected_claims,
                    affected_evidence_ids=affected_eids,
                    message=disc[:500],
                    action="downgrade_confidence",
                )
            )
    return issues


def evaluate_fin_analyze_output(
    out: FinancialAnalysis,
    prepared: FinAnalyzeAdapterResult,
) -> tuple[FinancialAnalysis, list[str], SharedValidationReport]:
    """Run shared + FIN_ANALYZE fundamental validation, apply confidence governance, and return report."""
    bundle = prepared.evidence_bundle
    shared_claims, _parse_diags = parse_claims(out, bundle, FIN_ANALYZE_POLICY)
    shared_numeric_paths = {
        c.field_path
        for c in shared_claims
        if c.claim_type == "numerical" and c.claimed_value is not None
    }

    shared_report = validate_generated_claims(
        out,
        bundle,
        FIN_ANALYZE_POLICY,
        extra_validators=[("fin_fundamental", validate_fin_analyze_fundamental_claim)],
    )

    custom_claims = [
        c
        for c in extract_fin_analyze_claims(out, bundle)
        if c.field_path not in shared_numeric_paths
    ]
    custom_results = [
        validate_fin_analyze_fundamental_claim(c, bundle, FIN_ANALYZE_POLICY)
        for c in custom_claims
    ]
    merged_report = _merge_validation_reports(shared_report, shared_claims, custom_claims, custom_results)

    bs_anomaly_issues = _build_balance_sheet_anomaly_issues(bundle, merged_report.claim_results)
    if bs_anomaly_issues:
        new_status: ResponseValidationStatus = (
            "rejected" if merged_report.overall_status == "rejected" else "valid_with_warnings"
        )
        merged_report = merged_report.model_copy(
            update={
                "overall_status": new_status,
                "issues": [*merged_report.issues, *bs_anomaly_issues],
                "prohibits_high_confidence": True,
            }
        )

    fundamental_results: list[ClaimValidationResult] = [
        *custom_results,
        *[
            r
            for r in shared_report.claim_results
            if any(i.validator_id == "fin_fundamental_trace" for i in r.issues)
            or (
                r.status == "valid"
                and any(c.claim_id == r.claim_id and c.field_path in shared_numeric_paths for c in shared_claims)
            )
        ],
    ]
    has_rejected_fundamental = any(r.status == "rejected" for r in fundamental_results)
    has_restricted_fundamental = any(
        r.status == "valid_with_disclosure"
        and any(i.rule_code == "traceable_restricted_evidence" for i in r.issues)
        for r in fundamental_results
    )

    warnings: list[str] = []
    for issue in merged_report.issues:
        if issue.severity == "critical" or issue.action == "reject_claim":
            warnings.append(f"[{issue.rule_code}] {issue.message}")
    for issue in bs_anomaly_issues:
        warnings.append(f"[{issue.rule_code}] {issue.message}")
    if has_restricted_fundamental:
        warnings.append(
            "Fundamental claims matched restricted evidence with unknown observation freshness; "
            "confidence cannot be High."
        )

    current_rank = _CONF_RANK.get(out.confidence, 2)
    target_rank = current_rank
    if merged_report.overall_status == "rejected" or has_rejected_fundamental:
        target_rank = min(target_rank, _CONF_RANK["Low"])
        warnings.append("Post-generation validation rejected one or more financial claims.")
    elif has_restricted_fundamental or merged_report.prohibits_high_confidence:
        target_rank = min(target_rank, _CONF_RANK["Medium"])

    governed_conf = _CONF_BY_RANK[target_rank]
    updated = out.model_copy(update={"confidence": governed_conf}) if governed_conf != out.confidence else out
    return updated, list(dict.fromkeys(warnings)), merged_report


def validate_fin_analyze_output(
    out: FinancialAnalysis,
    prepared: FinAnalyzeAdapterResult,
) -> tuple[FinancialAnalysis, list[str]]:
    """Run shared + FIN_ANALYZE fundamental validation and apply confidence governance."""
    updated, warnings, _report = evaluate_fin_analyze_output(out, prepared)
    return updated, warnings
