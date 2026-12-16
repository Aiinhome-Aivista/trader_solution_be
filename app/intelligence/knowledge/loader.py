"""Cached, capability-scoped loader for the TradientX Financial Knowledge Base."""
import hashlib
import json
import logging
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from app.intelligence.knowledge.schema import (
    KnowledgeDocument,
    RegistryConfig,
)

log = logging.getLogger("app.intelligence.knowledge")

_DEFAULT_ROOT = Path(__file__).resolve().parent
_PRIORITY_RANK = {"mandatory": 0, "recommended": 1, "optional": 2}
_DICT_ITEM_RE = re.compile(r"^[a-z0-9_.-]+\s*:(?:\s|$)")
_UNSUPPORTED_YAML_RE = re.compile(r"(?:^---\s*$|^[&*]\S|:\s*[|>][-+]?\s*$)")


def _strip_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq and (i == 0 or line[i - 1].isspace()):
            return line[:i]
    return line


def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    if s in ("", "null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        inner = s[1:-1]
        return inner.replace('\\"', '"').replace("\\'", "'")
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_inline(inner)]
    if s.startswith("{") and s.endswith("}"):
        inner = s[1:-1].strip()
        if not inner:
            return {}
        out: dict[str, Any] = {}
        for part in _split_inline(inner):
            if ":" in part:
                k, v = part.split(":", 1)
                out[str(_parse_scalar(k))] = _parse_scalar(v)
        return out
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _split_inline(inner: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    in_sq = False
    in_dq = False
    depth = 0
    for ch in inner:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                parts.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return parts


def _parse_yaml_fallback(text: str) -> Any:
    """Minimal deterministic YAML subset parser used only when PyYAML is unavailable."""
    tokens: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        cleaned = _strip_comment(raw_line).rstrip()
        if not cleaned.strip():
            continue
        stripped = cleaned.strip()
        if _UNSUPPORTED_YAML_RE.match(stripped) or re.search(r":\s*[|>][-+]?\s*$", stripped):
            raise ValueError(f"Unsupported YAML construct on line {line_no}: {stripped}")
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        tokens.append((indent, stripped))

    def _parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(tokens):
            return {}, idx
        indent, line = tokens[idx]
        if line.startswith("- ") or line == "-":
            seq: list[Any] = []
            while idx < len(tokens):
                c_ind, c_line = tokens[idx]
                if c_ind < min_indent or not (c_line.startswith("- ") or c_line == "-"):
                    break
                if c_ind != indent:
                    break
                rest = c_line[1:].strip()
                if not rest:
                    val, idx = _parse_block(idx + 1, c_ind + 1)
                    seq.append(val)
                elif _DICT_ITEM_RE.match(rest) and not rest.startswith(('"', "'", "{", "[")):
                    k, v_part = rest.split(":", 1)
                    item: dict[str, Any] = {}
                    v_str = v_part.strip()
                    if v_str:
                        item[k.strip()] = _parse_scalar(v_str)
                        idx += 1
                    else:
                        nested, idx = _parse_block(idx + 1, c_ind + 2)
                        item[k.strip()] = nested
                    if idx < len(tokens) and tokens[idx][0] > c_ind and not tokens[idx][1].startswith("- "):
                        extra, idx = _parse_block(idx, c_ind + 2)
                        if isinstance(extra, dict):
                            item.update(extra)
                    seq.append(item)
                else:
                    seq.append(_parse_scalar(rest))
                    idx += 1
            return seq, idx

        mapping: dict[str, Any] = {}
        while idx < len(tokens):
            c_ind, c_line = tokens[idx]
            if c_ind < min_indent or c_line.startswith("- "):
                break
            if c_ind != indent:
                break
            if ":" not in c_line:
                raise ValueError(f"Invalid YAML mapping line: {c_line}")
            k, v_part = c_line.split(":", 1)
            key = str(_parse_scalar(k.strip()))
            v_str = v_part.strip()
            if v_str:
                mapping[key] = _parse_scalar(v_str)
                idx += 1
            else:
                if idx + 1 < len(tokens) and tokens[idx + 1][0] > c_ind:
                    val, idx = _parse_block(idx + 1, tokens[idx + 1][0])
                else:
                    val = {}
                    idx += 1
                mapping[key] = val
        return mapping, idx

    parsed, consumed = _parse_block(0, 0)
    if consumed != len(tokens):
        raise ValueError(f"YAML indentation/structure error near token {consumed + 1}: {tokens[consumed][1]}")
    return parsed


def load_yaml_file(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-not-found]
        return yaml.safe_load(text)
    except ModuleNotFoundError:
        return _parse_yaml_fallback(text)


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4 + 1)


_CONCEPT_CATEGORIES = (
    "market_structure",
    "market_breadth",
    "sector_analysis",
    "relative_strength",
    "volatility",
    "macroeconomics",
    "financial_ratios",
)


def _render_doc_lines(doc: KnowledgeDocument, index_symbol: str | None = None) -> list[str]:
    cat = doc.metadata.category
    c = doc.content
    lines: list[str] = []
    if cat in _CONCEPT_CATEGORIES:
        lines.append(f"[{doc.metadata.knowledge_id}] {c['title']}: {c['summary']}")
        for r in c.get("rules", []):
            lines.append(f"- ({r['rule_id']}) {r['statement']}")
        for p in c.get("prohibited_inferences", []):
            lines.append(f"- PROHIBITED: {p}")
    elif cat == "market_profile":
        lines.append(f"[{doc.metadata.knowledge_id}] Market {c['country']} ({c['currency']}, {c['timezone']}, {c['trading_hours_local']})")
        for r in c.get("conventions", []):
            lines.append(f"- ({r['rule_id']}) {r['statement']}")
    elif cat == "market_indices":
        sym_q = (index_symbol or "").strip().upper()
        for idx_spec in c.get("indices", []):
            if sym_q and sym_q not in (idx_spec["canonical_id"].upper(), (idx_spec.get("provider_symbol") or "").upper()):
                continue
            lines.append(
                f"[{doc.metadata.knowledge_id}:{idx_spec['canonical_id']}] {idx_spec['display_name']} "
                f"(benchmark={idx_spec.get('default_benchmark')}, weighting={idx_spec['weighting_methodology']}, "
                f"verification={idx_spec['verification_status']})"
            )
            for note in idx_spec.get("analytical_considerations", []):
                lines.append(f"- {note}")
            for lim in idx_spec.get("interpretation_limitations", []):
                lines.append(f"- LIMITATION: {lim}")
    elif cat == "market_conventions":
        for r in c.get("rules", []):
            lines.append(f"- ({r['rule_id']}) {r['statement']}")
        for grp, syms in (c.get("subgroups") or {}).items():
            lines.append(f"- Subgroup {grp}: {', '.join(syms)}")
    elif cat == "asset_class":
        lines.append(f"[{doc.metadata.knowledge_id}] Asset Class: {c['display_name']}")
        for item in c.get("pricing_conventions", []):
            lines.append(f"- Pricing: {item}")
        for item in c.get("missing_data_rules", []):
            lines.append(f"- Missing Data: {item}")
        for item in c.get("prohibited_inferences", []):
            lines.append(f"- PROHIBITED: {item}")
    elif cat == "methodology":
        lines.append(f"[{doc.metadata.knowledge_id}] {c['title']}")
        for r in c.get("rules", []):
            lines.append(f"- ({r['rule_id']}) {r['statement']}")
        for p in c.get("prohibited_inferences", []):
            lines.append(f"- PROHIBITED: {p}")
    elif cat == "glossary":
        for e in c.get("entries", []):
            lines.append(f"- {e['term']}: {e['definition']}")
    return lines


class KnowledgeBundle(BaseModel):
    capability: str
    market: str | None = None
    index_symbol: str | None = None
    asset_class: str | None = None
    selected_ids: list[str] = Field(default_factory=list)
    omitted_ids: list[str] = Field(default_factory=list)
    versions: dict[str, str] = Field(default_factory=dict)
    provenance: dict[str, list[dict]] = Field(default_factory=dict)
    stale_ids: list[str] = Field(default_factory=list)
    unverified_ids: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    estimated_tokens: int = 0
    version_hash: str
    sections: list[dict] = Field(default_factory=list)

    def render_rules(self) -> str:
        return "\n".join(line for sec in self.sections for line in sec.get("lines", []))


class KnowledgeLoader:
    """Loads, validates, caches, and selects scoped financial knowledge documents."""

    def __init__(self, root_dir: Path | None = None, *, stale_days: int = 180):
        self.root_dir = root_dir or _DEFAULT_ROOT
        self.stale_days = stale_days
        self.documents: dict[str, KnowledgeDocument] = {}
        self.registry: RegistryConfig | None = None
        self.diagnostics: list[str] = []
        self._load_all()

    def _load_all(self) -> None:
        reg_path = self.root_dir / "registry.yaml"
        if not reg_path.exists():
            self.diagnostics.append(f"Missing required knowledge registry: {reg_path}")
        else:
            try:
                self.registry = RegistryConfig.model_validate(load_yaml_file(reg_path))
            except (OSError, ValueError, ValidationError) as e:
                self.diagnostics.append(f"Invalid knowledge registry ({type(e).__name__}): {e}")

        required_set = set()
        if self.registry:
            for binding in self.registry.capabilities.values():
                required_set.update(binding.required_ids)

        for folder in ("concepts", "markets", "asset_classes", "methodologies", "glossary"):
            base = self.root_dir / folder
            if not base.exists():
                self.diagnostics.append(f"Optional knowledge directory missing: {folder}")
                continue
            for path in sorted(base.rglob("*.yaml")):
                try:
                    raw = load_yaml_file(path)
                    doc = KnowledgeDocument.model_validate(raw)
                    kid = doc.metadata.knowledge_id
                    if kid in self.documents:
                        self.diagnostics.append(f"Duplicate knowledge_id '{kid}' in {path.name}; keeping first.")
                        continue
                    self.documents[kid] = doc
                except (OSError, ValueError, ValidationError) as e:
                    msg = f"Failed loading knowledge file {path.relative_to(self.root_dir)}: {type(e).__name__}: {e}"
                    log.warning(msg)
                    self.diagnostics.append(msg)

        for req_id in sorted(required_set):
            if req_id not in self.documents:
                self.diagnostics.append(f"Required knowledge document '{req_id}' is missing or invalid.")

    def select(
        self,
        *,
        capability: str,
        market: str | None = None,
        index_symbol: str | None = None,
        asset_class: str | None = None,
        max_tokens_budget: int | None = None,
        reference_date: date | None = None,
    ) -> KnowledgeBundle:
        binding = self.registry.capabilities.get(capability) if self.registry else None
        budget = max_tokens_budget or (binding.default_max_tokens_budget if binding else 1200)
        mkt = (market or "").strip().upper()
        ac = (asset_class or "").strip().lower()

        req_ids = binding.required_ids if binding else []
        opt_ids = binding.optional_ids if binding else list(self.documents.keys())
        candidate_ids = list(dict.fromkeys([*req_ids, *opt_ids]))

        diags = list(self.diagnostics)
        candidates: list[tuple[int, int, str, KnowledgeDocument]] = []
        omitted: list[str] = []

        for kid in candidate_ids:
            doc = self.documents.get(kid)
            if doc is None:
                if kid in req_ids:
                    diags.append(f"Required knowledge '{kid}' unavailable for capability '{capability}'.")
                else:
                    diags.append(f"Optional knowledge '{kid}' unavailable for capability '{capability}'.")
                omitted.append(kid)
                continue
            mkts = {m.upper() for m in doc.metadata.applicable_markets}
            if not mkt:
                if "ALL" not in mkts:
                    continue
            elif "ALL" not in mkts and mkt not in mkts:
                continue
            acs = {a.lower() for a in doc.metadata.applicable_asset_classes}
            if ac and "all" not in acs and ac not in acs:
                continue
            is_req = 0 if kid in req_ids else 1
            prio = _PRIORITY_RANK.get(doc.metadata.priority, 1)
            candidates.append((is_req, prio, f"{100 - doc.metadata.precedence_level:03d}:{kid}", doc))

        # Deterministic ordering: required first, priority, higher precedence_level first, then knowledge_id
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))

        selected_ids: list[str] = []
        versions: dict[str, str] = {}
        provenance: dict[str, list[dict]] = {}
        stale_ids: list[str] = []
        unverified_ids: list[str] = []
        sections: list[dict] = []
        used_tokens = 0

        mandatory_tokens = 0
        required_budget_flagged = False

        for is_req, _, _, doc in candidates:
            kid = doc.metadata.knowledge_id
            lines = _render_doc_lines(doc, index_symbol=index_symbol)
            if not lines:
                continue
            # Mandatory documents (is_req == 0) are never truncated; optional documents respect token budget
            packed: list[str] = []
            for line in lines:
                t = _estimate_tokens(line)
                if is_req != 0 and used_tokens + t > budget:
                    break
                packed.append(line)
                used_tokens += t
                if is_req == 0:
                    mandatory_tokens += t
            if is_req == 0 and mandatory_tokens > budget and not required_budget_flagged:
                required_budget_flagged = True
            if not packed:
                omitted.append(kid)
                continue
            if len(packed) < len(lines):
                diags.append(f"Knowledge '{kid}' truncated at rule boundary to respect token budget ({budget}).")
            selected_ids.append(kid)
            versions[kid] = doc.metadata.version
            provenance[kid] = [s.model_dump() for s in doc.metadata.source_provenance]
            if doc.metadata.is_stale(reference_date=reference_date, max_age_days=self.stale_days):
                stale_ids.append(kid)
            if doc.metadata.verification_status in ("unverified", "requires_authoritative_verification"):
                unverified_ids.append(kid)
            if doc.metadata.category == "market_indices":
                sym_q = (index_symbol or "").strip().upper()
                for idx_spec in doc.content.get("indices", []):
                    if sym_q and sym_q not in (
                        idx_spec["canonical_id"].upper(),
                        (idx_spec.get("provider_symbol") or "").upper(),
                    ):
                        continue
                    if idx_spec.get("verification_status") in ("unverified", "requires_authoritative_verification"):
                        unverified_ids.append(f"{kid}:{idx_spec['canonical_id']}")
            sections.append({
                "knowledge_id": kid,
                "category": doc.metadata.category,
                "version": doc.metadata.version,
                "precedence_level": doc.metadata.precedence_level,
                "lines": packed,
            })

        if required_budget_flagged:
            diags.append(
                f"required_budget_exceeded: mandatory knowledge used {mandatory_tokens} tokens "
                f"(budget={budget}, excess={mandatory_tokens - budget})."
            )

        hash_blob = json.dumps(
            {
                "reg_ver": self.registry.version if self.registry else None,
                "cap": capability,
                "mkt": mkt,
                "idx": index_symbol,
                "ac": ac,
                "ver": versions,
                "sec": sections,
            },
            sort_keys=True,
        )
        version_hash = hashlib.sha256(hash_blob.encode()).hexdigest()[:16]

        return KnowledgeBundle(
            capability=capability,
            market=mkt or None,
            index_symbol=index_symbol,
            asset_class=ac or None,
            selected_ids=selected_ids,
            omitted_ids=omitted,
            versions=versions,
            provenance=provenance,
            stale_ids=stale_ids,
            unverified_ids=unverified_ids,
            diagnostics=diags,
            estimated_tokens=used_tokens,
            version_hash=version_hash,
            sections=sections,
        )


@lru_cache
def get_knowledge_loader() -> KnowledgeLoader:
    return KnowledgeLoader()
