from datetime import date, datetime

from sqlalchemy import JSON, BigInteger, Date, Float, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, utcnow

DT = DATETIME(fsp=6)


class CompanyProfile(Base):
    __tablename__ = "company_profiles"
    __table_args__ = (
        Index("uq_company_profiles_symbol", "symbol", unique=True),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(120), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    exchange: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    website: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow, onupdate=utcnow)


class FinancialStatement(Base):
    __tablename__ = "financial_statements"
    __table_args__ = (
        Index(
            "uq_fin_stmt_inst_type_period_end_src",
            "instrument_id",
            "statement_type",
            "period_type",
            "period_end_date",
            "source",
            unique=True,
        ),
        Index("ix_fin_stmt_lookup", "instrument_id", "statement_type", "period_type", "period_end_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False)
    statement_type: Mapped[str] = mapped_column(String(24), nullable=False)
    period_type: Mapped[str] = mapped_column(String(16), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    fiscal_period: Mapped[str] = mapped_column(String(16), nullable=False)
    period_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    financial_data: Mapped[dict] = mapped_column(JSON, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    reported_at: Mapped[datetime | None] = mapped_column(DT, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class FinancialRatio(Base):
    __tablename__ = "financial_ratios"
    __table_args__ = (
        Index(
            "uq_fin_ratios_inst_period_end_src",
            "instrument_id",
            "period_type",
            "period_end_date",
            "source",
            unique=True,
        ),
        Index("ix_fin_ratios_lookup", "instrument_id", "period_type", "period_end_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str] = mapped_column(String(64), nullable=False)
    period_type: Mapped[str] = mapped_column(String(16), nullable=False)
    fiscal_year: Mapped[int] = mapped_column(Integer, nullable=False)
    period_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    ratio_data: Mapped[dict] = mapped_column(JSON, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)
