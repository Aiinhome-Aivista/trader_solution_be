from typing import Literal

from pydantic import BaseModel

NEWS_CATEGORIES: list[str] = [
    "All News",
    "Global Markets",
    "Stocks",
    "ETFs",
    "Forex",
    "Commodities",
    "Crypto",
    "Economy",
    "Central Banks",
    "Technology",
    "Banking & Finance",
    "Geopolitics",
]

DataKind = Literal["live", "delayed", "historical", "demo"]


class NewsArticle(BaseModel):
    providerArticleId: str
    headline: str
    summary: str | None = None
    contentUrl: str
    imageUrl: str | None = None
    videoUrl: str | None = None
    publisher: str
    category: str
    relatedSymbols: list[str] = []
    publishedAt: int
    source: str
    fetchedAt: int


class PaginatedNewsResponse(BaseModel):
    items: list[NewsArticle]
    total: int
    page: int
    pageSize: int
    publishers: list[str] = []
    sources: list[str] = []
    dataKind: DataKind = "delayed"
    source: str
    asOf: int


class CompanyNewsResponse(BaseModel):
    symbol: str
    companyName: str
    exchange: str | None = None
    items: list[NewsArticle]
    total: int
    page: int
    pageSize: int
    dataKind: DataKind = "delayed"
    source: str
    asOf: int
