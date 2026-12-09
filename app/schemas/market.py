from typing import Literal

from pydantic import BaseModel

AssetClass = Literal["stocks", "etfs", "indices", "forex", "crypto", "futures", "options"]
DataKind = Literal["live", "delayed", "historical", "demo"]


class MarketInstrument(BaseModel):
    symbol: str
    name: str
    assetClass: AssetClass
    exchange: str | None = None
    country: str | None = None
    currency: str | None = None
    price: float | None = None
    prevClose: float | None = None
    change: float | None = None
    changePct: float | None = None
    volume: int | None = None
    dayHigh: float | None = None
    dayLow: float | None = None
    high52: float | None = None
    low52: float | None = None
    asOf: int | None = None
    dataKind: DataKind = "delayed"
    source: str = "Yahoo Finance"

    # Asset-specific optional fields
    sector: str | None = None
    category: str | None = None
    issuer: str | None = None
    expenseRatio: float | None = None
    aum: float | None = None
    indexType: str | None = None
    baseCurrency: str | None = None
    quoteCurrency: str | None = None
    bid: float | None = None
    ask: float | None = None
    spread: float | None = None
    coin: str | None = None
    marketCap: float | None = None
    underlying: str | None = None
    expiry: str | None = None
    contractSize: str | None = None
    strike: float | None = None
    optionType: Literal["call", "put"] | None = None
    openInterest: int | None = None
    impliedVolatility: float | None = None


class PaginatedInstrumentsResponse(BaseModel):
    assetClass: AssetClass
    items: list[MarketInstrument]
    total: int
    page: int
    pageSize: int
    dataKind: DataKind = "delayed"
    source: str = "Yahoo Finance"
    asOf: int | None = None
    facets: dict[str, list[str]] = {}


class OptionContract(BaseModel):
    contractSymbol: str
    underlying: str
    optionType: Literal["call", "put"]
    strike: float
    expiration: int
    expiryDate: str
    lastPrice: float | None = None
    change: float | None = None
    changePct: float | None = None
    bid: float | None = None
    ask: float | None = None
    volume: int | None = None
    openInterest: int | None = None
    impliedVolatility: float | None = None
    inTheMoney: bool = False


class OptionsChainResponse(BaseModel):
    underlying: str
    underlyingName: str | None = None
    underlyingPrice: float | None = None
    currency: str | None = None
    exchange: str | None = None
    expirations: list[int]
    selectedExpiration: int | None = None
    items: list[OptionContract]
    total: int
    page: int
    pageSize: int
    dataKind: DataKind = "delayed"
    source: str = "Yahoo Finance"
    asOf: int | None = None
