"""global events: all-day economic events, dividend type, measured coverage table

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-12 15:00:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("economic_events", sa.Column("all_day", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("dividend_events", sa.Column("dividend_type", sa.String(length=32), nullable=True))
    op.create_index("ix_dividend_events_payment_date", "dividend_events", ["payment_date"], unique=False)
    op.create_index("ix_dividend_events_country_exchange", "dividend_events", ["country", "exchange"], unique=False)
    op.create_table(
        "event_provider_coverage",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("country", sa.String(length=64), nullable=False),
        sa.Column("exchange", sa.String(length=64), nullable=False),
        sa.Column("record_count", sa.Integer(), nullable=False),
        sa.Column("earliest_date", sa.Date(), nullable=True),
        sa.Column("latest_date", sa.Date(), nullable=True),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_event_coverage", "event_provider_coverage", ["category", "provider", "country", "exchange"], unique=True)
    op.create_index("ix_event_coverage_category_country", "event_provider_coverage", ["category", "country"], unique=False)


def downgrade() -> None:
    op.drop_table("event_provider_coverage")
    op.drop_index("ix_dividend_events_country_exchange", table_name="dividend_events")
    op.drop_index("ix_dividend_events_payment_date", table_name="dividend_events")
    op.drop_column("dividend_events", "dividend_type")
    op.drop_column("economic_events", "all_day")
