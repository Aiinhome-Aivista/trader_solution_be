from datetime import datetime

from sqlalchemy import JSON, BigInteger, Index, String, Text
from sqlalchemy.dialects.mysql import DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, utcnow

DT = DATETIME(fsp=6)


class FinancialNews(Base):
    __tablename__ = "financial_news"
    __table_args__ = (
        Index("uq_financial_news_source_article", "source", "provider_article_id", unique=True),
        Index("ix_financial_news_category_published", "category", "published_at"),
        Index("ix_financial_news_publisher_published", "publisher", "published_at"),
        Index("ix_financial_news_published_at", "published_at"),
        {"mysql_engine": "InnoDB"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    provider_article_id: Mapped[str] = mapped_column(String(191), nullable=False)
    headline: Mapped[str] = mapped_column(String(500), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_url: Mapped[str] = mapped_column(String(768), nullable=False)
    image_url: Mapped[str | None] = mapped_column(String(768), nullable=True)
    publisher: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="Global Markets")
    related_symbols: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    published_at: Mapped[datetime] = mapped_column(DT, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DT, nullable=False, default=utcnow)
