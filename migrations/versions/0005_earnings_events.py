"""earnings events

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11 16:35:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "earnings_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("exchange", sa.String(length=64), nullable=True),
        sa.Column("country", sa.String(length=64), nullable=True),
        sa.Column("sector", sa.String(length=64), nullable=True),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("report_time", sa.String(length=16), nullable=True),
        sa.Column("estimated_eps", sa.Float(), nullable=True),
        sa.Column("reported_eps", sa.Float(), nullable=True),
        sa.Column("estimated_revenue", sa.Float(), nullable=True),
        sa.Column("reported_revenue", sa.Float(), nullable=True),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_earnings_events_source_sym_date", "earnings_events", ["source", "symbol", "report_date"], unique=True)
    op.create_index("ix_earnings_events_date", "earnings_events", ["report_date"], unique=False)
    op.create_index("ix_earnings_events_symbol_date", "earnings_events", ["symbol", "report_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_earnings_events_symbol_date", table_name="earnings_events")
    op.drop_index("ix_earnings_events_date", table_name="earnings_events")
    op.drop_index("uq_earnings_events_source_sym_date", table_name="earnings_events")
    op.drop_table("earnings_events")
