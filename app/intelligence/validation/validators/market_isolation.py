"""Market, country, exchange, currency, asset-class, and watchlist isolation validator (Stage 2B.3b)."""
import re

from app.intelligence.contracts.evidence import EvidenceBundle
from app.intelligence.contracts.post_validation import (
    ClaimStatus,
    ClaimValidationResult,
    GeneratedClaim,
    ValidationIssue,
    ValidationPolicy,
)

_WATCHLIST_RE = re.compile(r"\b(watchlist|your watchlist|personal watchlist)\b", re.I)
_EQUITY_ONLY_ASSUMPTION_RE = re.compile(
    r"\b(regular[- ]session close|equity index breadth|advancers outnumber decliners|diluted eps|p/e ratio)\b",
    re.I,
)
_NON_EQUITY_ASSET_CLASSES = frozenset({"forex", "crypto", "futures", "options", "bonds_rates", "commodities"})


def validate_market_isolation(
    claim: GeneratedClaim,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
) -> ClaimValidationResult:
    """Validate market, currency, exchange, asset-class, and watchlist boundaries without mutating inputs."""
    issues: list[ValidationIssue] = []
    status: ClaimStatus = "valid"
    ctx = bundle.context
    low = claim.text.lower()
    matched_ids = [r.evidence_id for r in claim.evidence_refs]

    # 1. Watchlist exclusion (e.g. Market Pulse)
    if policy.forbid_watchlist_references:
        wl_field = claim.field_path.lower().startswith("watchlist")
        wl_text = bool(_WATCHLIST_RE.search(claim.text))
        wl_ev = any(
            "watchlist" in (bundle.items[r.evidence_id].category.lower())
            or any("watchlist" in p.source_id.lower() for p in bundle.items[r.evidence_id].provenance)
            for r in claim.evidence_refs
            if r.evidence_id in bundle.items
        )
        if wl_field or wl_text or wl_ev:
            issues.append(
                ValidationIssue(
                    issue_id=f"mkt:watchlist:{claim.claim_id}",
                    validator_id="market_isolation",
                    rule_code="watchlist_leakage_forbidden",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    message="Personal watchlist data or references are strictly excluded by policy.",
                    action="reject_claim",
                )
            )
            status = "rejected"

    # 2. Currency & market isolation (only when market context is resolved)
    if ctx.market_status != "unresolved" and ctx.currency:
        cur = ctx.currency.upper()
        ref_currencies = {
            (bundle.items[r.evidence_id].currency or "").upper()
            for r in claim.evidence_refs
            if r.evidence_id in bundle.items and bundle.items[r.evidence_id].currency
        }
        if cur == "INR" and "$" in claim.text and "USD" not in ref_currencies:
            issues.append(
                ValidationIssue(
                    issue_id=f"mkt:cur_usd_in_in:{claim.claim_id}",
                    validator_id="market_isolation",
                    rule_code="currency_boundary_violation",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    message="USD ($) symbol used in INR market context without USD-denominated evidence.",
                    action="reject_claim",
                )
            )
            status = "rejected"
        elif cur == "USD" and ("₹" in claim.text or " inr" in low) and "INR" not in ref_currencies:
            issues.append(
                ValidationIssue(
                    issue_id=f"mkt:cur_inr_in_us:{claim.claim_id}",
                    validator_id="market_isolation",
                    rule_code="currency_boundary_violation",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    message="INR (₹) currency used in USD market context without INR-denominated evidence.",
                    action="reject_claim",
                )
            )
            status = "rejected"

    # 3. Cross-market contamination (e.g. S&P 500 in India when absent from EvidenceBundle)
    if ctx.market == "IN" and "s&p 500" in low:
        has_sp500 = any(it.subject.upper() in ("^GSPC", "SP500", "S&P 500") for it in bundle.items.values())
        if not has_sp500:
            issues.append(
                ValidationIssue(
                    issue_id=f"mkt:cross_market:{claim.claim_id}",
                    validator_id="market_isolation",
                    rule_code="cross_market_contamination",
                    severity="critical",
                    affected_claim_ids=[claim.claim_id],
                    message="US index S&P 500 referenced in India market context without supporting evidence.",
                    action="reject_claim",
                )
            )
            status = "rejected"

    # 4. Asset-class boundary: never apply equity-only assumptions to non-equity asset classes
    if ctx.asset_class in _NON_EQUITY_ASSET_CLASSES and _EQUITY_ONLY_ASSUMPTION_RE.search(claim.text):
        issues.append(
            ValidationIssue(
                issue_id=f"mkt:ac_equity_leak:{claim.claim_id}",
                validator_id="market_isolation",
                rule_code="equity_assumption_in_non_equity",
                severity="critical",
                affected_claim_ids=[claim.claim_id],
                message=f"Equity-specific assumption applied to '{ctx.asset_class}' asset-class context.",
                action="reject_claim",
            )
        )
        status = "rejected"

    return ClaimValidationResult(
        claim_id=claim.claim_id,
        status=status,
        issues=issues,
        matched_evidence_ids=matched_ids,
    )
