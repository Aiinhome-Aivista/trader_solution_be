"""Representative synthetic verification for the FIN_ANALYZE composer & validation pipeline (Phase 2D.2c.12)."""

from __future__ import annotations

import inspect
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from app.intelligence.contracts.common import ProvenanceRef
from app.intelligence.contracts.context import ContextSpec
from app.intelligence.contracts.evidence import (
    CompletenessReport,
    EvidenceBundle,
    EvidenceItem,
    EvidenceQualityAssessment,
)
from app.intelligence.contracts.post_validation import GeneratedClaim
from app.intelligence.validation import FIN_ANALYZE_POLICY
from app.schemas.ai_insights import FinancialAnalysis, FinancialRequest, MetricNote
from app.schemas.fundamentals import (
    BalanceSheetPeriod,
    CashFlowPeriod,
    CompanyProfileResponse,
    FinancialRatioPeriod,
    FinancialSummaryResponse,
    IncomeStatementPeriod,
)
from app.services.ai import financial, runtime
from app.services.ai.adapters import (
    FinAnalyzeAdapterResult,
    prepare_fin_analyze_prompt,
    validate_fin_analyze_fundamental_claim,
    validate_fin_analyze_output,
)

NOW_S = int(time.time())


def _make_synthetic_summary(
    *,
    symbol: str = "AAPL",
    country: str | None = "US",
    exchange: str | None = "NASDAQ",
    currency: str = "USD",
    period_type: str = "annual",
    periods: list[tuple[int, str, str]] | None = None,
) -> FinancialSummaryResponse:
    rows = periods or [(2025, "FY", "2025-12-31"), (2024, "FY", "2024-12-31")]
    return FinancialSummaryResponse(
        profile=CompanyProfileResponse(
            symbol=symbol,
            companyName=f"{symbol} Synthetic Corp",
            country=country,
            exchange=exchange,
            currency=currency,
            source="synthetic_fmp",
            updatedAt=NOW_S,
        ),
        periodType=period_type,  # type: ignore[arg-type]
        income=[
            IncomeStatementPeriod(
                periodEndDate=pend,
                fiscalYear=yr,
                fiscalPeriod=fp,
                currency=currency,
                source="synthetic_fmp",
                fetchedAt=NOW_S,
                totalRevenue=1000.0 if yr == 2025 else 900.0,
                costOfRevenue=600.0 if yr == 2025 else 550.0,
                grossProfit=400.0 if yr == 2025 else 350.0,
                totalOperatingExpenses=100.0 if yr == 2025 else 95.0,
                operatingIncome=300.0 if yr == 2025 else 250.0,
                netIncome=200.0 if yr == 2025 else 180.0,
                dilutedEps=None,
                netIncomeGrowthPct=-10.0,
            )
            for yr, fp, pend in rows
        ],
        balance=[
            BalanceSheetPeriod(
                periodEndDate=pend,
                fiscalYear=yr,
                fiscalPeriod=fp,
                currency=currency,
                source="synthetic_fmp",
                fetchedAt=NOW_S,
                cashAndEquivalents=150.0,
                totalAssets=2000.0,
                totalLiabilities=800.0,
                totalEquity=1200.0,
                totalDebt=400.0,
                debtToEquity=0.33,
            )
            for yr, fp, pend in rows
        ],
        cashflow=[
            CashFlowPeriod(
                periodEndDate=pend,
                fiscalYear=yr,
                fiscalPeriod=fp,
                currency=currency,
                source="synthetic_fmp",
                fetchedAt=NOW_S,
                operatingCashFlow=250.0,
                capitalExpenditures=-70.0,
                freeCashFlow=180.0,
                investingCashFlow=-90.0,
                financingCashFlow=-40.0,
            )
            for yr, fp, pend in rows
        ],
        ratios=[
            FinancialRatioPeriod(
                periodEndDate=pend,
                fiscalYear=yr,
                fiscalPeriod=fp,
                currency=currency,
                source="synthetic_fmp",
                fetchedAt=NOW_S,
                grossMargin=40.0,
                operatingMargin=30.0,
                netMargin=20.0,
                debtToEquity=0.33,
            )
            for yr, fp, pend in rows
        ],
        source="synthetic_fmp",
        fetchedAt=NOW_S,
    )


def _prepare(summary: FinancialSummaryResponse, *, eligible: bool = False) -> FinAnalyzeAdapterResult:
    data, _w, _ts = financial.context(summary)
    prep = prepare_fin_analyze_prompt(
        summary,
        task_prompt=financial.FIN_ANALYZE_TASK_PROMPT,
        schema_hint=financial.FIN_ANALYZE_SCHEMA_HINT,
        derived_rows=data["derived_by_code"],
    )
    if eligible:
        eb = prep.evidence_bundle.model_copy(
            update={"accepted_ids": list(prep.evidence_bundle.items.keys())}
        )
        return prep.model_copy(update={"evidence_bundle": eb})
    return prep


def _fa(
    notes: list[MetricNote],
    *,
    summary: str = "Financial health summary.",
    confidence: str = "High",
) -> FinancialAnalysis:
    return FinancialAnalysis(
        overall_assessment="Strong",
        summary=summary,
        metrics_analysis=notes,
        confidence=confidence,  # type: ignore[arg-type]
    )


# ---- A. Correctly grounded claims ----
def test_grounded_multi_metric_claims_accepted() -> None:
    prep_us = _prepare(_make_synthetic_summary(), eligible=True)
    out = _fa(
        [
            MetricNote(metric="totalRevenue", reported="FY 2025 revenue was $1000.0.", interpretation="Solid."),
            MetricNote(metric="grossProfit", reported="FY 2025 gross profit was $400.0.", interpretation="Healthy."),
            MetricNote(metric="totalAssets", reported="FY 2025 total assets were $2000.0.", interpretation="Large base."),
            MetricNote(metric="capitalExpenditures", reported="FY 2025 capex was -70.0.", interpretation="Disciplined."),
            MetricNote(metric="netIncomeGrowthPct", reported="FY 2025 net income growth was -10.0%.", interpretation="Softer."),
            MetricNote(metric="operatingMargin", reported="FY 2025 operating margin was 30.0%.", interpretation="Resilient."),
        ],
        confidence="High",
    )
    res_out, warns = validate_fin_analyze_output(out, prep_us)
    assert res_out.confidence == "High"
    assert warns == []


def test_inr_currency_grounded_claim_accepted() -> None:
    prep_in = _prepare(
        _make_synthetic_summary(symbol="TCS.NS", country="IN", exchange="NSE", currency="INR"),
        eligible=True,
    )
    out = _fa([MetricNote(metric="totalRevenue", reported="FY 2025 revenue was ₹1000.0.", interpretation="Stable.")])
    res_out, warns = validate_fin_analyze_output(out, prep_in)
    assert res_out.confidence == "High"
    assert warns == []


# ---- B. Metric identity ----
def test_metric_identity_does_not_cross_validate() -> None:
    prep = _prepare(_make_synthetic_summary(), eligible=True)
    # Claiming revenue value (1000.0) under grossProfit (400.0) must fail
    out = _fa([MetricNote(metric="grossProfit", reported="FY 2025 gross profit was $1000.0.", interpretation="Wrong.")])
    res_out, warns = validate_fin_analyze_output(out, prep)
    assert res_out.confidence == "Low"
    assert any("fundamental_magnitude_mismatch" in w for w in warns)


# ---- C. Financial value integrity ----
def test_value_sign_tolerance_and_pp_integrity() -> None:
    prep = _prepare(_make_synthetic_summary(), eligible=True)
    eb = prep.evidence_bundle

    # Within 1e-6 tolerance passes
    c_tol = GeneratedClaim(
        claim_id="c:tol",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        text="FY 2025 gross margin was 40.0000005%",
        metric="grossMargin",
        claimed_value=40.0000005,
        claimed_unit="%",
    )
    assert validate_fin_analyze_fundamental_claim(c_tol, eb, FIN_ANALYZE_POLICY).status == "valid"

    # Outside tolerance rejected
    c_out = c_tol.model_copy(update={"claimed_value": 40.1})
    assert validate_fin_analyze_fundamental_claim(c_out, eb, FIN_ANALYZE_POLICY).status == "rejected"

    # Sign flip rejected
    c_neg = c_tol.model_copy(update={"claimed_value": -40.0})
    assert validate_fin_analyze_fundamental_claim(c_neg, eb, FIN_ANALYZE_POLICY).issues[0].rule_code == "fundamental_sign_mismatch"

    # % vs pp rejected
    c_pp = c_tol.model_copy(update={"claimed_value": 40.0, "claimed_unit": "pp"})
    assert validate_fin_analyze_fundamental_claim(c_pp, eb, FIN_ANALYZE_POLICY).status == "rejected"


# ---- D. Reporting-period integrity ----
def test_reporting_period_isolation() -> None:
    prep_q1 = _prepare(
        _make_synthetic_summary(period_type="quarterly", periods=[(2025, "Q1", "2025-03-31")]),
        eligible=True,
    )
    prep_ttm = _prepare(
        _make_synthetic_summary(period_type="annual", periods=[(2025, "TTM", "2025-12-31")]),
        eligible=True,
    )
    prep_fy = _prepare(_make_synthetic_summary(), eligible=True)

    # FY 2024 vs FY 2025 (2024 revenue is 900.0, not 1000.0)
    out_2024_bad = _fa([MetricNote(metric="totalRevenue", reported="FY 2024 revenue was $1000.0.", interpretation="Wrong year.")])
    assert validate_fin_analyze_output(out_2024_bad, prep_fy)[0].confidence == "Low"

    out_2024_ok = _fa([MetricNote(metric="totalRevenue", reported="FY 2024 revenue was $900.0.", interpretation="Correct year.")])
    assert validate_fin_analyze_output(out_2024_ok, prep_fy)[0].confidence == "High"

    # Q2 vs Q1 rejected
    assert validate_fin_analyze_output(
        _fa([MetricNote(metric="totalRevenue", reported="Q2 2025 revenue was $1000.0.", interpretation="Wrong qtr.")]),
        prep_q1,
    )[0].confidence == "Low"

    # TTM vs FY rejected
    assert validate_fin_analyze_output(
        _fa([MetricNote(metric="totalRevenue", reported="FY 2025 revenue was $1000.0.", interpretation="Wrong period.")]),
        prep_ttm,
    )[0].confidence == "Low"


# ---- E. Currency and unit integrity ----
def test_currency_mismatch_rejected() -> None:
    prep_us = _prepare(_make_synthetic_summary(currency="USD"), eligible=True)
    out_eur = _fa([MetricNote(metric="totalRevenue", reported="FY 2025 revenue was 1000.0 EUR.", interpretation="Wrong ccy.")])
    res_out, warns = validate_fin_analyze_output(out_eur, prep_us)
    assert res_out.confidence == "Low"
    assert any("fundamental_unit_or_currency_mismatch" in w for w in warns)

    out_inr = _fa([MetricNote(metric="totalRevenue", reported="FY 2025 revenue was ₹1000.0.", interpretation="Wrong ccy.")])
    assert validate_fin_analyze_output(out_inr, prep_us)[0].confidence == "Low"


# ---- F. Evidence quality ----
def test_restricted_missing_and_conflicting_evidence() -> None:
    prep_rest = _prepare(_make_synthetic_summary(), eligible=False)
    out_ok = _fa([MetricNote(metric="grossMargin", reported="FY 2025 gross margin was 40.0%.", interpretation="Restricted.")])
    res_rest, warns_rest = validate_fin_analyze_output(out_ok, prep_rest)
    assert res_rest.confidence == "Medium"
    assert len(warns_rest) == 1

    # Missing value (dilutedEps is None) must never match 0
    out_eps = _fa([MetricNote(metric="dilutedEps", reported="FY 2025 diluted eps was 0.", interpretation="Invalid zero.")])
    res_eps, warns_eps = validate_fin_analyze_output(out_eps, prep_rest)
    assert res_eps.confidence == "Low"
    assert any("missing_value_not_zero" in w for w in warns_eps)

    # Conflicting evidence -> Low
    eb_conf = prep_rest.evidence_bundle.model_copy(
        update={"conflicting_ids": list(prep_rest.evidence_bundle.items.keys())}
    )
    res_conf, warns_conf = validate_fin_analyze_output(
        out_ok, prep_rest.model_copy(update={"evidence_bundle": eb_conf})
    )
    assert res_conf.confidence == "Low"
    assert any("conflicting_fundamental_evidence" in w for w in warns_conf)

    # Empty bundle -> no false rejection
    eb_empty = EvidenceBundle(
        context=ContextSpec(market="US", asset_class="equities", resolution_status="resolved"),
        completeness=CompletenessReport(status="empty"),
    )
    res_empty, warns_empty = validate_fin_analyze_output(
        _fa([]), prep_rest.model_copy(update={"evidence_bundle": eb_empty})
    )
    assert res_empty.confidence == "High"
    assert warns_empty == []


# ---- G. Mixed FinancialAnalysis output ----
def test_mixed_output_preserves_shared_and_fundamental_findings() -> None:
    prep_rest = _prepare(_make_synthetic_summary(), eligible=False)
    mixed = _fa(
        [
            MetricNote(metric="totalRevenue", reported="FY 2025 revenue was $1000.0.", interpretation="Solid."),
            MetricNote(metric="grossMargin", reported="FY 2025 gross margin was -40.0%.", interpretation="Wrong sign."),
        ],
        summary="Revenue will likely rise next quarter.",
        confidence="High",
    )
    res_out, warns = validate_fin_analyze_output(mixed, prep_rest)
    assert res_out.confidence == "Low"
    assert any("unsupported_prediction" in w for w in warns)
    assert any("fundamental_sign_mismatch" in w for w in warns)
    assert len(warns) == len(set(warns))


# ---- Service-level E2E & Legacy isolation ----
def test_financial_analyze_e2e_and_legacy_isolation() -> None:
    s = _make_synthetic_summary(
        periods=[(2025, "FY", "2025-12-31"), (2024, "FY", "2024-12-31"), (2023, "FY", "2023-12-31")]
    )
    fake_cache: dict = {}
    body = FinancialRequest(symbol="AAPL", period="annual", limit=5, regenerate=False)
    fake_user = SimpleNamespace(id=1)
    llm_text = json.dumps(
        {
            "overall_assessment": "Strong",
            "summary": "Healthy margins.",
            "strengths": [],
            "risks": [],
            "metrics_analysis": [
                {"metric": "grossMargin", "reported": "FY 2025 gross margin was 40.0%.", "interpretation": "Stable."}
            ],
            "missing_data": [],
            "confidence": "High",
        }
    )

    with (
        patch.object(financial.fs, "get_summary", return_value=s),
        patch.object(runtime, "check_budget"),
        patch.object(runtime, "record"),
        patch.object(
            runtime,
            "get_llm",
            return_value=SimpleNamespace(
                chat=lambda *_a, **_kw: SimpleNamespace(
                    text=llm_text, model="fake-model", provider="fake", completion_tokens=40
                )
            ),
        ),
        patch.object(runtime, "cache_get", side_effect=lambda k: fake_cache.get(k)),
        patch.object(runtime, "cache_set", side_effect=lambda k, v, _t: fake_cache.__setitem__(k, v)),
    ):
        env_comp = financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
        assert env_comp.result["confidence"] == env_comp.meta.confidence == "Medium"
        assert env_comp.meta.cached is False

        env_leg = financial.analyze(None, fake_user, body, use_composer=False)  # type: ignore[arg-type]
        assert env_leg.result["confidence"] == env_leg.meta.confidence == "High"
        assert len(fake_cache) == 2

    assert inspect.signature(financial.analyze).parameters["use_composer"].default is False
    assert "use_composer" not in inspect.getsource(financial.ask)


# ---- Phase 2D.2c.13 Regression Tests ----
def test_cost_of_revenue_and_total_operating_expenses_grounded() -> None:
    s = _make_synthetic_summary()
    ctx, _warns, _fetched = financial.context(s)
    inc_2025 = ctx["income_statement"][0]
    assert inc_2025["costOfRevenue"] == 600.0
    assert inc_2025["totalOperatingExpenses"] == 100.0

    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    out = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Costs tracked.",
        metrics_analysis=[
            MetricNote(metric="costOfRevenue", reported="FY 2025 cost of revenue was $600.0.", interpretation="OK."),
            MetricNote(metric="cogs", reported="FY 2024 COGS was $550.0.", interpretation="OK."),
            MetricNote(
                metric="totalOperatingExpenses",
                reported="FY 2025 total operating expenses were $100.0.",
                interpretation="OK.",
            ),
            MetricNote(metric="opex", reported="FY 2024 opex was $95.0.", interpretation="OK."),
        ],
        confidence="High",
    )
    validated, _warns = validate_fin_analyze_output(out, prep)
    assert validated.confidence == "Medium"
    assert prep.evidence_bundle.items[
        next(
            k
            for k, v in prep.evidence_bundle.items.items()
            if v.metric == "costOfRevenue" and "FY_2025" in (v.timeframe or "")
        )
    ].unit == "USD"


def test_missing_cost_of_revenue_not_synthesized() -> None:
    s = _make_synthetic_summary()
    s.income[0].costOfRevenue = None
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    claim = GeneratedClaim(
        claim_id="c_missing_cogs",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 cost of revenue was $0.0.",
        subject="AAPL",
        claimed_value=0.0,
        timeframe="FY_2025",
    )
    bundle_2025 = prep.evidence_bundle.model_copy(
        update={
            "items": {
                k: v
                for k, v in prep.evidence_bundle.items.items()
                if v.metric == "costOfRevenue" and "FY_2025" in (v.timeframe or "")
            }
        }
    )
    res = validate_fin_analyze_fundamental_claim(claim, bundle_2025, FIN_ANALYZE_POLICY)
    assert res.status == "rejected"
    assert res.issues[0].rule_code == "missing_value_not_zero"


def test_net_profit_margin_alias_and_cross_match_isolation() -> None:
    s = _make_synthetic_summary()
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")

    # Accepted against netMargin (20.0% in FY 2025), not grossMargin (40.0%) or operatingMargin (30.0%)
    valid_claim = GeneratedClaim(
        claim_id="c_npm_ok",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 net profit margin was 20.0%.",
        subject="AAPL",
        claimed_value=20.0,
        claimed_unit="%",
        timeframe="FY_2025",
    )
    res_ok = validate_fin_analyze_fundamental_claim(valid_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_ok.status == "valid_with_disclosure"
    assert prep.evidence_bundle.items[res_ok.matched_evidence_ids[0]].metric == "netMargin"

    # Must NOT match grossMargin (40.0%) or operatingMargin (30.0%)
    for wrong_val in (40.0, 30.0):
        bad_claim = GeneratedClaim(
            claim_id=f"c_npm_bad_{wrong_val}",
            field_path="metrics_analysis[0].reported",
            claim_type="numerical",
            causality_kind="observation",
            text=f"FY 2025 net profit margin was {wrong_val}%.",
            subject="AAPL",
            claimed_value=wrong_val,
            claimed_unit="%",
            timeframe="FY_2025",
        )
        res_bad = validate_fin_analyze_fundamental_claim(bad_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
        assert res_bad.status == "rejected"
        assert res_bad.issues[0].rule_code == "fundamental_magnitude_mismatch"


def test_scale_mismatch_and_missing_scale_fail_safely() -> None:
    s = _make_synthetic_summary()
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")

    # Explicit unit scale ("USD thousands" vs "USD millions" vs raw "USD") must fail safely
    for unit_label in ("USD thousands", "USD millions"):
        scaled_unit_claim = GeneratedClaim(
            claim_id=f"c_scale_{unit_label}",
            field_path="metrics_analysis[0].reported",
            claim_type="numerical",
            causality_kind="observation",
            text=f"FY 2025 total revenue was 1000.0 {unit_label}.",
            subject="AAPL",
            claimed_value=1000.0,
            claimed_unit=unit_label,
            timeframe="FY_2025",
        )
        res = validate_fin_analyze_fundamental_claim(scaled_unit_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
        assert res.status == "rejected"
        assert res.issues[0].rule_code == "fundamental_unit_or_currency_mismatch"

    # Scaled numerical claim without scale metadata (e.g. 1.0 million vs 1000.0 raw) must fail safely
    scaled_num_claim = GeneratedClaim(
        claim_id="c_scale_num",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 total revenue was $1.0 million.",
        subject="AAPL",
        claimed_value=1.0,
        timeframe="FY_2025",
    )
    res_num = validate_fin_analyze_fundamental_claim(scaled_num_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_num.status == "rejected"
    assert res_num.issues[0].rule_code == "fundamental_magnitude_mismatch"


# ---- Phase 2D.2c.17 Regression Tests ----
def test_balance_sheet_accounting_equation_states() -> None:
    # 1. Passing check
    s_pass = _make_synthetic_summary()
    for b in s_pass.balance:
        b.accountingEquationValid = True
        b.equationDiff = 0.0
    prep_pass = prepare_fin_analyze_prompt(s_pass, task_prompt="t", schema_hint="s")
    assert not any("integrity anomaly" in d.lower() for d in prep_pass.evidence_bundle.disclosures)
    assert any("accountingEquationValid=True" in d for d in prep_pass.evidence_bundle.diagnostics)
    # Passing accounting equation must not promote unknown-freshness evidence to accepted_ids
    assert prep_pass.evidence_bundle.accepted_ids == []

    # 2. Failing check (only FY 2025 fails, FY 2024 passes)
    s_fail = _make_synthetic_summary()
    s_fail.balance[0].accountingEquationValid = False
    s_fail.balance[0].equationDiff = 250.0
    s_fail.balance[1].accountingEquationValid = True
    s_fail.balance[1].equationDiff = 0.0
    prep_fail = prepare_fin_analyze_prompt(s_fail, task_prompt="t", schema_hint="s")
    anomaly_disclosures = [d for d in prep_fail.evidence_bundle.disclosures if "integrity anomaly" in d.lower()]
    # Statement-level only: exactly 1 disclosure for the 1 failing period, not 11 per metric
    assert len(anomaly_disclosures) == 1
    assert "FY 2025 (2025-12-31)" in anomaly_disclosures[0]
    assert "equationDiff=250.0" in anomaly_disclosures[0]
    assert "accountingEquationValid=False" in anomaly_disclosures[0]
    assert any(
        "FY 2025 (2025-12-31)" in d and "accountingEquationValid=False" in d
        for d in prep_fail.evidence_bundle.diagnostics
    )

    # 3. Unavailable check (None)
    s_unk = _make_synthetic_summary()
    for b in s_unk.balance:
        b.accountingEquationValid = None
        b.equationDiff = None
    prep_unk = prepare_fin_analyze_prompt(s_unk, task_prompt="t", schema_hint="s")
    assert not any("integrity anomaly" in d.lower() for d in prep_unk.evidence_bundle.disclosures)
    assert any("accountingEquationValid=None (unknown)" in d for d in prep_unk.evidence_bundle.diagnostics)
    assert not any("accountingEquationValid=True" in d for d in prep_unk.evidence_bundle.diagnostics)

    # 4. Composition hashes differ across pass / fail / unknown states (cache-safe)
    hashes = {
        prep_pass.composed_prompt.composition_hash,
        prep_fail.composed_prompt.composition_hash,
        prep_unk.composed_prompt.composition_hash,
    }
    assert len(hashes) == 3

    # 5. Fundamental claim matching and confidence behavior remain unchanged when equation fails
    claim = GeneratedClaim(
        claim_id="c_ta_fail_eq",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 total assets were $2000.0.",
        subject="AAPL",
        claimed_value=2000.0,
        timeframe="FY_2025",
    )
    res_claim = validate_fin_analyze_fundamental_claim(claim, prep_fail.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_claim.status == "valid_with_disclosure"

    out = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Assets reported.",
        metrics_analysis=[
            MetricNote(metric="totalAssets", reported="FY 2025 total assets were $2000.0.", interpretation="Checked.")
        ],
        confidence="High",
    )
    validated, _warns = validate_fin_analyze_output(out, prep_fail)
    assert validated.confidence == "Medium"


def test_missing_balance_sheet_fields_stay_unavailable_in_enrich_balance() -> None:
    from app.services import fundamentals_service as fs

    periods = fs._enrich_balance(
        [
            {
                "periodEndDate": "2025-12-31",
                "fiscalYear": 2025,
                "fiscalPeriod": "FY",
                "currency": "USD",
                "source": "synthetic",
                "fetchedAt": NOW_S,
                "totalAssets": 2000.0,
                "totalLiabilities": 800.0,
                "totalEquity": None,
            }
        ]
    )
    assert periods[0].accountingEquationValid is None
    assert periods[0].equationDiff is None


# ---- Phase 2D.2c.18 Regression Tests ----
def _prep_with_accepted_bs(s: FinancialSummaryResponse) -> FinAnalyzeAdapterResult:
    """Helper returning FinAnalyzeAdapterResult with balance_sheet items marked accepted (fresh) to isolate BS anomaly governance."""
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    bs_ids = [eid for eid, it in prep.evidence_bundle.items.items() if it.category == "balance_sheet" and it.value is not None]
    bundle = prep.evidence_bundle.model_copy(
        update={"accepted_ids": [*prep.evidence_bundle.accepted_ids, *bs_ids]}
    )
    return prep.model_copy(update={"evidence_bundle": bundle})


def test_bs_anomaly_governance_matrix() -> None:
    from app.services.ai.adapters.financial_adapter import evaluate_fin_analyze_output

    # 1. Failed equation (FY 2025) + matching BS claim for same period (FY 2025), with accepted_ids to isolate anomaly downgrade
    s_fail = _make_synthetic_summary()
    s_fail.balance[0].accountingEquationValid = False
    s_fail.balance[0].equationDiff = 250.0
    s_fail.balance[1].accountingEquationValid = True
    s_fail.balance[1].equationDiff = 0.0
    prep_acc = _prep_with_accepted_bs(s_fail)

    out_same = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Assets reviewed.",
        metrics_analysis=[
            MetricNote(metric="totalAssets", reported="FY 2025 total assets were $2000.0.", interpretation="Checked.")
        ],
        confidence="High",
    )
    upd_same, warns_same, rep_same = evaluate_fin_analyze_output(out_same, prep_acc)
    bs_issues = [i for i in rep_same.issues if i.rule_code == "balance_sheet_integrity_anomaly"]
    assert len(bs_issues) == 1
    assert bs_issues[0].action == "downgrade_confidence"
    assert "FY 2025 (2025-12-31)" in bs_issues[0].message
    assert len(bs_issues[0].affected_claim_ids) == 1
    assert rep_same.prohibits_high_confidence is True
    assert upd_same.confidence == "Medium"
    assert any("balance_sheet_integrity_anomaly" in w for w in warns_same)
    # Public response schema serialization unchanged
    assert set(upd_same.model_dump().keys()) == {
        "overall_assessment",
        "summary",
        "strengths",
        "risks",
        "metrics_analysis",
        "missing_data",
        "confidence",
    }

    # 2. Failed equation (FY 2025) + matching BS claim for DIFFERENT period (FY 2024) -> no anomaly penalty
    out_diff_p = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Prior period assets reviewed.",
        metrics_analysis=[
            MetricNote(metric="totalAssets", reported="FY 2024 total assets were $2000.0.", interpretation="Checked.")
        ],
        confidence="High",
    )
    upd_diff_p, warns_diff_p, rep_diff_p = evaluate_fin_analyze_output(out_diff_p, prep_acc)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_diff_p.issues)
    assert upd_diff_p.confidence == "High"
    assert not any("balance_sheet_integrity_anomaly" in w for w in warns_diff_p)

    # 3. Failed equation + income-statement-only claim -> no BS anomaly penalty
    prep_fail = prepare_fin_analyze_prompt(s_fail, task_prompt="t", schema_hint="s")
    out_inc = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Revenue reviewed.",
        metrics_analysis=[
            MetricNote(metric="totalRevenue", reported="FY 2025 total revenue was $1000.0.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_inc, warns_inc, rep_inc = evaluate_fin_analyze_output(out_inc, prep_fail)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_inc.issues)
    assert not any("balance_sheet_integrity_anomaly" in w for w in warns_inc)
    assert upd_inc.confidence == "Medium"  # restricted freshness still caps High -> Medium

    # 4. Failed equation + cash-flow-only claim -> no BS anomaly penalty
    out_cf = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Cash flow reviewed.",
        metrics_analysis=[
            MetricNote(metric="operatingCashFlow", reported="FY 2025 operating cash flow was $280.0.", interpretation="OK.")
        ],
        confidence="High",
    )
    _upd_cf, warns_cf, rep_cf = evaluate_fin_analyze_output(out_cf, prep_fail)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_cf.issues)
    assert not any("balance_sheet_integrity_anomaly" in w for w in warns_cf)

    # 5. Failed equation + no generated claims -> preserve existing confidence
    out_empty = FinancialAnalysis(
        overall_assessment="Strong",
        summary="No figures cited.",
        metrics_analysis=[],
        confidence="High",
    )
    upd_empty, warns_empty, rep_empty = evaluate_fin_analyze_output(out_empty, prep_fail)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_empty.issues)
    assert not any("balance_sheet_integrity_anomaly" in w for w in warns_empty)
    assert upd_empty.confidence == "High"

    # 6. Passing equation + matching BS claim -> no anomaly penalty, no promotion
    s_pass = _make_synthetic_summary()
    for b in s_pass.balance:
        b.accountingEquationValid = True
        b.equationDiff = 0.0
    prep_pass = prepare_fin_analyze_prompt(s_pass, task_prompt="t", schema_hint="s")
    upd_pass, _w, rep_pass = evaluate_fin_analyze_output(out_same, prep_pass)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_pass.issues)
    assert upd_pass.confidence == "Medium"  # restricted freshness, never promoted

    # 7. Unavailable equation (None) + matching BS claim -> no failure penalty, unavailable diagnostic preserved
    s_unk = _make_synthetic_summary()
    for b in s_unk.balance:
        b.accountingEquationValid = None
        b.equationDiff = None
    prep_unk = prepare_fin_analyze_prompt(s_unk, task_prompt="t", schema_hint="s")
    assert any("accountingEquationValid=None (unknown)" in d for d in prep_unk.evidence_bundle.diagnostics)
    _upd_unk, _w, rep_unk = evaluate_fin_analyze_output(out_same, prep_unk)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_unk.issues)

    # 8 & 9. Multiple failed periods with claims in only one period + multiple claims in same period -> 1 issue total
    s_both = _make_synthetic_summary()
    s_both.balance[0].accountingEquationValid = False
    s_both.balance[0].equationDiff = 250.0
    s_both.balance[1].accountingEquationValid = False
    s_both.balance[1].equationDiff = 100.0
    prep_both = _prep_with_accepted_bs(s_both)
    out_multi_2025 = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Balance sheet reviewed.",
        metrics_analysis=[
            MetricNote(metric="totalAssets", reported="FY 2025 total assets were $2000.0.", interpretation="A."),
            MetricNote(metric="totalLiabilities", reported="FY 2025 total liabilities were $800.0.", interpretation="L."),
        ],
        confidence="High",
    )
    upd_multi, _w, rep_multi = evaluate_fin_analyze_output(out_multi_2025, prep_both)
    multi_issues = [i for i in rep_multi.issues if i.rule_code == "balance_sheet_integrity_anomaly"]
    assert len(multi_issues) == 1
    assert "FY 2025 (2025-12-31)" in multi_issues[0].message
    assert len(multi_issues[0].affected_claim_ids) == 2
    assert upd_multi.confidence == "Medium"

    # 10 & 11. Rejected claim still forces Low even when equation also fails
    out_rej = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Bad figure.",
        metrics_analysis=[
            MetricNote(metric="totalAssets", reported="FY 2025 total assets were $9999.0.", interpretation="Wrong.")
        ],
        confidence="High",
    )
    upd_rej, _w, rep_rej = evaluate_fin_analyze_output(out_rej, prep_fail)
    assert rep_rej.overall_status == "rejected"
    assert upd_rej.confidence == "Low"

    # 12. Confidence never increases as a result of anomaly processing
    for start_conf in ("Medium", "Low"):
        out_low = out_same.model_copy(update={"confidence": start_conf})
        upd_low, _w, _rep = evaluate_fin_analyze_output(out_low, prep_acc)
        assert upd_low.confidence == start_conf


# ---- Phase 2D.2c.20 Regression Tests ----
def _make_calculated_summary() -> FinancialSummaryResponse:
    s = _make_synthetic_summary()
    for inc in s.income:
        inc.ebitda = 350.0 if inc.fiscalYear == 2025 else 300.0
        inc.ebit = 300.0 if inc.fiscalYear == 2025 else 250.0
        inc.interestExpense = 30.0 if inc.fiscalYear == 2025 else 25.0
        inc.dilutedEps = 2.0 if inc.fiscalYear == 2025 else 1.8
    for bal in s.balance:
        bal.totalCurrentAssets = 600.0
        bal.totalCurrentLiabilities = 300.0
        bal.inventory = 150.0
        bal.totalDebt = 400.0
        bal.netDebt = 250.0
        bal.currentRatio = 2.0
        bal.debtToEquity = 0.33
    s.ratios = [
        FinancialRatioPeriod(
            periodEndDate=inc.periodEndDate,
            fiscalYear=inc.fiscalYear,
            fiscalPeriod=inc.fiscalPeriod,
            currency="USD",
            source="Calculated",
            fetchedAt=NOW_S,
            grossMargin=40.0,
            operatingMargin=30.0,
            netMargin=20.0,
            roa=10.0,
            roe=16.67,
            roic=20.69,
            currentRatio=2.0,
            quickRatio=1.5,
            debtToEquity=0.33,
            netDebtToEbitda=0.71,
            interestCoverage=10.0,
            peRatio=50.0 if idx == 0 else None,
            pbRatio=2.5 if idx == 0 else None,
            psRatio=3.0 if idx == 0 else None,
            evToEbitda=9.29 if idx == 0 else None,
            fcfYield=4.0 if idx == 0 else None,
        )
        for idx, inc in enumerate(s.income)
    ]
    return s


def test_calculated_ratio_lineage_and_classification() -> None:
    s = _make_calculated_summary()
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    items = prep.evidence_bundle.items

    def _find(cat: str, metric: str, fy: int = 2025):
        return next(
            it
            for it in items.values()
            if it.category == cat and it.metric == metric and f"FY_{fy}" in (it.timeframe or "")
        )

    def _dep_metrics(it: EvidenceItem) -> set[tuple[str, str, str]]:
        return {
            (items[rid].category, items[rid].metric, items[rid].timeframe or "")
            for rid in it.related_evidence_ids
        }

    # 1 & 2. currentRatio and debtToEquity (Calculated) -> deterministic_calc, derived, CalculationMeta, BS inputs
    cr = _find("financial_ratios", "currentRatio", 2025)
    assert cr.tier == "deterministic_calc"
    assert cr.verification_status == "derived"
    assert cr.calculation is not None
    assert cr.calculation.formula_id == "fundamentals_service.compute_ratios.currentRatio"
    assert cr.evidence_id not in cr.related_evidence_ids
    assert _dep_metrics(cr) == {
        ("balance_sheet", "totalCurrentAssets", cr.timeframe or ""),
        ("balance_sheet", "totalCurrentLiabilities", cr.timeframe or ""),
    }

    dte = _find("financial_ratios", "debtToEquity", 2025)
    assert dte.tier == "deterministic_calc"
    assert dte.verification_status == "derived"
    assert _dep_metrics(dte) == {
        ("balance_sheet", "totalDebt", dte.timeframe or ""),
        ("balance_sheet", "totalEquity", dte.timeframe or ""),
    }

    # 4. roa, roe, roic preserve both BS and IS dependencies
    roa = _find("financial_ratios", "roa", 2025)
    assert _dep_metrics(roa) == {
        ("income_statement", "netIncome", roa.timeframe or ""),
        ("balance_sheet", "totalAssets", roa.timeframe or ""),
    }
    roe = _find("financial_ratios", "roe", 2025)
    assert _dep_metrics(roe) == {
        ("income_statement", "netIncome", roe.timeframe or ""),
        ("balance_sheet", "totalEquity", roe.timeframe or ""),
    }
    roic = _find("financial_ratios", "roic", 2025)
    assert _dep_metrics(roic) == {
        ("income_statement", "operatingIncome", roic.timeframe or ""),
        ("balance_sheet", "totalEquity", roic.timeframe or ""),
        ("balance_sheet", "totalDebt", roic.timeframe or ""),
        ("balance_sheet", "cashAndEquivalents", roic.timeframe or ""),
    }

    # 5. netDebtToEbitda and evToEbitda preserve their statement dependencies
    nd_eb = _find("financial_ratios", "netDebtToEbitda", 2025)
    assert _dep_metrics(nd_eb) == {
        ("balance_sheet", "netDebt", nd_eb.timeframe or ""),
        ("income_statement", "ebitda", nd_eb.timeframe or ""),
    }
    ev_eb = _find("financial_ratios", "evToEbitda", 2025)
    assert _dep_metrics(ev_eb) == {
        ("balance_sheet", "netDebt", ev_eb.timeframe or ""),
        ("income_statement", "ebitda", ev_eb.timeframe or ""),
    }

    # 6. pbRatio links to available BS evidence without inventing profile evidence IDs
    pb = _find("financial_ratios", "pbRatio", 2025)
    assert _dep_metrics(pb) == {("balance_sheet", "totalEquity", pb.timeframe or "")}

    # 9. Same metric across different fiscal periods never shares dependency IDs
    roa_2024 = _find("financial_ratios", "roa", 2024)
    assert set(roa.related_evidence_ids).isdisjoint(set(roa_2024.related_evidence_ids))


def test_provider_reported_ratio_and_missing_inputs_do_not_fabricate_lineage() -> None:
    # 8. Independently provider-reported ratios (source != "Calculated") preserve provider_observation semantics
    s_prov = _make_synthetic_summary()
    prep_prov = prepare_fin_analyze_prompt(s_prov, task_prompt="t", schema_hint="s")
    gm_prov = next(
        it
        for it in prep_prov.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "grossMargin"
    )
    assert gm_prov.tier == "provider_observation"
    assert gm_prov.verification_status == "provider_reported"
    assert gm_prov.calculation is None
    assert gm_prov.related_evidence_ids == []

    # 10. Missing balance-sheet evidence does not create fabricated dependencies or provider-reported status
    s_missing = _make_calculated_summary()
    s_missing.balance = []
    prep_missing = prepare_fin_analyze_prompt(s_missing, task_prompt="t", schema_hint="s")
    pb_missing = next(
        it
        for it in prep_missing.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pb_missing.tier == "interpretation"
    assert pb_missing.verification_status == "unverified"
    assert pb_missing.calculation is None
    assert pb_missing.related_evidence_ids == []


def test_ratio_balance_sheet_anomaly_propagation_and_duplicate_determinism() -> None:
    from app.services.ai.adapters.financial_adapter import evaluate_fin_analyze_output

    s = _make_calculated_summary()
    s.balance[0].accountingEquationValid = False
    s.balance[0].equationDiff = 250.0
    s.balance[1].accountingEquationValid = True
    s.balance[1].equationDiff = 0.0
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")

    # Mark all non-null items accepted to isolate BS anomaly propagation from unknown-freshness downgrade
    acc_ids = [eid for eid, it in prep.evidence_bundle.items.items() if it.value is not None]
    prep_acc = prep.model_copy(
        update={"evidence_bundle": prep.evidence_bundle.model_copy(update={"accepted_ids": acc_ids})}
    )

    # 3 & 11. roa (complete-lineage ratio only in financial_ratios) propagates failed BS period anomaly;
    # quickRatio (missing unmapped balance_sheet.inventory) is unresolved with unverified_calculation_lineage
    out_roa = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="ROA reviewed.",
        metrics_analysis=[
            MetricNote(metric="roa", reported="FY 2025 ROA was 10.0%.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_roa, warns_roa, rep_roa = evaluate_fin_analyze_output(out_roa, prep_acc)
    assert upd_roa.confidence == "Medium"
    assert any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_roa.issues)
    assert any("balance_sheet_integrity_anomaly" in w for w in warns_roa)

    out_qr = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Liquidity reviewed.",
        metrics_analysis=[
            MetricNote(metric="quickRatio", reported="FY 2025 quick ratio was 1.5.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_qr, _warns_qr, rep_qr = evaluate_fin_analyze_output(out_qr, prep_acc)
    assert upd_qr.confidence == "Medium"
    assert any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_qr.issues)

    # 7. Income-only ratio (grossMargin) does NOT inherit BS anomaly
    out_gm = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Margin reviewed.",
        metrics_analysis=[
            MetricNote(metric="grossMargin", reported="FY 2025 gross margin was 40.0%.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_gm, warns_gm, rep_gm = evaluate_fin_analyze_output(out_gm, prep_acc)
    assert upd_gm.confidence == "High"
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_gm.issues)
    assert not any("balance_sheet_integrity_anomaly" in w for w in warns_gm)

    # 12. Passing BS period (FY 2024) on roa -> no anomaly penalty
    out_roa_2024 = FinancialAnalysis(
        overall_assessment="Strong",
        summary="Prior ROA reviewed.",
        metrics_analysis=[
            MetricNote(metric="roa", reported="FY 2024 ROA was 10.0%.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_roa_2024, _w, rep_roa_2024 = evaluate_fin_analyze_output(out_roa_2024, prep_acc)
    assert upd_roa_2024.confidence == "High"
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_roa_2024.issues)

    # 14. Duplicate currentRatio: even if balance_sheet.currentRatio is None, financial_ratios.currentRatio still propagates
    s_dup = _make_calculated_summary()
    s_dup.balance[0].accountingEquationValid = False
    s_dup.balance[0].equationDiff = 250.0
    s_dup.balance[0].currentRatio = None
    prep_dup = prepare_fin_analyze_prompt(s_dup, task_prompt="t", schema_hint="s")
    acc_dup = [eid for eid, it in prep_dup.evidence_bundle.items.items() if it.value is not None]
    prep_dup_acc = prep_dup.model_copy(
        update={"evidence_bundle": prep_dup.evidence_bundle.model_copy(update={"accepted_ids": acc_dup})}
    )
    out_cr = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Current ratio reviewed.",
        metrics_analysis=[
            MetricNote(metric="currentRatio", reported="FY 2025 current ratio was 2.0.", interpretation="OK.")
        ],
        confidence="High",
    )
    upd_cr, _w, rep_cr = evaluate_fin_analyze_output(out_cr, prep_dup_acc)
    assert upd_cr.confidence == "Medium"
    assert any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_cr.issues)


# ---- Phase 2D.2c.21 Regression Tests ----
def test_incomplete_calculation_lineage_classification_and_anomaly_failsafe() -> None:
    from app.services.ai.adapters.financial_adapter import evaluate_fin_analyze_output

    # 1 & 2. Partial lineage: roa has balance_sheet.totalAssets, but income_statement.netIncome is None
    s_partial = _make_calculated_summary()
    s_partial.income[0].netIncome = None
    s_partial.balance[0].accountingEquationValid = False
    s_partial.balance[0].equationDiff = 250.0
    prep_partial = prepare_fin_analyze_prompt(s_partial, task_prompt="t", schema_hint="s")
    items = prep_partial.evidence_bundle.items

    roa_2025 = next(
        it
        for it in items.values()
        if it.category == "financial_ratios" and it.metric == "roa" and "FY_2025" in (it.timeframe or "")
    )
    assert roa_2025.tier == "interpretation"
    assert roa_2025.verification_status == "unverified"
    assert roa_2025.calculation is None
    assert "income_statement.netIncome" in roa_2025.missing_fields
    assert len(roa_2025.related_evidence_ids) == 1
    assert items[roa_2025.related_evidence_ids[0]].category == "balance_sheet"
    assert items[roa_2025.related_evidence_ids[0]].metric == "totalAssets"
    assert any("Incomplete calculation lineage" in d for d in prep_partial.evidence_bundle.disclosures)
    assert roa_2025.evidence_id in prep_partial.evidence_bundle.unverified_ids
    assert roa_2025.evidence_id not in prep_partial.evidence_bundle.accepted_ids

    # 7. Partial lineage does NOT enter accepted_claim_ids; unresolved_calculation_lineage downgrades confidence
    acc_ids = [
        eid
        for eid, it in items.items()
        if it.value is not None and it.verification_status != "unverified"
    ]
    prep_partial_acc = prep_partial.model_copy(
        update={"evidence_bundle": prep_partial.evidence_bundle.model_copy(update={"accepted_ids": acc_ids})}
    )
    out_roa = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="ROA reviewed.",
        metrics_analysis=[MetricNote(metric="roa", reported="FY 2025 ROA was 10.0%.", interpretation="OK.")],
        confidence="High",
    )
    upd_roa, _w, rep_roa = evaluate_fin_analyze_output(out_roa, prep_partial_acc)
    assert upd_roa.confidence == "Medium"
    assert any(i.rule_code == "unverified_calculation_lineage" for i in rep_roa.issues)
    assert not any(c_id.startswith("fin_metric[0]") for c_id in rep_roa.accepted_claim_ids)

    # 8. Partial lineage containing NO BS dependency (netMargin with totalRevenue=None, only netIncome present)
    s_no_bs = _make_calculated_summary()
    s_no_bs.income[0].totalRevenue = None
    s_no_bs.balance[0].accountingEquationValid = False
    s_no_bs.balance[0].equationDiff = 250.0
    prep_no_bs = prepare_fin_analyze_prompt(s_no_bs, task_prompt="t", schema_hint="s")
    nm_2025 = next(
        it
        for it in prep_no_bs.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "netMargin" and "FY_2025" in (it.timeframe or "")
    )
    assert nm_2025.tier == "interpretation"
    assert nm_2025.verification_status == "unverified"
    assert len(nm_2025.related_evidence_ids) == 1
    assert prep_no_bs.evidence_bundle.items[nm_2025.related_evidence_ids[0]].category == "income_statement"
    out_nm = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="Net margin reviewed.",
        metrics_analysis=[MetricNote(metric="netMargin", reported="FY 2025 net margin was 20.0%.", interpretation="OK.")],
        confidence="High",
    )
    _upd_nm, _w, rep_nm = evaluate_fin_analyze_output(out_nm, prep_no_bs)
    assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_nm.issues)

    # 3 & 10 & 11. Empty input IDs (roe when both netIncome and totalAssets/totalEquity missing) -> never provider_reported
    s_empty = _make_calculated_summary()
    s_empty.income[0].netIncome = None
    s_empty.balance[0].totalEquity = None
    prep_empty = prepare_fin_analyze_prompt(s_empty, task_prompt="t", schema_hint="s")
    roe_empty = next(
        it
        for it in prep_empty.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "roe" and "FY_2025" in (it.timeframe or "")
    )
    assert roe_empty.tier == "interpretation"
    assert roe_empty.verification_status == "unverified"
    assert roe_empty.related_evidence_ids == []
    assert roe_empty.calculation is None

    # 4 & 6. Missing value for Calculated and Provider-reported -> unknown / unverified
    s_null_calc = _make_calculated_summary()
    s_null_calc.ratios[0].roa = None
    prep_null_calc = prepare_fin_analyze_prompt(s_null_calc, task_prompt="t", schema_hint="s")
    roa_null = next(
        it
        for it in prep_null_calc.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "roa" and "FY_2025" in (it.timeframe or "")
    )
    assert roa_null.tier == "unknown"
    assert roa_null.verification_status == "unverified"
    assert roa_null.value is None

    s_null_prov = _make_synthetic_summary()
    s_null_prov.ratios[0].roa = None
    prep_null_prov = prepare_fin_analyze_prompt(s_null_prov, task_prompt="t", schema_hint="s")
    roa_prov_null = next(
        it
        for it in prep_null_prov.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "roa" and "FY_2025" in (it.timeframe or "")
    )
    assert roa_prov_null.tier == "unknown"
    assert roa_prov_null.verification_status == "unverified"
    assert roa_prov_null.value is None

    # 9. Different-period dependency is never linked (FY 2025 missing totalEquity does NOT link FY 2024 totalEquity)
    assert all("FY_2025" in (prep_empty.evidence_bundle.items[rid].timeframe or "") for rid in roe_empty.related_evidence_ids)


# ---- Phase 2D.2c.23 Regression Tests ----
def test_evidence_eligibility_enforcement_matrix() -> None:
    from app.services.ai.adapters.financial_adapter import evaluate_fin_analyze_output

    s = _make_calculated_summary()
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    roa_item = next(
        it
        for it in prep.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "roa" and "FY_2025" in (it.timeframe or "")
    )

    # 1. Complete accepted deterministic calculation remains valid
    bundle_acc = prep.evidence_bundle.model_copy(update={"accepted_ids": [roa_item.evidence_id]})
    claim_roa = GeneratedClaim(
        claim_id="c_roa_1",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 ROA was 10.0%.",
        subject="AAPL",
        claimed_value=10.0,
        claimed_unit="%",
        timeframe="FY_2025",
    )
    res_acc = validate_fin_analyze_fundamental_claim(claim_roa, bundle_acc, FIN_ANALYZE_POLICY)
    assert res_acc.status == "valid"
    assert res_acc.matched_evidence_ids == [roa_item.evidence_id]

    # 2. Complete deterministic calculation with unknown freshness remains valid_with_disclosure
    res_unk = validate_fin_analyze_fundamental_claim(claim_roa, prep.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_unk.status == "valid_with_disclosure"
    assert res_unk.issues[0].rule_code == "traceable_restricted_evidence"

    # 3. Complete provider observation with unknown freshness retains existing behavior
    rev_claim = GeneratedClaim(
        claim_id="c_rev_1",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 total revenue was $1000.0.",
        subject="AAPL",
        claimed_value=1000.0,
        timeframe="FY_2025",
    )
    res_rev = validate_fin_analyze_fundamental_claim(rev_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_rev.status == "valid_with_disclosure"
    assert res_rev.issues[0].rule_code == "traceable_restricted_evidence"

    # 4 & 5 & 7. Partial & empty calculated lineage matching exact value -> unresolved, not in accepted_claim_ids
    s_part = _make_calculated_summary()
    s_part.income[0].netIncome = None
    prep_part = prepare_fin_analyze_prompt(s_part, task_prompt="t", schema_hint="s")
    res_part = validate_fin_analyze_fundamental_claim(claim_roa, prep_part.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_part.status == "unresolved"
    assert res_part.issues[0].rule_code == "unverified_calculation_lineage"
    assert res_part.matched_evidence_ids == []

    s_emp = _make_calculated_summary()
    s_emp.income[0].netIncome = None
    s_emp.balance[0].totalAssets = None
    prep_emp = prepare_fin_analyze_prompt(s_emp, task_prompt="t", schema_hint="s")
    res_emp = validate_fin_analyze_fundamental_claim(claim_roa, prep_emp.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_emp.status == "unresolved"
    assert res_emp.issues[0].rule_code == "unverified_calculation_lineage"
    assert res_emp.matched_evidence_ids == []

    # 6. Incomplete calculated evidence with numerical mismatch cannot support the claim
    bad_roa = claim_roa.model_copy(update={"claimed_value": 99.0, "text": "FY 2025 ROA was 99.0%."})
    res_bad = validate_fin_analyze_fundamental_claim(bad_roa, prep_part.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_bad.status == "rejected"
    assert res_bad.issues[0].rule_code == "fundamental_magnitude_mismatch"

    # 8 & 9 & 10. Eligible vs incomplete ordering independence + no fallback on eligible mismatch
    part_roa_item = next(
        it
        for it in prep_part.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "roa" and "FY_2025" in (it.timeframe or "")
    )
    elig_roa = roa_item.model_copy(update={"evidence_id": "elig:roa:2025", "value": 10.0})
    # Incomplete first, eligible second
    items_inc_first = {part_roa_item.evidence_id: part_roa_item, elig_roa.evidence_id: elig_roa}
    b_inc_first = prep_part.evidence_bundle.model_copy(
        update={
            "items": items_inc_first,
            "accepted_ids": [elig_roa.evidence_id],
            "unverified_ids": [part_roa_item.evidence_id],
        }
    )
    res_inc_first = validate_fin_analyze_fundamental_claim(claim_roa, b_inc_first, FIN_ANALYZE_POLICY)
    assert res_inc_first.status == "valid"
    assert res_inc_first.matched_evidence_ids == [elig_roa.evidence_id]

    # Eligible first, incomplete second
    items_elig_first = {elig_roa.evidence_id: elig_roa, part_roa_item.evidence_id: part_roa_item}
    b_elig_first = b_inc_first.model_copy(update={"items": items_elig_first})
    res_elig_first = validate_fin_analyze_fundamental_claim(claim_roa, b_elig_first, FIN_ANALYZE_POLICY)
    assert res_elig_first.status == "valid"
    assert res_elig_first.matched_evidence_ids == [elig_roa.evidence_id]

    # 10. Eligible value (12.0) mismatches claim (10.0) while incomplete value (10.0) matches -> must NOT fall back
    elig_mismatch = elig_roa.model_copy(update={"value": 12.0})
    b_no_fallback = b_inc_first.model_copy(
        update={"items": {part_roa_item.evidence_id: part_roa_item, elig_mismatch.evidence_id: elig_mismatch}}
    )
    res_no_fb = validate_fin_analyze_fundamental_claim(claim_roa, b_no_fallback, FIN_ANALYZE_POLICY)
    assert res_no_fb.status == "rejected"
    assert res_no_fb.issues[0].rule_code == "fundamental_magnitude_mismatch"

    # 13 & 14. Complete calculated ratio propagates failed BS anomaly; incomplete does NOT become accepted
    s_fail = _make_calculated_summary()
    s_fail.balance[0].accountingEquationValid = False
    s_fail.balance[0].equationDiff = 250.0
    prep_fail = prepare_fin_analyze_prompt(s_fail, task_prompt="t", schema_hint="s")
    acc_fail = [eid for eid, it in prep_fail.evidence_bundle.items.items() if it.value is not None]
    prep_fail_acc = prep_fail.model_copy(
        update={"evidence_bundle": prep_fail.evidence_bundle.model_copy(update={"accepted_ids": acc_fail})}
    )
    out_roa = FinancialAnalysis(
        overall_assessment="Mixed",
        summary="ROA reviewed.",
        metrics_analysis=[MetricNote(metric="roa", reported="FY 2025 ROA was 10.0%.", interpretation="OK.")],
        confidence="High",
    )
    upd_comp, _w, rep_comp = evaluate_fin_analyze_output(out_roa, prep_fail_acc)
    assert upd_comp.confidence == "Medium"
    assert any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_comp.issues)
    assert len(rep_comp.accepted_claim_ids) >= 1


# ---- Phase 2D.2c.25 Regression Tests ----
def test_quick_ratio_and_interest_coverage_lineage_completion() -> None:
    # --- quickRatio ---
    # 1. Inventory present with all inputs -> complete deterministic_calc
    s_qr = _make_calculated_summary()
    prep_qr = prepare_fin_analyze_prompt(s_qr, task_prompt="t", schema_hint="s")
    items_qr = prep_qr.evidence_bundle.items
    qr_2025 = next(
        it
        for it in items_qr.values()
        if it.category == "financial_ratios" and it.metric == "quickRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert qr_2025.tier == "deterministic_calc"
    assert qr_2025.verification_status == "derived"
    assert qr_2025.calculation is not None
    assert {
        (items_qr[rid].category, items_qr[rid].metric, items_qr[rid].timeframe)
        for rid in qr_2025.related_evidence_ids
    } == {
        ("balance_sheet", "totalCurrentAssets", qr_2025.timeframe),
        ("balance_sheet", "inventory", qr_2025.timeframe),
        ("balance_sheet", "totalCurrentLiabilities", qr_2025.timeframe),
    }
    # 4. Wrong-period inventory: no cross-period dependency
    assert all("FY_2025" in (items_qr[rid].timeframe or "") for rid in qr_2025.related_evidence_ids)

    # 5. Generated claim matching complete quickRatio -> eligible validation
    qr_claim = GeneratedClaim(
        claim_id="c_qr_complete",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 quick ratio was 1.5.",
        subject="AAPL",
        claimed_value=1.5,
        timeframe="FY_2025",
    )
    b_qr_acc = prep_qr.evidence_bundle.model_copy(update={"accepted_ids": [qr_2025.evidence_id]})
    assert validate_fin_analyze_fundamental_claim(qr_claim, b_qr_acc, FIN_ANALYZE_POLICY).status == "valid"

    # 2 & 6. Inventory missing (None) -> incomplete lineage, unresolved under Phase 2D.2c.23
    s_no_inv = _make_calculated_summary()
    s_no_inv.balance[0].inventory = None
    prep_no_inv = prepare_fin_analyze_prompt(s_no_inv, task_prompt="t", schema_hint="s")
    qr_no_inv = next(
        it
        for it in prep_no_inv.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "quickRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert qr_no_inv.tier == "interpretation"
    assert qr_no_inv.verification_status == "unverified"
    assert qr_no_inv.calculation is None
    assert "balance_sheet.inventory" in qr_no_inv.missing_fields
    res_qr_no_inv = validate_fin_analyze_fundamental_claim(qr_claim, prep_no_inv.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_qr_no_inv.status == "unresolved"
    assert res_qr_no_inv.issues[0].rule_code == "unverified_calculation_lineage"

    # 3. Inventory present, totalCurrentAssets missing -> incomplete lineage
    s_no_ca = _make_calculated_summary()
    s_no_ca.balance[0].totalCurrentAssets = None
    prep_no_ca = prepare_fin_analyze_prompt(s_no_ca, task_prompt="t", schema_hint="s")
    qr_no_ca = next(
        it
        for it in prep_no_ca.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "quickRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert qr_no_ca.tier == "interpretation"
    assert qr_no_ca.verification_status == "unverified"
    assert "balance_sheet.totalCurrentAssets" in qr_no_ca.missing_fields

    # --- interestCoverage ---
    # 7 & 11 & 12. EBIT present -> references EBIT evidence ID (same period), eligible validation
    ic_2025 = next(
        it
        for it in items_qr.values()
        if it.category == "financial_ratios" and it.metric == "interestCoverage" and "FY_2025" in (it.timeframe or "")
    )
    assert ic_2025.tier == "deterministic_calc"
    assert ic_2025.verification_status == "derived"
    assert {
        (items_qr[rid].category, items_qr[rid].metric, items_qr[rid].timeframe)
        for rid in ic_2025.related_evidence_ids
    } == {
        ("income_statement", "ebit", ic_2025.timeframe),
        ("income_statement", "interestExpense", ic_2025.timeframe),
    }
    ic_claim = GeneratedClaim(
        claim_id="c_ic_complete",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 interest coverage was 10.0.",
        subject="AAPL",
        claimed_value=10.0,
        timeframe="FY_2025",
    )
    b_ic_acc = prep_qr.evidence_bundle.model_copy(update={"accepted_ids": [ic_2025.evidence_id]})
    assert validate_fin_analyze_fundamental_claim(ic_claim, b_ic_acc, FIN_ANALYZE_POLICY).status == "valid"

    # 8. EBIT absent, operatingIncome present -> references operatingIncome, no fabricated ebit ID
    s_op_fallback = _make_calculated_summary()
    s_op_fallback.income[0].ebit = None
    prep_op_fb = prepare_fin_analyze_prompt(s_op_fallback, task_prompt="t", schema_hint="s")
    items_op = prep_op_fb.evidence_bundle.items
    ic_op = next(
        it
        for it in items_op.values()
        if it.category == "financial_ratios" and it.metric == "interestCoverage" and "FY_2025" in (it.timeframe or "")
    )
    assert ic_op.tier == "deterministic_calc"
    assert ic_op.verification_status == "derived"
    assert {
        (items_op[rid].category, items_op[rid].metric, items_op[rid].timeframe)
        for rid in ic_op.related_evidence_ids
    } == {
        ("income_statement", "operatingIncome", ic_op.timeframe),
        ("income_statement", "interestExpense", ic_op.timeframe),
    }

    # 9 & 13. No valid numerator (both ebit and operatingIncome missing) -> incomplete lineage, unresolved
    s_no_num = _make_calculated_summary()
    s_no_num.income[0].ebit = None
    s_no_num.income[0].operatingIncome = None
    prep_no_num = prepare_fin_analyze_prompt(s_no_num, task_prompt="t", schema_hint="s")
    ic_no_num = next(
        it
        for it in prep_no_num.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "interestCoverage" and "FY_2025" in (it.timeframe or "")
    )
    assert ic_no_num.tier == "interpretation"
    assert ic_no_num.verification_status == "unverified"
    assert "income_statement.ebit_or_operatingIncome" in ic_no_num.missing_fields
    assert validate_fin_analyze_fundamental_claim(ic_claim, prep_no_num.evidence_bundle, FIN_ANALYZE_POLICY).status == "unresolved"

    # 10. Missing interestExpense -> incomplete lineage, unresolved
    s_no_int = _make_calculated_summary()
    s_no_int.income[0].interestExpense = None
    prep_no_int = prepare_fin_analyze_prompt(s_no_int, task_prompt="t", schema_hint="s")
    ic_no_int = next(
        it
        for it in prep_no_int.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "interestCoverage" and "FY_2025" in (it.timeframe or "")
    )
    assert ic_no_int.tier == "interpretation"
    assert ic_no_int.verification_status == "unverified"
    assert "income_statement.interestExpense" in ic_no_int.missing_fields
    assert validate_fin_analyze_fundamental_claim(ic_claim, prep_no_int.evidence_bundle, FIN_ANALYZE_POLICY).status == "unresolved"


# ---- Phase 2D.2c.27 Regression Tests ----
def test_market_snapshot_evidence_and_valuation_lineage() -> None:
    from app.services.ai.adapters.financial_adapter import evaluate_fin_analyze_output

    # 1-7. Market snapshot construction (price + marketCap)
    s = _make_calculated_summary()
    s.profile.price = 100.0
    s.profile.marketCap = 3000.0
    prep = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    items = prep.evidence_bundle.items

    px = next(it for it in items.values() if it.category == "market_snapshot" and it.metric == "price")
    mc = next(it for it in items.values() if it.category == "market_snapshot" and it.metric == "marketCap")
    assert px.evidence_id != mc.evidence_id
    assert px.source == mc.source == "synthetic_fmp"
    assert px.subject == mc.subject == "AAPL"
    assert px.currency == mc.currency == "USD"
    assert px.unit == mc.unit == "USD"
    assert px.timeframe is None and mc.timeframe is None
    assert px.observation_timestamp is None and mc.observation_timestamp is None
    assert px.retrieval_timestamp is not None and mc.retrieval_timestamp is not None
    assert px.identity_reusable is True and mc.identity_reusable is True

    # Deterministic snapshot ID
    prep2 = prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
    px2 = next(it for it in prep2.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "price")
    assert px.evidence_id == px2.evidence_id

    # Missing profile fields do not produce fabricated evidence
    s_no_mkt = _make_calculated_summary()
    prep_no_mkt = prepare_fin_analyze_prompt(s_no_mkt, task_prompt="t", schema_hint="s")
    assert not any(it.category == "market_snapshot" for it in prep_no_mkt.evidence_bundle.items.values())

    # 8, 10-13. Complete valuation-ratio lineage
    def _find_r(metric: str) -> EvidenceItem:
        return next(
            it
            for it in items.values()
            if it.category == "financial_ratios" and it.metric == metric and "FY_2025" in (it.timeframe or "")
        )

    def _deps(it: EvidenceItem) -> set[tuple[str, str]]:
        return {(items[rid].category, items[rid].metric) for rid in it.related_evidence_ids}

    for r_name, expected_deps in (
        ("peRatio", {("market_snapshot", "price"), ("income_statement", "dilutedEps")}),
        ("pbRatio", {("market_snapshot", "marketCap"), ("balance_sheet", "totalEquity")}),
        ("psRatio", {("market_snapshot", "marketCap"), ("income_statement", "totalRevenue")}),
        ("evToEbitda", {("market_snapshot", "marketCap"), ("balance_sheet", "netDebt"), ("income_statement", "ebitda")}),
        ("fcfYield", {("market_snapshot", "marketCap"), ("cash_flow", "freeCashFlow")}),
    ):
        r_it = _find_r(r_name)
        assert r_it.tier == "deterministic_calc"
        assert r_it.verification_status == "derived"
        assert r_it.calculation is not None
        assert r_it.observation_timestamp is None
        assert _deps(r_it) == expected_deps

    # 9 & 24. Missing price (e.g., FMP profile) leaves peRatio incomplete & unresolved, while marketCap ratios remain complete
    s_fmp_no_px = _make_calculated_summary()
    s_fmp_no_px.profile.price = None
    s_fmp_no_px.profile.marketCap = 3000.0
    prep_no_px = prepare_fin_analyze_prompt(s_fmp_no_px, task_prompt="t", schema_hint="s")
    pe_no_px = next(
        it
        for it in prep_no_px.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "peRatio" and "FY_2025" in (it.timeframe or "")
    )
    pb_with_mc = next(
        it
        for it in prep_no_px.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pe_no_px.tier == "interpretation"
    assert pe_no_px.verification_status == "unverified"
    assert "market_snapshot.price" in pe_no_px.missing_fields
    assert pb_with_mc.tier == "deterministic_calc"
    pe_claim = GeneratedClaim(
        claim_id="c_pe",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 P/E was 50.0.",
        subject="AAPL",
        claimed_value=50.0,
        timeframe="FY_2025",
    )
    assert validate_fin_analyze_fundamental_claim(pe_claim, prep_no_px.evidence_bundle, FIN_ANALYZE_POLICY).status == "unresolved"

    # 14 & 15. Missing statement input or missing marketCap leaves respective ratios incomplete
    s_no_fcf = _make_calculated_summary()
    s_no_fcf.profile.marketCap = 3000.0
    s_no_fcf.cashflow[0].freeCashFlow = None
    prep_no_fcf = prepare_fin_analyze_prompt(s_no_fcf, task_prompt="t", schema_hint="s")
    fcf_y_inc = next(
        it
        for it in prep_no_fcf.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "fcfYield" and "FY_2025" in (it.timeframe or "")
    )
    assert fcf_y_inc.tier == "interpretation"
    assert "cash_flow.freeCashFlow" in fcf_y_inc.missing_fields

    pb_no_mc = next(
        it
        for it in prep_no_mkt.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pb_no_mc.tier == "interpretation"
    assert "market_snapshot.marketCap" in pb_no_mc.missing_fields

    # 17-20 & 23. Currency mismatch / missing profile or statement currency prevents complete lineage & claim substantiation
    s_ccy_diff = _make_calculated_summary()
    s_ccy_diff.profile.price = 100.0
    s_ccy_diff.profile.marketCap = 3000.0
    s_ccy_diff.profile.currency = "USD"
    for bal in s_ccy_diff.balance:
        bal.currency = "INR"
    prep_ccy_diff = prepare_fin_analyze_prompt(s_ccy_diff, task_prompt="t", schema_hint="s")
    pb_ccy_diff = next(
        it
        for it in prep_ccy_diff.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pb_ccy_diff.tier == "interpretation"
    assert pb_ccy_diff.verification_status == "unverified"
    assert "currency_mismatch" in pb_ccy_diff.missing_fields
    pb_claim = GeneratedClaim(
        claim_id="c_pb",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 PB ratio was 2.5.",
        subject="AAPL",
        claimed_value=2.5,
        timeframe="FY_2025",
    )
    assert validate_fin_analyze_fundamental_claim(pb_claim, prep_ccy_diff.evidence_bundle, FIN_ANALYZE_POLICY).status == "unresolved"

    s_no_prof_ccy = _make_calculated_summary()
    s_no_prof_ccy.profile.marketCap = 3000.0
    s_no_prof_ccy.profile.currency = None
    prep_no_pccy = prepare_fin_analyze_prompt(s_no_prof_ccy, task_prompt="t", schema_hint="s")
    pb_no_pccy = next(
        it
        for it in prep_no_pccy.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pb_no_pccy.tier == "interpretation"
    assert "missing_required_currency" in pb_no_pccy.missing_fields

    # 21. Complete calculation with unknown-freshness market dependency preserves valid_with_disclosure & Medium cap
    res_pb_ok = validate_fin_analyze_fundamental_claim(pb_claim, prep.evidence_bundle, FIN_ANALYZE_POLICY)
    assert res_pb_ok.status == "valid_with_disclosure"
    assert res_pb_ok.issues[0].rule_code == "traceable_restricted_evidence"

    # 26-31. Balance-sheet anomaly propagation for valuation ratios
    s_bs_fail = _make_calculated_summary()
    s_bs_fail.profile.price = 100.0
    s_bs_fail.profile.marketCap = 3000.0
    s_bs_fail.balance[0].accountingEquationValid = False
    s_bs_fail.balance[0].equationDiff = 250.0
    prep_bs_fail = prepare_fin_analyze_prompt(s_bs_fail, task_prompt="t", schema_hint="s")
    acc_bs = [eid for eid, it in prep_bs_fail.evidence_bundle.items.items() if it.value is not None]
    prep_bs_acc = prep_bs_fail.model_copy(
        update={"evidence_bundle": prep_bs_fail.evidence_bundle.model_copy(update={"accepted_ids": acc_bs})}
    )

    for bs_ratio, rep_txt in (
        ("pbRatio", "FY 2025 PB ratio was 2.5."),
        ("evToEbitda", "FY 2025 EV/EBITDA was 9.29."),
    ):
        out_r = FinancialAnalysis(
            overall_assessment="Mixed",
            summary="Valuation reviewed.",
            metrics_analysis=[MetricNote(metric=bs_ratio, reported=rep_txt, interpretation="OK.")],
            confidence="High",
        )
        upd_r, _w, rep_r = evaluate_fin_analyze_output(out_r, prep_bs_acc)
        assert upd_r.confidence == "Medium"
        assert any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_r.issues)

    for non_bs_ratio, rep_txt in (
        ("psRatio", "FY 2025 PS ratio was 3.0."),
        ("fcfYield", "FY 2025 FCF yield was 4.0%."),
        ("peRatio", "FY 2025 P/E was 50.0."),
    ):
        out_r = FinancialAnalysis(
            overall_assessment="Strong",
            summary="Valuation reviewed.",
            metrics_analysis=[MetricNote(metric=non_bs_ratio, reported=rep_txt, interpretation="OK.")],
            confidence="High",
        )
        upd_r, _w, rep_r = evaluate_fin_analyze_output(out_r, prep_bs_acc)
        assert upd_r.confidence == "High"
        assert not any(i.rule_code == "balance_sheet_integrity_anomaly" for i in rep_r.issues)


# ---- Phase 2D.2c.30 Regression Tests ----
def test_valuation_temporal_disclosure_conditions_and_preservation() -> None:
    from app.services.ai.adapters.financial_adapter import (
        _VALUATION_TEMPORAL_DISCLOSURE,
        evaluate_fin_analyze_output,
    )

    # 1 & 6. Complete pbRatio emits the disclosure once with current-market/latest-reported wording
    s_pb = _make_calculated_summary()
    s_pb.profile.marketCap = 3000.0
    s_pb.ratios[0].peRatio = None
    s_pb.ratios[0].psRatio = None
    s_pb.ratios[0].evToEbitda = None
    s_pb.ratios[0].fcfYield = None
    prep_pb = prepare_fin_analyze_prompt(s_pb, task_prompt="t", schema_hint="s")
    val_discs_pb = [d for d in prep_pb.evidence_bundle.disclosures if "current-market/latest-reported" in d]
    assert val_discs_pb == [_VALUATION_TEMPORAL_DISCLOSURE]
    assert "not historically aligned point-in-time valuations" in val_discs_pb[0]

    # 2 & 5. Multiple complete valuation ratios and repeated construction emit only one disclosure
    s_all = _make_calculated_summary()
    s_all.profile.price = 100.0
    s_all.profile.marketCap = 3000.0
    prep_all_1 = prepare_fin_analyze_prompt(s_all, task_prompt="t", schema_hint="s")
    prep_all_2 = prepare_fin_analyze_prompt(s_all, task_prompt="t", schema_hint="s")
    for p in (prep_all_1, prep_all_2):
        assert p.evidence_bundle.disclosures.count(_VALUATION_TEMPORAL_DISCLOSURE) == 1
        assert any("anchored to periodEndDate and retrieval time" in d for d in p.evidence_bundle.disclosures)

    # 3. Profile exists with price/marketCap, but all valuation ratios unavailable (None) -> NOT emitted
    s_none_ratios = _make_calculated_summary()
    s_none_ratios.profile.price = 100.0
    s_none_ratios.profile.marketCap = 3000.0
    for r in s_none_ratios.ratios:
        r.peRatio = r.pbRatio = r.psRatio = r.evToEbitda = r.fcfYield = None
    prep_none_ratios = prepare_fin_analyze_prompt(s_none_ratios, task_prompt="t", schema_hint="s")
    assert _VALUATION_TEMPORAL_DISCLOSURE not in prep_none_ratios.evidence_bundle.disclosures

    # 4. Missing marketCap and price -> NOT emitted
    s_no_mkt = _make_calculated_summary()
    prep_no_mkt = prepare_fin_analyze_prompt(s_no_mkt, task_prompt="t", schema_hint="s")
    assert _VALUATION_TEMPORAL_DISCLOSURE not in prep_no_mkt.evidence_bundle.disclosures

    # 7 & 8 & 9. observation_timestamp remains None, retrieval_timestamp preserved, Medium confidence cap unchanged
    pb_item = next(
        it
        for it in prep_all_1.evidence_bundle.items.values()
        if it.category == "financial_ratios" and it.metric == "pbRatio" and "FY_2025" in (it.timeframe or "")
    )
    assert pb_item.observation_timestamp is None
    assert pb_item.retrieval_timestamp is not None
    out_pb = FinancialAnalysis(
        overall_assessment="Strong",
        summary="PB reviewed.",
        metrics_analysis=[MetricNote(metric="pbRatio", reported="FY 2025 PB ratio was 2.5.", interpretation="OK.")],
        confidence="High",
    )
    upd_pb, _w, rep_pb = evaluate_fin_analyze_output(out_pb, prep_all_1)
    assert upd_pb.confidence == "Medium"
    assert not any(i.rule_code == "temporal_alignment" for i in rep_pb.issues)

    # 10. Incomplete lineage (currency mismatch) remains unresolved and does not emit/become accepted
    s_ccy = _make_calculated_summary()
    s_ccy.profile.marketCap = 3000.0
    s_ccy.profile.currency = "USD"
    for b in s_ccy.balance:
        b.currency = "INR"
    for i in s_ccy.income:
        i.currency = "INR"
    for c in s_ccy.cashflow:
        c.currency = "INR"
    prep_ccy = prepare_fin_analyze_prompt(s_ccy, task_prompt="t", schema_hint="s")
    assert _VALUATION_TEMPORAL_DISCLOSURE not in prep_ccy.evidence_bundle.disclosures
    pb_claim = GeneratedClaim(
        claim_id="c_pb_ccy",
        field_path="metrics_analysis[0].reported",
        claim_type="numerical",
        causality_kind="observation",
        text="FY 2025 PB ratio was 2.5.",
        subject="AAPL",
        claimed_value=2.5,
        timeframe="FY_2025",
    )
    assert validate_fin_analyze_fundamental_claim(pb_claim, prep_ccy.evidence_bundle, FIN_ANALYZE_POLICY).status == "unresolved"


# ---- Phase 2D.2c.33 Regression Tests ----
def test_provider_observed_at_evidence_and_freshness_propagation() -> None:
    from app.services.ai.common import iso

    # 13 & 17 & 20. Yahoo observedAt converts to UTC ISO-8601 observation_timestamp & is assessed by freshness policy
    s_yh = _make_calculated_summary()
    s_yh.profile.source = "Yahoo Finance"
    s_yh.profile.price = 100.0
    s_yh.profile.marketCap = 3000.0
    s_yh.profile.updatedAt = NOW_S
    s_yh.profile.observedAt = NOW_S - 60  # fresh (60s old vs 4-day equities limit)
    prep_yh = prepare_fin_analyze_prompt(s_yh, task_prompt="t", schema_hint="s")

    px_yh = next(it for it in prep_yh.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "price")
    mc_yh = next(it for it in prep_yh.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "marketCap")
    expected_obs = iso(s_yh.profile.observedAt)
    expected_ret = iso(s_yh.profile.updatedAt)
    assert px_yh.observation_timestamp == expected_obs
    assert mc_yh.observation_timestamp == expected_obs
    assert px_yh.retrieval_timestamp == expected_ret
    assert prep_yh.evidence_bundle.assessments[px_yh.evidence_id].freshness_status == "fresh"
    assert px_yh.evidence_id in prep_yh.evidence_bundle.accepted_ids

    # 14 & 18. Yahoo missing observedAt -> observation_timestamp=None, unknown freshness, deterministic ID
    s_yh_miss = _make_calculated_summary()
    s_yh_miss.profile.source = "Yahoo Finance"
    s_yh_miss.profile.price = 100.0
    s_yh_miss.profile.marketCap = 3000.0
    s_yh_miss.profile.observedAt = None
    prep_miss = prepare_fin_analyze_prompt(s_yh_miss, task_prompt="t", schema_hint="s")
    px_miss = next(it for it in prep_miss.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "price")
    assert px_miss.observation_timestamp is None
    assert prep_miss.evidence_bundle.assessments[px_miss.evidence_id].freshness_status == "unknown"
    assert px_miss.evidence_id != px_yh.evidence_id

    # 15 & 16 & 19. FMP price and Finnhub marketCap retain unknown observation_timestamp=None
    s_fmp = _make_calculated_summary()
    s_fmp.profile.source = "Financial Modeling Prep"
    s_fmp.profile.price = 100.0
    s_fmp.profile.marketCap = 3000.0
    s_fmp.profile.observedAt = None
    prep_fmp = prepare_fin_analyze_prompt(s_fmp, task_prompt="t", schema_hint="s")
    px_fmp = next(it for it in prep_fmp.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "price")
    assert px_fmp.observation_timestamp is None
    assert prep_fmp.evidence_bundle.assessments[px_fmp.evidence_id].freshness_status == "unknown"

    s_fh = _make_calculated_summary()
    s_fh.profile.source = "Finnhub"
    s_fh.profile.price = None
    s_fh.profile.marketCap = 3000.0
    s_fh.profile.observedAt = None
    prep_fh = prepare_fin_analyze_prompt(s_fh, task_prompt="t", schema_hint="s")
    mc_fh = next(it for it in prep_fh.evidence_bundle.items.values() if it.category == "market_snapshot" and it.metric == "marketCap")
    assert mc_fh.observation_timestamp is None
    assert prep_fh.evidence_bundle.assessments[mc_fh.evidence_id].freshness_status == "unknown"


# ---- Phase 2D.2c.36 Regression Tests ----
def test_composer_prompt_version_bump_invalidates_old_cache_entries() -> None:
    from app.intelligence.composer import compose_prompt
    from app.services.ai.adapters.financial_adapter import FIN_ANALYZE_PROMPT_VERSION

    assert FIN_ANALYZE_PROMPT_VERSION == "1.1.0"

    s = _make_synthetic_summary(
        periods=[(2025, "FY", "2025-12-31"), (2024, "FY", "2024-12-31"), (2023, "FY", "2023-12-31")]
    )
    data, _warns, _ts = financial.context(s)
    prep_new = prepare_fin_analyze_prompt(
        s,
        task_prompt=financial.FIN_ANALYZE_TASK_PROMPT,
        schema_hint=financial.FIN_ANALYZE_SCHEMA_HINT,
        derived_rows=data["derived_by_code"],
    )
    req_old = prep_new.compose_request.model_copy(update={"capability_prompt_version": "1.0.0"})
    comp_old = compose_prompt(req_old, validation_report=prep_new.validation_report)

    # 1. Old (1.0.0) vs new (1.1.0) composition_hash and runtime._key() differ
    assert comp_old.composition_hash != prep_new.composed_prompt.composition_hash
    old_key = runtime._key(
        "fin_analyze",
        data,
        "Financial health and red-flag digest",
        "",
        composition_hash=comp_old.composition_hash,
    )
    new_key = runtime._key(
        "fin_analyze",
        data,
        "Financial health and red-flag digest",
        "",
        composition_hash=prep_new.composed_prompt.composition_hash,
    )
    leg_key = runtime._key("fin_analyze", data, "Financial health and red-flag digest", "")
    assert old_key != new_key
    assert leg_key != new_key

    # 2, 3, 6, 7. Capture exact runtime cache key for 1.0.0, store pre-validation entry, verify 1.1.0 misses & caches
    fake_cache: dict = {}
    llm_calls = 0
    llm_text = json.dumps(
        {
            "overall_assessment": "Strong",
            "summary": "Healthy margins.",
            "strengths": [],
            "risks": [],
            "metrics_analysis": [
                {"metric": "grossMargin", "reported": "FY 2025 gross margin was 40.0%.", "interpretation": "Stable."}
            ],
            "missing_data": [],
            "confidence": "High",
        }
    )

    def _fake_chat(*_a, **_kw):
        nonlocal llm_calls
        llm_calls += 1
        return SimpleNamespace(text=llm_text, model="fake-model", provider="fake", completion_tokens=40)

    body = FinancialRequest(symbol="AAPL", period="annual", limit=5, regenerate=False)
    fake_user = SimpleNamespace(id=1)
    with (
        patch.object(financial.fs, "get_summary", return_value=s),
        patch.object(runtime, "check_budget"),
        patch.object(runtime, "record"),
        patch.object(runtime, "get_llm", return_value=SimpleNamespace(chat=_fake_chat)),
        patch.object(runtime, "cache_get", side_effect=lambda k: fake_cache.get(k)),
        patch.object(runtime, "cache_set", side_effect=lambda k, v, _t: fake_cache.__setitem__(k, v)),
    ):
        with patch("app.services.ai.adapters.financial_adapter.FIN_ANALYZE_PROMPT_VERSION", "1.0.0"):
            financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
        assert len(fake_cache) == 1
        old_runtime_key = next(iter(fake_cache.keys()))

        env_miss = financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
        assert env_miss.meta.cached is False
        assert llm_calls == 2
        assert env_miss.result["confidence"] == env_miss.meta.confidence == "Medium"
        assert len(fake_cache) == 2
        new_runtime_key = next(k for k in fake_cache if k != old_runtime_key)
        assert new_runtime_key != old_runtime_key

        env_hit = financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
        assert env_hit.meta.cached is True
        assert llm_calls == 2
        assert env_hit.result["confidence"] == env_hit.meta.confidence == "Medium"

    # 4 & 5. Legacy use_composer=False default and financial.ask() remain untouched
    assert inspect.signature(financial.analyze).parameters["use_composer"].default is False
    assert "use_composer" not in inspect.getsource(financial.ask)


# ---- Phase 2D.2c.38 Feature-Flag Tests ----
def test_fin_analyze_composer_feature_flag_gate_and_route(monkeypatch) -> None:
    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    from app.api.deps import optional_user
    from app.core.config import Settings, get_settings
    from app.core.database import get_db
    from app.main import app

    # 1 & 2. Default setting is False; explicit env var enables it
    monkeypatch.delenv("FIN_ANALYZE_COMPOSER_ENABLED", raising=False)
    assert get_settings().fin_analyze_composer_enabled is False
    base_kwargs = {
        "secret_key": "x" * 32,
        "mysql_user": "u",
        "mysql_password": "p",
        "mysql_database": "d",
    }
    assert Settings(_env_file=None, **base_kwargs).fin_analyze_composer_enabled is False  # type: ignore[call-arg]
    monkeypatch.setenv("FIN_ANALYZE_COMPOSER_ENABLED", "true")
    assert Settings(_env_file=None, **base_kwargs).fin_analyze_composer_enabled is True  # type: ignore[call-arg]

    def _fake_db():
        yield SimpleNamespace()

    app.dependency_overrides[get_db] = _fake_db
    app.dependency_overrides[optional_user] = lambda: SimpleNamespace(id=1)
    client = TestClient(app)
    try:
        calls: list[dict] = []
        fake_env = {
            "result": {
                "overall_assessment": "Strong",
                "summary": "OK",
                "strengths": [],
                "risks": [],
                "metrics_analysis": [],
                "missing_data": [],
                "confidence": "Medium",
            },
            "meta": {
                "model": "fake",
                "provider": "fake",
                "generated_at": "2026-12-18T00:00:00Z",
                "data_timestamp": None,
                "cached": False,
                "confidence": "Medium",
                "warnings": [],
                "unverified_numbers": [],
                "sources": [],
                "disclaimer": "d",
            },
            "data": None,
        }

        def _rec_analyze(db, user, body, **kwargs):
            calls.append({"symbol": body.symbol, "kwargs": kwargs})
            return fake_env

        # 3 & 5. Disabled flag calls financial.analyze without use_composer=True; client body cannot bypass
        monkeypatch.setattr(get_settings(), "fin_analyze_composer_enabled", False)
        with (
            patch("app.core.ratelimit._client", return_value=None),
            patch.object(financial, "analyze", side_effect=_rec_analyze),
        ):
            r = client.post("/api/v1/ai/financial/analyze", json={"symbol": "AAPL", "use_composer": True})
            assert r.status_code == 200
            assert calls[-1] == {"symbol": "AAPL", "kwargs": {}}

        # 4. Enabled flag passes use_composer=True
        monkeypatch.setattr(get_settings(), "fin_analyze_composer_enabled", True)
        with (
            patch("app.core.ratelimit._client", return_value=None),
            patch.object(financial, "analyze", side_effect=_rec_analyze),
        ):
            r_on = client.post("/api/v1/ai/financial/analyze", json={"symbol": "AAPL"})
            assert r_on.status_code == 200
            assert calls[-1] == {"symbol": "AAPL", "kwargs": {"use_composer": True}}

        # 6 & 8. financial.ask() route is unaffected
        ask_calls: list[dict] = []
        fake_ask_env = {
            "result": {"answer": "OK", "supporting_figures": [], "limitations": [], "answerable": True, "confidence": "High"},
            "meta": fake_env["meta"],
            "data": None,
        }
        with (
            patch("app.core.ratelimit._client", return_value=None),
            patch.object(financial, "ask", side_effect=lambda db, user, body, **kw: ask_calls.append(kw) or fake_ask_env),
        ):
            r_ask = client.post("/api/v1/ai/financial/ask", json={"symbol": "AAPL", "question": "Revenue?"})
            assert r_ask.status_code == 200
            assert ask_calls == [{}]

        # 9. Composer errors propagate normally; no silent fallback to legacy
        err_calls: list[dict] = []

        def _fail_composer(db, user, body, **kwargs):
            err_calls.append(kwargs)
            raise HTTPException(502, "composer failed")

        with (
            patch("app.core.ratelimit._client", return_value=None),
            patch.object(financial, "analyze", side_effect=_fail_composer),
        ):
            r_err = client.post("/api/v1/ai/financial/analyze", json={"symbol": "AAPL"})
            assert r_err.status_code == 502
            assert err_calls == [{"use_composer": True}]
    finally:
        app.dependency_overrides.clear()

    # 7. Service default remains False
    assert inspect.signature(financial.analyze).parameters["use_composer"].default is False


# ---- Phase 2D.2c.39 Observability Tests ----
def test_fin_analyze_composer_observability_logs_and_privacy(monkeypatch) -> None:
    import io
    import logging

    from fastapi import HTTPException
    from fastapi.testclient import TestClient

    from app.api.deps import optional_user
    from app.core.config import get_settings
    from app.core.database import get_db
    from app.main import app

    logger = logging.getLogger("app.ai")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    prev_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    def _clear_logs() -> str:
        val = stream.getvalue()
        stream.truncate(0)
        stream.seek(0)
        return val

    try:
        # 1 & 2. Route path selection logs legacy vs composer
        def _fake_db():
            yield SimpleNamespace()

        app.dependency_overrides[get_db] = _fake_db
        app.dependency_overrides[optional_user] = lambda: SimpleNamespace(id=1)
        client = TestClient(app)
        fake_env = {
            "result": {
                "overall_assessment": "Strong",
                "summary": "OK",
                "strengths": [],
                "risks": [],
                "metrics_analysis": [],
                "missing_data": [],
                "confidence": "Medium",
            },
            "meta": {
                "model": "fake",
                "provider": "fake",
                "generated_at": "2026-12-18T00:00:00Z",
                "data_timestamp": None,
                "cached": False,
                "confidence": "Medium",
                "warnings": [],
                "unverified_numbers": [],
                "sources": [],
                "disclaimer": "d",
            },
            "data": None,
        }
        try:
            monkeypatch.setattr(get_settings(), "fin_analyze_composer_enabled", False)
            with (
                patch("app.core.ratelimit._client", return_value=None),
                patch.object(financial, "analyze", return_value=fake_env),
            ):
                assert client.post("/api/v1/ai/financial/analyze", json={"symbol": "AAPL"}).status_code == 200
            leg_logs = _clear_logs()
            assert "capability=fin_analyze path=legacy feature_flag=False" in leg_logs

            monkeypatch.setattr(get_settings(), "fin_analyze_composer_enabled", True)
            with (
                patch("app.core.ratelimit._client", return_value=None),
                patch.object(financial, "analyze", return_value=fake_env),
            ):
                assert client.post("/api/v1/ai/financial/analyze", json={"symbol": "AAPL"}).status_code == 200
            comp_logs = _clear_logs()
            assert "capability=fin_analyze path=composer feature_flag=True" in comp_logs
        finally:
            app.dependency_overrides.clear()

        # 3, 4, 5, 6, 7, 10. Cache miss (post_validation runs) vs cache hit (post_validation does NOT run), privacy
        s = _make_synthetic_summary(
            periods=[(2025, "FY", "2025-12-31"), (2024, "FY", "2024-12-31"), (2023, "FY", "2023-12-31")]
        )
        fake_cache: dict = {}
        body = FinancialRequest(symbol="AAPL", period="annual", limit=5, regenerate=False)
        fake_user = SimpleNamespace(id=1)
        llm_ok = json.dumps(
            {
                "overall_assessment": "Strong",
                "summary": "Healthy margins.",
                "strengths": [],
                "risks": [],
                "metrics_analysis": [
                    {"metric": "grossMargin", "reported": "FY 2025 gross margin was 40.0%.", "interpretation": "Stable."}
                ],
                "missing_data": [],
                "confidence": "High",
            }
        )
        with (
            patch.object(financial.fs, "get_summary", return_value=s),
            patch.object(runtime, "check_budget"),
            patch.object(runtime, "record"),
            patch.object(
                runtime,
                "get_llm",
                return_value=SimpleNamespace(
                    chat=lambda *_a, **_kw: SimpleNamespace(
                        text=llm_ok, model="fake-model", provider="fake", completion_tokens=40
                    )
                ),
            ),
            patch.object(runtime, "cache_get", side_effect=lambda k: fake_cache.get(k)),
            patch.object(runtime, "cache_set", side_effect=lambda k, v, _t: fake_cache.__setitem__(k, v)),
        ):
            env_miss = financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
            assert env_miss.meta.cached is False
            miss_logs = _clear_logs()
            assert "ai fin_analyze post_validation capability=fin_analyze path=composer executed=True" in miss_logs
            assert "confidence_downgrades=1 final_confidence=Medium" in miss_logs
            assert "ai fin_analyze composer cache capability=fin_analyze path=composer cache=miss" in miss_logs
            # Privacy: no prompt text, raw evidence values, or company financials in logs
            for forbidden in ("Assess financial health", "EPISTEMIC RULES", "40.0%", "1000.0", "Synthetic Corp"):
                assert forbidden not in miss_logs

            env_hit = financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
            assert env_hit.meta.cached is True
            hit_logs = _clear_logs()
            assert "ai fin_analyze composer cache capability=fin_analyze path=composer cache=hit" in hit_logs
            assert "ai fin_analyze post_validation" not in hit_logs

        # 6. Rejected claim counts are logged accurately
        llm_bad = json.dumps(
            {
                "overall_assessment": "Strong",
                "summary": "Bad claim.",
                "strengths": [],
                "risks": [],
                "metrics_analysis": [
                    {"metric": "grossMargin", "reported": "FY 2025 gross margin was 99.0%.", "interpretation": "Wrong."}
                ],
                "missing_data": [],
                "confidence": "High",
            }
        )
        fake_cache_rej: dict = {}
        with (
            patch.object(financial.fs, "get_summary", return_value=s),
            patch.object(runtime, "check_budget"),
            patch.object(runtime, "record"),
            patch.object(
                runtime,
                "get_llm",
                return_value=SimpleNamespace(
                    chat=lambda *_a, **_kw: SimpleNamespace(
                        text=llm_bad, model="fake-model", provider="fake", completion_tokens=40
                    )
                ),
            ),
            patch.object(runtime, "cache_get", side_effect=lambda k: fake_cache_rej.get(k)),
            patch.object(runtime, "cache_set", side_effect=lambda k, v, _t: fake_cache_rej.__setitem__(k, v)),
        ):
            financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
            rej_logs = _clear_logs()
            assert "overall_status=rejected rejected_claims=1" in rej_logs
            assert "final_confidence=Low" in rej_logs

        # 8 & 9. Failure stages preserve exceptions and log stage
        with patch("app.services.ai.adapters.financial_adapter.build_fin_analyze_evidence", side_effect=RuntimeError("ev fail")):
            try:
                prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
            except RuntimeError:
                pass
            else:
                raise AssertionError("Expected RuntimeError")
        assert "stage=evidence_preparation error_type=RuntimeError" in _clear_logs()

        with patch("app.services.ai.adapters.financial_adapter.compose_prompt", side_effect=ValueError("prompt fail")):
            try:
                prepare_fin_analyze_prompt(s, task_prompt="t", schema_hint="s")
            except ValueError:
                pass
            else:
                raise AssertionError("Expected ValueError")
        assert "stage=prompt_preparation error_type=ValueError" in _clear_logs()

        schema_err = HTTPException(502, "The AI model returned an answer that could not be validated. Please try again.")
        with (
            patch.object(financial.fs, "get_summary", return_value=s),
            patch.object(runtime, "run", side_effect=schema_err),
        ):
            try:
                financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
            except HTTPException as exc:
                assert exc.status_code == 502
            else:
                raise AssertionError("Expected HTTPException")
        assert "stage=schema_validation error_type=HTTPException" in _clear_logs()

        with (
            patch.object(financial.fs, "get_summary", return_value=s),
            patch.object(runtime, "run", side_effect=HTTPException(502, "The AI provider returned an error.")),
        ):
            try:
                financial.analyze(None, fake_user, body, use_composer=True)  # type: ignore[arg-type]
            except HTTPException as exc:
                assert exc.status_code == 502
            else:
                raise AssertionError("Expected HTTPException")
        assert "stage=llm_execution error_type=HTTPException" in _clear_logs()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prev_level)


# Keep unused imports referenced for explicit contract checks
_ = (EvidenceItem, ProvenanceRef, EvidenceQualityAssessment)
