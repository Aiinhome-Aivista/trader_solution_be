"""keyless event providers: ipo detail columns + provider sync logs

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-12 10:00:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

_IPO_COLS = [
    sa.Column("provider_event_id", sa.String(length=191), nullable=True),
    sa.Column("dedupe_key", sa.String(length=191), nullable=True),
    sa.Column("board", sa.String(length=16), nullable=True),
    sa.Column("open_date", sa.Date(), nullable=True),
    sa.Column("close_date", sa.Date(), nullable=True),
    sa.Column("listing_date", sa.Date(), nullable=True),
    sa.Column("price_band_low", sa.Float(), nullable=True),
    sa.Column("price_band_high", sa.Float(), nullable=True),
    sa.Column("issue_size_cr", sa.Float(), nullable=True),
    sa.Column("lot_size", sa.Integer(), nullable=True),
    sa.Column("subscription_x", sa.Float(), nullable=True),
    sa.Column("listing_gain_pct", sa.Float(), nullable=True),
    sa.Column("gmp", sa.Float(), nullable=True),
    sa.Column("gmp_pct", sa.Float(), nullable=True),
    sa.Column("gmp_disputed", sa.Boolean(), nullable=True),
    sa.Column("gmp_classification", sa.String(length=16), nullable=True),
]


def upgrade() -> None:
    for c in _IPO_COLS:
        op.add_column("ipo_events", c)
    op.create_index("uq_ipo_events_source_provider_id", "ipo_events", ["source", "provider_event_id"], unique=True)
    op.create_index("ix_ipo_events_dedupe_key", "ipo_events", ["dedupe_key"], unique=False)
    op.create_index("ix_ipo_events_symbol", "ipo_events", ["symbol"], unique=False)
    op.create_index("ix_ipo_events_country_exchange", "ipo_events", ["country", "exchange"], unique=False)
    op.create_index("ix_economic_events_currency_date", "economic_events", ["currency", "event_date"], unique=False)
    op.create_table(
        "event_provider_sync_logs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("started_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("records_fetched", sa.Integer(), nullable=False),
        sa.Column("records_upserted", sa.Integer(), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_summary", sa.String(length=255), nullable=True),
        sa.Column("data_timestamp", mysql.DATETIME(fsp=6), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("ix_event_sync_provider_started", "event_provider_sync_logs", ["provider", "started_at"], unique=False)
    op.create_index("ix_event_sync_category_started", "event_provider_sync_logs", ["category", "started_at"], unique=False)


def downgrade() -> None:
    op.drop_table("event_provider_sync_logs")
    op.drop_index("ix_economic_events_currency_date", table_name="economic_events")
    for ix in ("ix_ipo_events_country_exchange", "ix_ipo_events_symbol", "ix_ipo_events_dedupe_key", "uq_ipo_events_source_provider_id"):
        op.drop_index(ix, table_name="ipo_events")
    for c in reversed(_IPO_COLS):
        op.drop_column("ipo_events", c.name)
