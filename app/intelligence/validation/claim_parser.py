"""Deterministic, schema-agnostic claim parser for Stage 2B.3b."""
import hashlib
import re
from typing import Any

from pydantic import BaseModel

from app.intelligence.contracts.evidence import EvidenceBundle, EvidenceItem
from app.intelligence.contracts.post_validation import (
    CausalityKind,
    ClaimDirection,
    ClaimEvidenceReference,
    ClaimType,
    GeneratedClaim,
    ValidationPolicy,
)

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_NUM_UNIT_RE = re.compile(r"([+-]?\d[\d,]*(?:\.\d+)?)\s*(%|pp\b|percentage points?\b|pts?\b)?", re.I)
_CAUSAL_RE = re.compile(r"\b(because|caused by|driven by|due to|led to|as a result of|stems from|triggered by)\b", re.I)
_CORR_RE = re.compile(r"\b(alongside|while|coincided with|in tandem with|accompanied by|correlated with)\b", re.I)
_HYPO_RE = re.compile(r"\b(may|might|could|suggests|appears to|potentially|tentatively|hypothesis)\b", re.I)


def _sanitize_str(raw: str, max_len: int) -> str:
    return _CTRL_RE.sub(" ", raw).replace("\r", " ").strip()[:max_len]


def _base_field(field_path: str) -> str:
    return field_path.split("[", 1)[0].split(".", 1)[0]


def _claim_id(field_path: str, idx: int, text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"{field_path}:{idx}:{digest}"


def _known_subjects(bundle: EvidenceBundle) -> list[str]:
    subjects: set[str] = set()
    for it in bundle.items.values():
        if it.subject:
            subjects.add(it.subject)
    ctx = bundle.context
    for val in (ctx.symbol, ctx.index_symbol, ctx.index_canonical_id, ctx.index_display_name, ctx.benchmark_symbol):
        if val:
            subjects.add(val)
    return sorted(subjects, key=len, reverse=True)


def _infer_metric(snippet: str, unit: str | None) -> str | None:
    low = snippet.lower()
    if unit == "pp" or "percentage point" in low:
        return "relative_performance_pp"
    if "implied volatility" in low or " iv " in f" {low} ":
        return "implied_volatility"
    if "advanc" in low:
        return "advancing_pct"
    if "declin" in low:
        return "declining_pct"
    if "coverage" in low:
        return "coverage_pct"
    if unit == "%" and any(w in low for w in ("return", "gained", "rose", "fell", "declined", "dropped", "up", "down")):
        return "daily_change_pct"
    if "price" in low or "trading at" in low or "$" in snippet or "₹" in snippet:
        return "price"
    return None


def _infer_direction(snippet: str) -> ClaimDirection | None:
    low = snippet.lower()
    if "outperform" in low:
        return "outperformed"
    if "underperform" in low:
        return "underperformed"
    if any(w in low for w in ("rising", "rose", "climbed")):
        return "rising"
    if any(w in low for w in ("falling", "fell", "dropped")):
        return "falling"
    if any(w in low for w in ("gained", "rallied", "surged", "bullish", "positive")):
        return "positive"
    if any(w in low for w in ("declined", "slumped", "bearish", "negative", "losses")):
        return "negative"
    if any(w in low for w in ("flat", "unchanged")):
        return "flat"
    return None


def _infer_causality(text: str) -> tuple[CausalityKind, bool]:
    is_hypo = bool(_HYPO_RE.search(text))
    if _CAUSAL_RE.search(text):
        return "causal_claim", is_hypo
    if _CORR_RE.search(text):
        return "correlation", is_hypo
    return "observation", is_hypo


def _match_unique_evidence(
    subject: str | None,
    metric: str | None,
    bundle: EvidenceBundle,
) -> list[ClaimEvidenceReference]:
    """Match ONLY when (subject, metric, context) unambiguously identifies one EvidenceItem."""
    if not subject or not metric:
        return []
    subj_low = subject.lower()
    metric_low = metric.lower()
    matches: list[EvidenceItem] = [
        it
        for it in bundle.items.values()
        if it.subject.lower() == subj_low and it.metric.lower() == metric_low
    ]
    if len(matches) == 1:
        return [ClaimEvidenceReference(evidence_id=matches[0].evidence_id, role="primary", source="matched")]
    return []


def _extract_explicit_refs(item: dict[str, Any]) -> list[ClaimEvidenceReference]:
    refs: list[ClaimEvidenceReference] = []
    for raw in item.get("evidence_refs") or []:
        if isinstance(raw, dict) and isinstance(raw.get("evidence_id"), str):
            role = raw.get("role") if raw.get("role") in ("primary", "benchmark", "supporting", "disclosed_conflict") else "supporting"
            refs.append(ClaimEvidenceReference(evidence_id=raw["evidence_id"], role=role, source="explicit"))
    for eid in item.get("evidence_ids") or []:
        if isinstance(eid, str) and eid.strip():
            refs.append(ClaimEvidenceReference(evidence_id=eid.strip(), role="primary", source="explicit"))
    return refs


def _claims_from_sentence(
    text: str,
    field_path: str,
    start_idx: int,
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
    explicit_refs: list[ClaimEvidenceReference],
) -> tuple[list[GeneratedClaim], list[str]]:
    diags: list[str] = []
    subjects = _known_subjects(bundle)
    low = text.lower()
    occurrences: list[tuple[int, int, str]] = []
    for subj in subjects:
        for m in re.finditer(rf"\b{re.escape(subj.lower())}\b", low):
            if not any(s <= m.start() < e or s < m.end() <= e for s, e, _ in occurrences):
                occurrences.append((m.start(), m.end(), subj))
    occurrences.sort(key=lambda x: x[0])

    is_core = _base_field(field_path) in policy.core_field_paths
    causality, is_hypo = _infer_causality(text)
    all_nums = list(_NUM_UNIT_RE.finditer(text))

    # Ambiguity check: multiple subjects or multiple numbers that cannot be cleanly bound per subject
    if len(occurrences) > 1:
        extracted: list[GeneratedClaim] = []
        for i, (s_pos, e_pos, subj) in enumerate(occurrences):
            next_pos = occurrences[i + 1][0] if i + 1 < len(occurrences) else len(text)
            snippet = text[s_pos : min(next_pos, e_pos + 60)]
            nums = list(_NUM_UNIT_RE.finditer(snippet))
            if len(nums) > 1:
                diags.append(f"Ambiguous multi-number clause for '{subj}' in '{field_path}'; preserved as ambiguous.")
                return [
                    GeneratedClaim(
                        claim_id=_claim_id(field_path, start_idx, text),
                        field_path=field_path,
                        claim_type="general",
                        causality_kind=causality,
                        is_core=is_core,
                        is_ambiguous=True,
                        is_hypothesis=is_hypo,
                        text=text,
                        evidence_refs=explicit_refs,
                    )
                ], diags
            val: float | None = None
            unit: str | None = None
            if len(nums) == 1:
                val = float(nums[0].group(1).replace(",", ""))
                raw_u = (nums[0].group(2) or "").lower()
                unit = "pp" if ("pp" in raw_u or "percentage point" in raw_u) else ("%" if "%" in raw_u else None)
            metric = _infer_metric(snippet, unit)
            direction = _infer_direction(snippet)
            refs = explicit_refs or _match_unique_evidence(subj, metric, bundle)
            ctype: ClaimType = (
                "causal" if causality == "causal_claim"
                else ("numerical" if val is not None else ("directional" if direction else "general"))
            )
            extracted.append(
                GeneratedClaim(
                    claim_id=_claim_id(field_path, start_idx + i, snippet),
                    field_path=field_path,
                    claim_type=ctype,
                    causality_kind=causality,
                    is_core=is_core,
                    is_ambiguous=False,
                    is_hypothesis=is_hypo,
                    text=snippet.strip(),
                    subject=subj,
                    metric=metric,
                    claimed_value=val,
                    claimed_unit=unit,
                    claimed_direction=direction,
                    timeframe=bundle.context.symbol and "daily" or None,
                    evidence_refs=refs,
                )
            )
        return extracted, diags

    # Single or zero known subjects
    subj = occurrences[0][2] if occurrences else None
    is_ambiguous = len(all_nums) > 1 and subj is None
    if is_ambiguous:
        diags.append(f"Multiple unbound numeric values in '{field_path}'; preserved as ambiguous.")

    val = None
    unit = None
    if len(all_nums) == 1:
        val = float(all_nums[0].group(1).replace(",", ""))
        raw_u = (all_nums[0].group(2) or "").lower()
        unit = "pp" if ("pp" in raw_u or "percentage point" in raw_u) else ("%" if "%" in raw_u else None)

    metric = _infer_metric(text, unit)
    direction = _infer_direction(text)
    refs = explicit_refs or _match_unique_evidence(subj, metric, bundle)
    ctype = (
        "causal" if causality == "causal_claim"
        else ("numerical" if val is not None else ("directional" if direction else "general"))
    )
    return [
        GeneratedClaim(
            claim_id=_claim_id(field_path, start_idx, text),
            field_path=field_path,
            claim_type=ctype,
            causality_kind=causality,
            is_core=is_core,
            is_ambiguous=is_ambiguous,
            is_hypothesis=is_hypo,
            text=text,
            subject=subj,
            metric=metric,
            claimed_value=val,
            claimed_unit=unit,
            claimed_direction=direction,
            evidence_refs=refs,
        )
    ], diags


def parse_claims(
    output: BaseModel | dict[str, Any],
    bundle: EvidenceBundle,
    policy: ValidationPolicy,
    *,
    max_depth: int = 4,
    max_text_len: int = 2000,
) -> tuple[list[GeneratedClaim], list[str]]:
    """Deterministically extract GeneratedClaim objects from structured LLM output without inventing links."""
    if isinstance(output, BaseModel):
        raw = output.model_dump()
    elif isinstance(output, dict):
        raw = dict(output)
    else:
        return [], [f"Unsupported output type '{type(output).__name__}'; expected dict or BaseModel."]

    if not raw:
        return [], ["Output payload was empty; no claims extracted."]

    claims: list[GeneratedClaim] = []
    diags: list[str] = []

    def _walk(node: Any, path: str, depth: int, explicit_refs: list[ClaimEvidenceReference]) -> None:
        if depth > max_depth:
            diags.append(f"Max parsing depth ({max_depth}) exceeded at '{path}'; truncated.")
            return
        if isinstance(node, str):
            clean = _sanitize_str(node, max_text_len)
            if not clean:
                return
            sentences = [s.strip() for s in _SENTENCE_SPLIT.split(clean) if s.strip()]
            idx_offset = 0
            for sent in sentences:
                parsed, s_diags = _claims_from_sentence(sent, path, idx_offset, bundle, policy, explicit_refs)
                claims.extend(parsed)
                diags.extend(s_diags)
                idx_offset += len(parsed)
        elif isinstance(node, list):
            for i, item in enumerate(node[:50]):
                _walk(item, f"{path}[{i}]", depth + 1, explicit_refs)
        elif isinstance(node, dict):
            item_refs = _extract_explicit_refs(node) or explicit_refs
            for k, v in node.items():
                if k in ("confidence", "evidence_refs", "evidence_ids"):
                    continue
                next_path = f"{path}.{k}" if path else str(k)
                _walk(v, next_path, depth + 1, item_refs)

    _walk(raw, "", 0, [])
    return claims, list(dict.fromkeys(diags))
