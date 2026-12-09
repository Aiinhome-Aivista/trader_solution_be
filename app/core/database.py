from collections.abc import Iterator
from datetime import UTC, datetime

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    """Naive UTC datetime. All timestamps are stored as UTC in DATETIME(6)."""
    return datetime.now(UTC).replace(tzinfo=None)


def make_engine(database: str | None = None) -> Engine:
    return create_engine(
        get_settings().database_url(database),
        pool_size=5,
        max_overflow=10,
        pool_pre_ping=True,  # remote server: drop dead connections transparently
        pool_recycle=1800,
        connect_args={"connect_timeout": 10},
    )


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """One session per request. Services decide when to commit."""
    with SessionLocal() as session:
        yield session
