import pymysql
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.core import ratelimit
from app.core.config import get_settings
from app.core.database import get_db, make_engine
from app.main import app

settings = get_settings()
TEST_DB = settings.mysql_test_database


def _ensure_test_db() -> None:
    assert TEST_DB and TEST_DB != settings.mysql_database, "MYSQL_TEST_DATABASE must differ from MYSQL_DATABASE"
    conn = pymysql.connect(
        host=settings.mysql_host, port=settings.mysql_port, user=settings.mysql_user,
        password=settings.mysql_password, connect_timeout=10,
    )
    with conn.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{TEST_DB}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
    conn.close()


@pytest.fixture(scope="session")
def engine():
    _ensure_test_db()
    cfg = Config("alembic.ini")
    cfg.cmd_opts = type("O", (), {"x": [f"database={TEST_DB}"]})()  # `-x database=...`
    command.upgrade(cfg, "head")
    eng = make_engine(TEST_DB)
    yield eng
    eng.dispose()


@pytest.fixture
def client(engine):
    Session = sessionmaker(bind=engine, expire_on_commit=False)

    def override():
        with Session() as s:
            yield s

    app.dependency_overrides[get_db] = override
    ratelimit.reset_local()
    with engine.begin() as c:
        c.execute(text("SET FOREIGN_KEY_CHECKS=0"))
        for t in ("llm_usage", "audit_logs", "refresh_tokens", "user_preferences", "user_roles", "users"):
            c.execute(text(f"TRUNCATE TABLE {t}"))
        c.execute(text("SET FOREIGN_KEY_CHECKS=1"))
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()


@pytest.fixture
def engine_session(engine):
    with sessionmaker(bind=engine)() as s:
        yield s


def register(client, email="trader@example.com", password="correct-horse-1", name="Test Trader"):
    return client.post("/api/v1/auth/register", json={"email": email, "password": password, "name": name})


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(autouse=True)
def _no_live_event_providers(monkeypatch):
    """Tests must never depend on third-party availability: block real provider HTTP and reset provider state."""
    from app.providers.events import base
    from app.providers.events.economic import central_banks, official_releases, showmytrades
    from app.providers.events.ipo import ipos_markets, sec_edgar, xflot
    from app.services import events_cache

    def _blocked(*a, **k):
        raise base.ProviderFetchError("network disabled in tests")

    for mod in (base, showmytrades, ipos_markets, xflot, central_banks, official_releases, sec_edgar):
        monkeypatch.setattr(mod, "fetch_json", _blocked)
    base.reset_health()
    events_cache._mem_cache.clear()
    yield
    base.reset_health()
