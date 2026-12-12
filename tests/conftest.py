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
        for t in (
            "financial_ratios", "financial_statements", "company_profiles", "instruments",
            "llm_usage", "audit_logs", "refresh_tokens", "user_preferences", "user_roles", "users",
        ):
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
