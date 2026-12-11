"""financial news

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11 15:50:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "financial_news",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider_article_id", sa.String(length=191), nullable=False),
        sa.Column("headline", sa.String(length=500), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("content_url", sa.String(length=768), nullable=False),
        sa.Column("image_url", sa.String(length=768), nullable=True),
        sa.Column("publisher", sa.String(length=120), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("related_symbols", sa.JSON(), nullable=False),
        sa.Column("published_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_financial_news_source_article", "financial_news", ["source", "provider_article_id"], unique=True)
    op.create_index("ix_financial_news_category_published", "financial_news", ["category", "published_at"], unique=False)
    op.create_index("ix_financial_news_publisher_published", "financial_news", ["publisher", "published_at"], unique=False)
    op.create_index("ix_financial_news_published_at", "financial_news", ["published_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_financial_news_published_at", table_name="financial_news")
    op.drop_index("ix_financial_news_publisher_published", table_name="financial_news")
    op.drop_index("ix_financial_news_category_published", table_name="financial_news")
    op.drop_index("uq_financial_news_source_article", table_name="financial_news")
    op.drop_table("financial_news")
