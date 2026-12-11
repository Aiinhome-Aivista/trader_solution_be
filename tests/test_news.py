from unittest.mock import MagicMock, patch

import pytest

from app.schemas.news import NEWS_CATEGORIES
from app.services import news_service as ns
from app.services.news_provider import FinancialNewsProvider, NewsProviderError


def _sample_article(idx: int, *, source: str = "Yahoo Finance", image: str | None = None, summary: str | None = None, pub: str = "Reuters"):
    return {
        "providerArticleId": f"art-{idx}",
        "headline": f"Market update {idx} on Apple",
        "summary": summary,
        "contentUrl": f"https://example.com/news/{idx}",
        "imageUrl": image,
        "publisher": pub,
        "category": "Stocks",
        "relatedSymbols": ["AAPL"],
        "publishedAt": 1700000000 + idx * 60,
        "source": source,
        "fetchedAt": 1700001000,
    }


def test_news_categories_include_required_set():
    assert "All News" in NEWS_CATEGORIES
    assert "Global Markets" in NEWS_CATEGORIES
    assert "Central Banks" in NEWS_CATEGORIES
    assert len(NEWS_CATEGORIES) == 12


def test_provider_dedupe_and_fallback():
    fp = FinancialNewsProvider()
    a1 = _sample_article(1, source="Finnhub")
    a1_dup = _sample_article(1, source="Finnhub")
    a2 = _sample_article(2, source="Yahoo Finance")

    mock_finnhub = MagicMock()
    mock_finnhub.name = "Finnhub"
    mock_finnhub.is_configured.return_value = True
    mock_finnhub.fetch_market_news.side_effect = NewsProviderError("429")

    mock_yahoo = MagicMock()
    mock_yahoo.name = "Yahoo Finance"
    mock_yahoo.is_configured.return_value = True
    mock_yahoo.fetch_market_news.return_value = [a1, a1_dup, a2]

    fp.adapters = [mock_finnhub, mock_yahoo]
    items, src = fp.fetch_market_news("All News")
    assert src == "Yahoo Finance"
    assert len(items) == 2


def test_provider_raises_when_all_fail():
    fp = FinancialNewsProvider()
    mock_yahoo = MagicMock()
    mock_yahoo.name = "Yahoo Finance"
    mock_yahoo.is_configured.return_value = True
    mock_yahoo.fetch_market_news.side_effect = NewsProviderError("timeout")
    fp.adapters = [mock_yahoo]
    with pytest.raises(NewsProviderError):
        fp.fetch_market_news("All News")


def test_market_news_filter_sort_pagination_and_missing_fields():
    articles = [
        _sample_article(1, image=None, summary=None, pub="Reuters"),
        _sample_article(2, image="https://img/2.jpg", summary="Detailed summary", pub="Bloomberg"),
        _sample_article(3, image=None, summary="Apple earnings", pub="Reuters"),
    ]
    with (
        patch.object(ns.provider, "fetch_market_news", return_value=(articles, "Yahoo Finance")),
        patch.object(ns, "_cache_get", return_value=None),
        patch.object(ns, "_cache_set"),
    ):
        res = ns.get_market_news(None, category="Stocks", publisher="Reuters", sort_by="latest", page=1, page_size=1)
    assert res.total == 2
    assert len(res.items) == 1
    assert res.items[0].providerArticleId == "art-3"
    assert res.items[0].imageUrl is None
    assert "Reuters" in res.publishers
    assert "Bloomberg" in res.publishers


def test_company_news_enriches_company_metadata():
    articles = [_sample_article(1, pub="CNBC")]
    fake_detail = MagicMock(name="Apple Inc.", exchange="NASDAQ")
    fake_detail.name = "Apple Inc."
    with (
        patch.object(ns.provider, "fetch_company_news", return_value=(articles, "Yahoo Finance")),
        patch.object(ns, "_cache_get", return_value=None),
        patch.object(ns, "_cache_set"),
        patch.object(ns.ms, "get_instrument_detail", return_value=fake_detail),
    ):
        res = ns.get_company_news(None, "AAPL", page=1, page_size=10)
    assert res.symbol == "AAPL"
    assert res.companyName == "Apple Inc."
    assert res.exchange == "NASDAQ"
    assert res.total == 1
    assert res.dataKind == "delayed"
