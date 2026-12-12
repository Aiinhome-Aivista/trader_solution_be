from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, Float, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, utcnow

DT = DATETIME(fsp=6)


class EconomicEvent(Base):
    __tablename__ = "economic_events"
    __table_args__ = (
        Index("uq_economic_events_source_event", "source", "provider_event_id", unique=True),
        Index("ix_economic_events_date", "event_date"),
        Index("ix_economic_events_country_date", "country", "event_date"),
        Index("ix_economic_events_impact_date", "impact", "event_date"),
        Index("ix_economic_events_currency_date", "currency", "event_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_event_id: Mapped[str] = mapped_column(String(191), nullable=False)
    event_name: Mapped[str] = mapped_column(String(255), nullable=False)
    country: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    impact: Mapped[str | None] = mapped_column(String(16), nullable=True)
    previous_value: Mapped[str | None] = mapped_column(String(64), nullable=True)
    forecast_value: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_value: Mapped[str | None] = mapped_column(String(64), nullable=True)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    all_day: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)  # source publishes the date only, no time
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    original_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    event_date: Mapped[datetime] = mapped_column(DT, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class EarningsEvent(Base):
    __tablename__ = "earnings_events"
    __table_args__ = (
        Index("uq_earnings_events_source_sym_date", "source", "symbol", "report_date", unique=True),
        Index("ix_earnings_events_date", "report_date"),
        Index("ix_earnings_events_symbol_date", "symbol", "report_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    exchange: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    report_date: Mapped[date] = mapped_column(Date, nullable=False)
    report_time: Mapped[str | None] = mapped_column(String(16), nullable=True)
    estimated_eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    reported_eps: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    reported_revenue: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class DividendEvent(Base):
    __tablename__ = "dividend_events"
    __table_args__ = (
        Index("uq_dividend_events_source_sym_ex", "source", "symbol", "ex_dividend_date", unique=True),
        Index("ix_dividend_events_ex_date", "ex_dividend_date"),
        Index("ix_dividend_events_symbol_ex_date", "symbol", "ex_dividend_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    exchange: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True)
    dividend_amount: Mapped[float | None] = mapped_column(Float, nullable=True)
    dividend_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    trailing_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    forward_yield: Mapped[float | None] = mapped_column(Float, nullable=True)
    ex_dividend_date: Mapped[date] = mapped_column(Date, nullable=False)
    record_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    payment_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    declaration_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    frequency: Mapped[str | None] = mapped_column(String(32), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dividend_type: Mapped[str | None] = mapped_column(String(32), nullable=True)  # only when the provider states it
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class IpoEvent(Base):
    __tablename__ = "ipo_events"
    __table_args__ = (
        Index("uq_ipo_events_source_company_date", "source", "company_name", "expected_date", unique=True),
        Index("ix_ipo_events_expected_date", "expected_date"),
        Index("ix_ipo_events_status_date", "status", "expected_date"),
        Index("uq_ipo_events_source_provider_id", "source", "provider_event_id", unique=True),
        Index("ix_ipo_events_dedupe_key", "dedupe_key"),
        Index("ix_ipo_events_symbol", "symbol"),
        Index("ix_ipo_events_country_exchange", "country", "exchange"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    symbol: Mapped[str | None] = mapped_column(String(32), nullable=True)
    exchange: Mapped[str | None] = mapped_column(String(64), nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    industry: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    price_range: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    shares_offered: Mapped[float | None] = mapped_column(Float, nullable=True)
    deal_size: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider_event_id: Mapped[str | None] = mapped_column(String(191), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(191), nullable=True)  # same across providers reporting one IPO
    board: Mapped[str | None] = mapped_column(String(16), nullable=True)
    open_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    close_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    listing_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    price_band_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_band_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    issue_size_cr: Mapped[float | None] = mapped_column(Float, nullable=True)
    lot_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subscription_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    listing_gain_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    gmp: Mapped[float | None] = mapped_column(Float, nullable=True)  # unofficial grey-market premium
    gmp_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    gmp_disputed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    gmp_classification: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    record_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    pipeline_stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    filing_form: Mapped[str | None] = mapped_column(String(16), nullable=True)
    filing_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    registrant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class EventProviderSyncLog(Base):
    __tablename__ = "event_provider_sync_logs"
    __table_args__ = (
        Index("ix_event_sync_provider_started", "provider", "started_at"),
        Index("ix_event_sync_category_started", "category", "started_at"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(8), nullable=False)  # ok | error
    started_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    records_upserted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_summary: Mapped[str | None] = mapped_column(String(255), nullable=True)
    data_timestamp: Mapped[datetime | None] = mapped_column(DT, nullable=True)


class CorporateAction(Base):
    __tablename__ = "corporate_actions"
    __table_args__ = (
        Index("uq_corp_actions_source_sym_type_date", "source", "symbol", "action_type", "effective_date", unique=True),
        Index("ix_corp_actions_effective_date", "effective_date"),
        Index("ix_corp_actions_symbol_date", "symbol", "effective_date"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    action_type: Mapped[str] = mapped_column(String(64), nullable=False)
    announcement_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)


class EventProviderCoverage(Base):
    """Measured (not declared) coverage: what each provider has actually stored per country/exchange."""

    __tablename__ = "event_provider_coverage"
    __table_args__ = (
        Index("uq_event_coverage", "category", "provider", "country", "exchange", unique=True),
        Index("ix_event_coverage_category_country", "category", "country"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    category: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    country: Mapped[str] = mapped_column(String(64), nullable=False)
    exchange: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    record_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    earliest_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    latest_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)
