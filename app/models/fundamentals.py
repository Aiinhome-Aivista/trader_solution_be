from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Date, Double, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, utcnow
from app.models.user import DT

_OPTS = {"mysql_engine": "InnoDB"}


class Instrument(Base):
    """Minimal instrument registry so fundamentals rows can reference an instrument id."""

    __tablename__ = "instruments"
    __table_args__ = _OPTS

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str | None] = mapped_column(String(255))
    exchange: Mapped[str | None] = mapped_column(String(64))
    asset_class: Mapped[str] = mapped_column(String(20), default="stocks")
    currency: Mapped[str | None] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class CompanyProfile(Base):
    __tablename__ = "company_profiles"
    __table_args__ = (UniqueConstraint("instrument_id", name="uq_company_profiles_instrument"), _OPTS)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("instruments.id", ondelete="CASCADE"))
    symbol: Mapped[str] = mapped_column(String(32))
    company_name: Mapped[str | None] = mapped_column(String(255))
    sector: Mapped[str | None] = mapped_column(String(128))
    industry: Mapped[str | None] = mapped_column(String(192))
    country: Mapped[str | None] = mapped_column(String(96))
    exchange: Mapped[str | None] = mapped_column(String(96))
    currency: Mapped[str | None] = mapped_column(String(8))
    website: Mapped[str | None] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    market_cap: Mapped[float | None] = mapped_column(Double)
    source: Mapped[str] = mapped_column(String(20))
    updated_at: Mapped[datetime] = mapped_column(DT, default=utcnow, onupdate=utcnow)


class FinancialStatement(Base):
    """One reporting period of one statement. One row per (instrument, statement, period type, period end):
    a later fetch only replaces it when it is at least as complete (see repository)."""

    __tablename__ = "financial_statements"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "statement_type", "period_type", "period_end_date", name="uq_fin_stmt_period"
        ),
        Index("ix_fin_stmt_lookup", "instrument_id", "statement_type", "period_type", "period_end_date"),
        _OPTS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("instruments.id", ondelete="CASCADE"))
    statement_type: Mapped[str] = mapped_column(String(10))  # income | balance | cashflow
    period_type: Mapped[str] = mapped_column(String(10))  # annual | quarterly
    fiscal_year: Mapped[int | None] = mapped_column(Integer)
    fiscal_period: Mapped[str | None] = mapped_column(String(4))
    period_end_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(8))
    financial_data: Mapped[dict] = mapped_column(JSON)  # {canonical_key: number | null}
    source: Mapped[str] = mapped_column(String(20))
    reported_at: Mapped[date | None] = mapped_column(Date)
    fetched_at: Mapped[datetime] = mapped_column(DT, default=utcnow)


class FinancialRatio(Base):
    """Provider-reported ratios (internally calculated ratios are derived on read, never stored)."""

    __tablename__ = "financial_ratios"
    __table_args__ = (
        UniqueConstraint("instrument_id", "period_type", "period_end_date", name="uq_fin_ratio_period"),
        Index("ix_fin_ratio_lookup", "instrument_id", "period_type", "period_end_date"),
        _OPTS,
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("instruments.id", ondelete="CASCADE"))
    period_type: Mapped[str] = mapped_column(String(10))
    fiscal_year: Mapped[int | None] = mapped_column(Integer)
    period_end_date: Mapped[date] = mapped_column(Date)
    ratio_data: Mapped[dict] = mapped_column(JSON)
    source: Mapped[str] = mapped_column(String(20))
    fetched_at: Mapped[datetime] = mapped_column(DT, default=utcnow)
