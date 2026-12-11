from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import app
from app.services import events_cache as ec
from app.services import news_service as ns
from app.workers import news_events_tasks as tasks


def _fake_db():
    yield MagicMock()


def test_events_cache_set_get_delete_and_lock():
    ec.cache_set("test:phase6:key", {"hello": "world"}, ttl=60)
    assert ec.cache_get("test:phase6:key") == {"hello": "world"}
    ec.cache_delete("test:phase6:key")
    assert ec.cache_get("test:phase6:key") is None

    assert ec.acquire_job_lock("phase6_job_test", ttl=60) is True
    assert ec.acquire_job_lock("phase6_job_test", ttl=60) is False


def test_news_watchlist_symbols_filtering():
    articles = [
        {
            "providerArticleId": "1",
            "headline": "Apple launches new chip",
            "summary": None,
            "contentUrl": "https://example.com/1",
            "imageUrl": None,
            "publisher": "Reuters",
            "category": "Stocks",
            "relatedSymbols": ["AAPL"],
            "publishedAt": 1700000100,
            "source": "Yahoo Finance",
            "fetchedAt": 1700000200,
        },
        {
            "providerArticleId": "2",
            "headline": "Oil prices rise",
            "summary": None,
            "contentUrl": "https://example.com/2",
            "imageUrl": None,
            "publisher": "Bloomberg",
            "category": "Commodities",
            "relatedSymbols": ["CL=F"],
            "publishedAt": 1700000050,
            "source": "Yahoo Finance",
            "fetchedAt": 1700000200,
        },
    ]
    with (
        patch.object(ns.provider, "fetch_market_news", return_value=(articles, "Yahoo Finance")),
        patch.object(ns, "_cache_get", return_value=None),
        patch.object(ns, "_cache_set"),
    ):
        res = ns.get_market_news(None, symbols="AAPL,MSFT")
    assert res.total == 1
    assert res.items[0].providerArticleId == "1"


def test_celery_sync_tasks_respect_lock_and_run():
    with (
        patch.object(tasks, "acquire_job_lock", return_value=False),
    ):
        assert tasks.sync_market_news() == {"status": "skipped_locked"}

    fake_res = MagicMock(total=5, source="Yahoo Finance")
    with (
        patch.object(tasks, "acquire_job_lock", return_value=True),
        patch.object(tasks, "SessionLocal", return_value=MagicMock()),
        patch.object(tasks.news_service, "get_market_news", return_value=fake_res),
    ):
        out = tasks.sync_market_news()
    assert out == {"status": "ok", "total": 5}


def test_all_seven_news_and_events_endpoints():
    app.dependency_overrides[get_db] = _fake_db
    client = TestClient(app)
    try:
        with (
            patch("app.services.news_service.provider.fetch_market_news", return_value=([], "Yahoo Finance")),
            patch("app.services.news_service.provider.fetch_company_news", return_value=([], "Yahoo Finance")),
            patch("app.services.economic_service.provider.fetch_events", return_value=([], "None configured", False)),
            patch("app.services.earnings_service.provider.fetch_earnings", return_value=([], "None configured", False)),
            patch("app.services.dividend_service.provider.fetch_dividends", return_value=([], "Yahoo Finance")),
            patch("app.services.ipo_corporate_service.ipo_provider.fetch_ipos", return_value=([], "None configured", False)),
            patch("app.services.ipo_corporate_service.corp_provider.fetch_actions", return_value=([], "Yahoo Finance")),
        ):
            for url in (
                "/api/v1/news",
                "/api/v1/news/company/AAPL",
                "/api/v1/events/economic?q=CPI",
                "/api/v1/events/earnings",
                "/api/v1/events/dividends",
                "/api/v1/events/ipos",
                "/api/v1/events/corporate-actions",
            ):
                r = client.get(url)
                assert r.status_code == 200, f"{url} returned {r.status_code}: {r.text}"
    finally:
        app.dependency_overrides.clear()
