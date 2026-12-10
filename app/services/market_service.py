"""Market service facade delegating to the unified MarketDataProvider."""
import time

from app.schemas.market import (
    AssetClass,
    MarketInstrument,
    OptionsChainResponse,
    PaginatedInstrumentsResponse,
)
from app.services.market_catalog import ALL_REFS, CATALOG_BY_CLASS, InstrumentRef
from app.services.market_provider import CANDLE_RANGES, INTRADAY, UpstreamError, YahooFinanceProvider

provider = YahooFinanceProvider()

__all__ = [
    "CANDLE_RANGES",
    "INTRADAY",
    "UpstreamError",
    "candles",
    "get_instrument_detail",
    "get_options_chain",
    "list_instruments",
    "news",
    "quotes",
    "search",
    "smc_read",
]


def quotes(symbols: list[str]) -> list[dict]:
    return provider.get_quotes_with_spark(symbols)


def candles(symbol: str, tf: str) -> list[dict]:
    return provider.get_candles(symbol, tf)


def smc_read(symbol: str, tf: str) -> dict | None:
    """Smart-money overlays for the same candles the chart shows (cached with them)."""
    import pandas as pd

    from app.analytics import smc

    def load():
        rows = candles(symbol, tf)
        if not rows:
            return None
        df = pd.DataFrame(rows)
        df.index = pd.to_datetime(df.pop("time"), unit="s")
        return smc.read(df, intraday=tf in INTRADAY)

    return provider._cached(f"smc:{symbol}:{tf}", 60, load)


def news(symbols: list[str], limit: int = 12) -> list[dict]:
    return provider.get_news(symbols, limit)


def search(q: str, limit: int = 10) -> list[dict]:
    return provider.search(q, limit)


def _infer_asset_class(quote_type: str | None, symbol: str) -> AssetClass:
    qt = (quote_type or "").upper()
    if qt == "ETF":
        return "etfs"
    if qt == "INDEX" or symbol.startswith("^"):
        return "indices"
    if qt == "CURRENCY" or symbol.endswith("=X"):
        return "forex"
    if qt == "CRYPTOCURRENCY":
        return "crypto"
    if qt == "FUTURE" or symbol.endswith("=F"):
        return "futures"
    if qt == "OPTION":
        return "options"
    return "stocks"


def _merge_instrument(ref: InstrumentRef | None, live: dict | None, fallback_symbol: str, asset_class: AssetClass) -> MarketInstrument:
    live = live or {}
    sym = live.get("symbol") or (ref.symbol if ref else fallback_symbol)
    return MarketInstrument(
        symbol=sym,
        name=live.get("name") or sym,
        assetClass=ref.asset_class if ref else asset_class,
        exchange=live.get("exchange") or (ref.exchange if ref else None),
        country=ref.country if ref else None,
        currency=live.get("currency"),
        price=live.get("price"),
        prevClose=live.get("prevClose"),
        change=live.change if hasattr(live, "change") else live.get("change"),
        changePct=live.get("changePct"),
        volume=live.get("volume"),
        dayHigh=live.get("dayHigh"),
        dayLow=live.get("dayLow"),
        high52=live.get("high52"),
        low52=live.get("low52"),
        asOf=live.get("asOf"),
        dataKind=provider.data_kind,
        source=provider.name,
        sector=ref.sector if ref else None,
        category=ref.category if ref else None,
        issuer=ref.issuer if ref else None,
        expenseRatio=ref.expense_ratio if ref else None,
        aum=live.get("aum"),
        indexType=ref.index_type if ref else None,
        baseCurrency=ref.base_currency if ref else None,
        quoteCurrency=ref.quote_currency if ref else None,
        bid=live.get("bid"),
        ask=live.get("ask"),
        spread=live.get("spread"),
        coin=ref.coin if ref else None,
        marketCap=live.get("marketCap"),
        underlying=live.get("underlying") or (ref.underlying if ref else None),
        expiry=live.get("expiry"),
        contractSize=ref.contract_size if ref else None,
        strike=live.get("strike"),
        openInterest=live.get("openInterest"),
    )


def _collect_facets(items: list[MarketInstrument]) -> dict[str, list[str]]:
    fields = {
        "country": lambda x: x.country,
        "exchange": lambda x: x.exchange,
        "category": lambda x: x.category,
        "issuer": lambda x: x.issuer,
        "sector": lambda x: x.sector,
        "indexType": lambda x: x.indexType,
        "baseCurrency": lambda x: x.baseCurrency,
        "quoteCurrency": lambda x: x.quoteCurrency,
        "coin": lambda x: x.coin,
        "underlying": lambda x: x.underlying,
    }
    facets: dict[str, list[str]] = {}
    for key, getter in fields.items():
        vals = sorted({v for item in items if (v := getter(item))})
        if vals:
            facets[key] = vals
    return facets


def list_instruments(
    asset_class: AssetClass,
    *,
    q: str = "",
    country: str = "",
    exchange: str = "",
    category: str = "",
    issuer: str = "",
    sector: str = "",
    index_type: str = "",
    base_currency: str = "",
    quote_currency: str = "",
    coin: str = "",
    underlying: str = "",
    min_aum: float | None = None,
    max_expense_ratio: float | None = None,
    min_market_cap: float | None = None,
    min_volume: int | None = None,
    max_spread: float | None = None,
    sort_by: str = "symbol",
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 20,
) -> PaginatedInstrumentsResponse:
    refs = CATALOG_BY_CLASS.get(asset_class, [])
    live_map = provider.get_batch_quotes([r.symbol for r in refs]) if refs else {}
    all_items = [_merge_instrument(ref, live_map.get(ref.symbol), ref.symbol, asset_class) for ref in refs]
    facets = _collect_facets(all_items)

    needle = q.strip().lower()
    filtered: list[MarketInstrument] = []
    for item in all_items:
        if (
            needle
            and needle not in item.symbol.lower()
            and needle not in item.name.lower()
            and needle not in (item.underlying or "").lower()
        ):
            continue
        if country and (item.country or "").lower() != country.lower():
            continue
        if exchange and (item.exchange or "").lower() != exchange.lower():
            continue
        if category and (item.category or "").lower() != category.lower():
            continue
        if issuer and (item.issuer or "").lower() != issuer.lower():
            continue
        if sector and (item.sector or "").lower() != sector.lower():
            continue
        if index_type and (item.indexType or "").lower() != index_type.lower():
            continue
        if base_currency and (item.baseCurrency or "").lower() != base_currency.lower():
            continue
        if quote_currency and (item.quoteCurrency or "").lower() != quote_currency.lower():
            continue
        if coin and (item.coin or "").lower() != coin.lower():
            continue
        if underlying and (item.underlying or "").lower() != underlying.lower():
            continue
        if min_aum is not None and (item.aum is None or item.aum < min_aum):
            continue
        if max_expense_ratio is not None and (item.expenseRatio is None or item.expenseRatio > max_expense_ratio):
            continue
        if min_market_cap is not None and (item.marketCap is None or item.marketCap < min_market_cap):
            continue
        if min_volume is not None and (item.volume is None or item.volume < min_volume):
            continue
        if max_spread is not None and (item.spread is None or item.spread > max_spread):
            continue
        filtered.append(item)

    reverse = sort_dir.lower() == "desc"

    def sort_key(item: MarketInstrument):
        val = getattr(item, sort_by, None)
        if val is None:
            return (1, 0 if isinstance(val, (int, float)) else "")
        if isinstance(val, str):
            return (0, val.lower())
        return (0, val)

    # Keep None values at the bottom regardless of asc/desc
    non_null = [x for x in filtered if getattr(x, sort_by, None) is not None]
    nulls = [x for x in filtered if getattr(x, sort_by, None) is None]
    non_null.sort(key=sort_key, reverse=reverse)
    ordered = non_null + nulls

    total = len(ordered)
    start = max(0, (page - 1) * page_size)
    paged = ordered[start : start + page_size]
    timestamps = [x.asOf for x in all_items if x.asOf]
    as_of = max(timestamps) if timestamps else int(time.time())

    return PaginatedInstrumentsResponse(
        assetClass=asset_class,
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        dataKind=provider.data_kind,
        source=provider.name,
        asOf=as_of,
        facets=facets,
    )


def get_options_chain(
    underlying: str,
    *,
    expiration: int | None = None,
    option_type: str = "",
    min_strike: float | None = None,
    max_strike: float | None = None,
    min_oi: int | None = None,
    min_iv: float | None = None,
    q: str = "",
    sort_by: str = "strike",
    sort_dir: str = "asc",
    page: int = 1,
    page_size: int = 25,
) -> OptionsChainResponse:
    raw = provider.get_options_chain(underlying, expiration)
    contracts = raw["contracts"]
    needle = q.strip().lower()

    filtered = []
    for c in contracts:
        if needle and needle not in c["contractSymbol"].lower():
            continue
        if option_type and c["optionType"] != option_type.lower():
            continue
        if min_strike is not None and c["strike"] < min_strike:
            continue
        if max_strike is not None and c["strike"] > max_strike:
            continue
        if min_oi is not None and (c["openInterest"] is None or c["openInterest"] < min_oi):
            continue
        if min_iv is not None and (c["impliedVolatility"] is None or c["impliedVolatility"] < min_iv):
            continue
        filtered.append(c)

    reverse = sort_dir.lower() == "desc"
    non_null = [x for x in filtered if x.get(sort_by) is not None]
    nulls = [x for x in filtered if x.get(sort_by) is None]
    non_null.sort(key=lambda x: x[sort_by].lower() if isinstance(x[sort_by], str) else x[sort_by], reverse=reverse)
    ordered = non_null + nulls

    total = len(ordered)
    start = max(0, (page - 1) * page_size)
    paged = ordered[start : start + page_size]

    return OptionsChainResponse(
        underlying=raw["underlying"],
        underlyingName=raw["underlyingName"],
        underlyingPrice=raw["underlyingPrice"],
        currency=raw["currency"],
        exchange=raw["exchange"],
        expirations=raw["expirations"],
        selectedExpiration=raw["selectedExpiration"],
        items=paged,
        total=total,
        page=page,
        pageSize=page_size,
        dataKind=provider.data_kind,
        source=provider.name,
        asOf=raw["asOf"],
    )


def get_instrument_detail(symbol: str) -> MarketInstrument:
    sym = symbol.strip().upper()
    ref = ALL_REFS.get(sym)
    live_map = provider.get_batch_quotes([sym])
    live = live_map.get(sym)
    asset_class = ref.asset_class if ref else _infer_asset_class(live.get("quoteType") if live else None, sym)
    return _merge_instrument(ref, live, sym, asset_class)
