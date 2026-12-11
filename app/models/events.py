from datetime import datetime

from sqlalchemy import BigInteger, Index, String, Text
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
    original_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="UTC")
    event_date: Mapped[datetime] = mapped_column(DT, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)
