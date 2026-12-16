"""Normalization tables and Phase 2A knowledge-derived lookup helpers for context resolution."""
from dataclasses import dataclass

from app.intelligence.contracts.common import ProvenanceRef, SupportedAssetClass
from app.intelligence.knowledge import get_knowledge_loader

SUPPORTED_MARKETS = frozenset({"US", "IN"})

MARKET_ALIASES: dict[str, str] = {
    "US": "US",
    "USA": "US",
    "UNITED STATES": "US",
    "INDIA": "IN",
    "IN": "IN",
}

ASSET_CLASS_ALIASES: dict[str, SupportedAssetClass] = {
    "equity": "equities",
    "equities": "equities",
    "stock": "equities",
    "stocks": "equities",
    "etf": "etfs_indices",
    "etfs": "etfs_indices",
    "index": "etfs_indices",
    "indices": "etfs_indices",
    "etfs_indices": "etfs_indices",
    "fx": "forex",
    "forex": "forex",
    "currency": "forex",
    "crypto": "crypto",
    "cryptocurrency": "crypto",
    "cryptocurrencies": "crypto",
    "future": "futures",
    "futures": "futures",
    "option": "options",
    "options": "options",
    "bond": "bonds_rates",
    "bonds": "bonds_rates",
    "rates": "bonds_rates",
    "bonds_rates": "bonds_rates",
    "commodity": "commodities",
    "commodities": "commodities",
}


@dataclass(frozen=True)
class IndexLookup:
    market: str
    spec: dict
    provenance: tuple[ProvenanceRef, ...]


@dataclass(frozen=True)
class MarketCatalog:
    profiles: dict[str, dict]
    profile_provenance: dict[str, tuple[ProvenanceRef, ...]]
    exchange_to_market: dict[str, str]
    index_by_key: dict[str, IndexLookup]


def load_market_catalog() -> MarketCatalog:
    """Build deterministic lookup tables strictly from Phase 2A knowledge documents."""
    loader = get_knowledge_loader()
    profiles: dict[str, dict] = {}
    profile_prov: dict[str, tuple[ProvenanceRef, ...]] = {}
    exchange_to_market: dict[str, str] = {}
    index_by_key: dict[str, IndexLookup] = {}

    for mkt_code, doc_id in (("US", "market.us.profile"), ("IN", "market.in.profile")):
        doc = loader.documents.get(doc_id)
        if not doc:
            continue
        profiles[mkt_code] = doc.content
        profile_prov[mkt_code] = tuple(
            ProvenanceRef(
                source_id=s.source_id,
                source_type=s.source_type,
                title=s.title,
                reference=s.reference,
                version=doc.metadata.version,
            )
            for s in doc.metadata.source_provenance
        )
        for ex in doc.content.get("exchanges", []):
            exchange_to_market[str(ex).strip().upper()] = mkt_code

    for mkt_code, doc_id in (("US", "market.us.indices"), ("IN", "market.in.indices")):
        doc = loader.documents.get(doc_id)
        if not doc:
            continue
        doc_prov = tuple(
            ProvenanceRef(
                source_id=s.source_id,
                source_type=s.source_type,
                title=s.title,
                reference=s.reference,
                version=doc.metadata.version,
            )
            for s in doc.metadata.source_provenance
        )
        for idx_spec in doc.content.get("indices", []):
            spec_prov = tuple(
                ProvenanceRef(
                    source_id=s["source_id"],
                    source_type=s["source_type"],
                    title=s.get("title"),
                    reference=s.get("reference"),
                    version=doc.metadata.version,
                )
                for s in idx_spec.get("source_provenance", [])
            ) or doc_prov
            entry = IndexLookup(market=mkt_code, spec=idx_spec, provenance=spec_prov)
            for raw_key in (
                idx_spec.get("canonical_id"),
                idx_spec.get("provider_symbol"),
                idx_spec.get("display_name"),
            ):
                if raw_key:
                    index_by_key[str(raw_key).strip().upper()] = entry

    return MarketCatalog(
        profiles=profiles,
        profile_provenance=profile_prov,
        exchange_to_market=exchange_to_market,
        index_by_key=index_by_key,
    )
