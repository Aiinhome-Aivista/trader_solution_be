"""Deterministic market and asset-class context resolver backed by Phase 2A knowledge."""
from app.intelligence.context.models import (
    ASSET_CLASS_ALIASES,
    MARKET_ALIASES,
    SUPPORTED_MARKETS,
    IndexLookup,
    MarketCatalog,
    load_market_catalog,
)
from app.intelligence.contracts.common import ProvenanceRef, ResolutionStatus, SupportedAssetClass, SupportedMarket
from app.intelligence.contracts.context import BenchmarkSource, ContextSpec


def _norm_asset_class(raw: str | None) -> tuple[SupportedAssetClass | None, str | None]:
    if raw is None or not raw.strip():
        return None, None
    key = raw.strip().lower().replace("-", "_").replace(" ", "_")
    mapped = ASSET_CLASS_ALIASES.get(key)
    if mapped is None:
        return None, f"Unsupported or unrecognized asset_class '{raw.strip()}'."
    return mapped, None


def _norm_market(raw: str | None) -> tuple[str | None, bool]:
    """Return (normalized_market, is_supported)."""
    if raw is None or not raw.strip():
        return None, False
    key = raw.strip().upper()
    canon = MARKET_ALIASES.get(key, key)
    return canon, canon in SUPPORTED_MARKETS


def _infer_asset_class_from_symbol(sym: str | None) -> SupportedAssetClass | None:
    if not sym:
        return None
    u = sym.strip().upper()
    if u.endswith("=X"):
        return "forex"
    if u.endswith("=F"):
        return "futures"
    if u.endswith(("-USD", "-USDT", "-INR")):
        return "crypto"
    if u.startswith("^"):
        return "etfs_indices"
    return None


def _infer_market_from_symbol(sym: str | None) -> str | None:
    if not sym:
        return None
    u = sym.strip().upper()
    if u.endswith((".NS", ".BO")):
        return "IN"
    return None


def _lookup_index(catalog: MarketCatalog, key: str | None) -> IndexLookup | None:
    if not key or not key.strip():
        return None
    return catalog.index_by_key.get(key.strip().upper())


def resolve_context(
    symbol: str | None = None,
    market: str | None = None,
    exchange: str | None = None,
    asset_class: str | None = None,
    index_symbol: str | None = None,
    benchmark_symbol: str | None = None,
) -> ContextSpec:
    """Deterministically resolve market, index, benchmark, and asset-class context without guessing or LLM calls."""
    catalog = load_market_catalog()
    warnings: list[str] = []
    unresolved: list[str] = []
    provenance: list[ProvenanceRef] = []
    has_conflict = False

    sym_clean = symbol.strip() if (symbol and symbol.strip()) else None
    ex_clean = exchange.strip().upper() if (exchange and exchange.strip()) else None
    idx_input = index_symbol.strip() if (index_symbol and index_symbol.strip()) else None
    bench_input = benchmark_symbol.strip() if (benchmark_symbol and benchmark_symbol.strip()) else None
    req_mkt_raw = market.strip() if (market and market.strip()) else None

    # 1. Asset-class resolution
    resolved_ac, ac_err = _norm_asset_class(asset_class)
    ac_status: ResolutionStatus
    if ac_err:
        warnings.append(ac_err)
        unresolved.append("asset_class")
        ac_status = "unresolved"
    elif resolved_ac is None:
        inferred_ac = _infer_asset_class_from_symbol(idx_input or sym_clean)
        if inferred_ac is not None:
            resolved_ac = inferred_ac
            ac_status = "partially_resolved"
            warnings.append(f"asset_class was omitted; inferred '{inferred_ac}' from symbol syntax.")
        else:
            ac_status = "unresolved"
            unresolved.append("asset_class")
            warnings.append("asset_class is missing or ambiguous.")
    else:
        ac_status = "resolved"

    # 2. Index lookup (explicit index_symbol first, then symbol if it matches a known index)
    idx_lookup = _lookup_index(catalog, idx_input)
    sym_idx_lookup = _lookup_index(catalog, sym_clean) if sym_clean else None
    if idx_input and idx_lookup is None:
        warnings.append(f"Unknown or unmapped index_symbol '{idx_input}'; index metadata not inferred.")
        unresolved.append("index_canonical_id")
    elif idx_lookup is None and sym_idx_lookup is not None and resolved_ac in (None, "etfs_indices"):
        idx_lookup = sym_idx_lookup
    elif idx_lookup and sym_idx_lookup and idx_lookup.spec["canonical_id"] != sym_idx_lookup.spec["canonical_id"]:
        has_conflict = True
        warnings.append(
            f"Supplied symbol '{sym_clean}' ({sym_idx_lookup.spec['canonical_id']}) conflicts with "
            f"index_symbol '{idx_input}' ({idx_lookup.spec['canonical_id']})."
        )

    # 3. Market resolution & conflict detection (never silently overwrite explicit user input)
    explicit_mkt, mkt_supported = _norm_market(market)
    ex_mkt = catalog.exchange_to_market.get(ex_clean) if ex_clean else None
    if ex_clean and ex_mkt is None:
        warnings.append(f"Exchange '{ex_clean}' is not in Phase 2A US/IN profiles.")

    sym_mkt = _infer_market_from_symbol(sym_clean) if resolved_ac in (None, "equities", "etfs_indices") else None
    idx_mkt = idx_lookup.market if idx_lookup else None

    resolved_mkt: SupportedMarket | None = None
    mkt_conflict = False
    if explicit_mkt and not mkt_supported:
        warnings.append(f"Unsupported market '{explicit_mkt}': only US and IN profiles are available in Phase 2A.")
        unresolved.extend(["market", "currency", "timezone"])
    else:
        candidate_mkt = explicit_mkt or ex_mkt or idx_mkt or sym_mkt
        if candidate_mkt in SUPPORTED_MARKETS:
            resolved_mkt = candidate_mkt  # type: ignore[assignment]
        if explicit_mkt and ex_mkt and explicit_mkt != ex_mkt:
            has_conflict = mkt_conflict = True
            warnings.append(f"Supplied market '{explicit_mkt}' conflicts with exchange '{ex_clean}' (market '{ex_mkt}').")
        if resolved_mkt and idx_mkt and resolved_mkt != idx_mkt:
            has_conflict = mkt_conflict = True
            warnings.append(f"Resolved market '{resolved_mkt}' conflicts with index market '{idx_mkt}'.")
        if resolved_mkt and sym_mkt and resolved_mkt != sym_mkt:
            has_conflict = mkt_conflict = True
            warnings.append(f"Resolved market '{resolved_mkt}' conflicts with symbol suffix market '{sym_mkt}'.")

    # 4. Profile metadata from Phase 2A
    profile = catalog.profiles.get(resolved_mkt) if resolved_mkt else None
    country = profile.get("country") if profile else None
    currency = profile.get("currency") if profile else None
    timezone = profile.get("timezone") if profile else None
    if resolved_mkt and resolved_mkt in catalog.profile_provenance:
        provenance.extend(catalog.profile_provenance[resolved_mkt])

    if profile is None:
        mkt_status: ResolutionStatus = "unresolved"
        if not (explicit_mkt and not mkt_supported):
            for fld in ("market", "currency", "timezone"):
                if fld not in unresolved:
                    unresolved.append(fld)
            if resolved_ac in ("forex", "crypto", "commodities"):
                warnings.append("Global asset class has no single country profile; market, currency, and timezone remain unresolved.")
            else:
                warnings.append("Market profile could not be resolved from Phase 2A US/IN profiles.")
    elif mkt_conflict:
        mkt_status = "partially_resolved"
    else:
        mkt_status = "resolved"

    # 5. Index fields & unverified status preservation
    out_idx_sym = idx_input
    out_idx_id: str | None = None
    out_idx_name: str | None = None
    out_idx_sym_verified: bool | None = None
    out_idx_ver_status = None
    default_primary_bench: str | None = None
    peer_benches: list[str] = []
    contextual_benches: list[str] = []

    if idx_lookup:
        spec = idx_lookup.spec
        out_idx_sym = idx_input or spec.get("provider_symbol")
        out_idx_id = spec.get("canonical_id")
        out_idx_name = spec.get("display_name")
        out_idx_sym_verified = bool(spec.get("symbol_verified", False))
        out_idx_ver_status = spec.get("verification_status")
        default_primary_bench = spec.get("default_benchmark")
        peer_benches = list(spec.get("peer_benchmarks") or [])
        contextual_benches = list(spec.get("contextual_benchmarks") or [])
        provenance.extend(idx_lookup.provenance)
        if not out_idx_sym_verified or out_idx_ver_status in ("unverified", "requires_authoritative_verification"):
            warnings.append(
                f"Index '{out_idx_id}' has verification_status='{out_idx_ver_status}' "
                f"(symbol_verified={out_idx_sym_verified}); provider symbol is not an authoritative exchange ID."
            )

    # 6. Contextual benchmark resolution (explicit takes precedence; never promote peer/contextual to primary)
    bench_source: BenchmarkSource
    bench_status: ResolutionStatus
    if bench_input is not None:
        out_primary_bench: str | None = bench_input
        bench_source = "explicit"
        bench_lookup = _lookup_index(catalog, bench_input)
        if bench_lookup and resolved_mkt and bench_lookup.market != resolved_mkt:
            has_conflict = True
            bench_status = "partially_resolved"
            warnings.append(
                f"Supplied benchmark '{bench_input}' belongs to market '{bench_lookup.market}', "
                f"which is incompatible with '{resolved_mkt}'."
            )
        else:
            bench_status = "resolved"
            if bench_lookup is None:
                warnings.append(f"Supplied benchmark '{bench_input}' is not in Phase 2A index profiles; preserved as given.")
    elif default_primary_bench:
        out_primary_bench = default_primary_bench
        bench_source = "knowledge_default"
        bench_status = "resolved"
    else:
        out_primary_bench = None
        bench_source = "unresolved"
        bench_status = "unresolved"
        if resolved_ac in ("equities", "etfs_indices", None):
            unresolved.append("benchmark_symbol")
            warnings.append("No justified primary benchmark mapping exists in Phase 2A profiles; primary_benchmark left unresolved.")

    # 7. Overall resolution status
    if (explicit_mkt and not mkt_supported) or (mkt_status == "unresolved" and ac_status == "unresolved"):
        status: ResolutionStatus = "unresolved"
    elif has_conflict or unresolved or mkt_status != "resolved" or ac_status != "resolved":
        status = "partially_resolved"
    else:
        status = "resolved"

    # Deduplicate provenance while preserving order
    seen_prov: set[tuple[str, str | None]] = set()
    unique_prov: list[ProvenanceRef] = []
    for p in provenance:
        k = (p.source_id, p.reference)
        if k not in seen_prov:
            seen_prov.add(k)
            unique_prov.append(p)

    return ContextSpec(
        market=resolved_mkt,
        requested_market=req_mkt_raw,
        country=country,
        exchange=ex_clean,
        currency=currency,
        timezone=timezone,
        symbol=sym_clean,
        index_symbol=out_idx_sym,
        index_canonical_id=out_idx_id,
        index_display_name=out_idx_name,
        index_symbol_verified=out_idx_sym_verified,
        index_verification_status=out_idx_ver_status,
        benchmark_symbol=out_primary_bench,
        primary_benchmark=out_primary_bench,
        peer_benchmarks=peer_benches,
        contextual_benchmarks=contextual_benches,
        benchmark_source=bench_source,
        benchmark_status=bench_status,
        asset_class=resolved_ac,
        asset_class_status=ac_status,
        market_status=mkt_status,
        resolution_status=status,
        unresolved_fields=list(dict.fromkeys(unresolved)),
        resolution_warnings=list(dict.fromkeys(warnings)),
        provenance=unique_prov,
    )
