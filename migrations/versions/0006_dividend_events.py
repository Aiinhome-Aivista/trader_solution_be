"""dividend events

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-11 16:40:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dividend_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("exchange", sa.String(length=64), nullable=True),
        sa.Column("country", sa.String(length=64), nullable=True),
        sa.Column("sector", sa.String(length=64), nullable=True),
        sa.Column("dividend_amount", sa.Float(), nullable=True),
        sa.Column("dividend_yield", sa.Float(), nullable=True),
        sa.Column("trailing_yield", sa.Float(), nullable=True),
        sa.Column("forward_yield", sa.Float(), nullable=True),
        sa.Column("ex_dividend_date", sa.Date(), nullable=False),
        sa.Column("record_date", sa.Date(), nullable=True),
        sa.Column("payment_date", sa.Date(), nullable=True),
        sa.Column("declaration_date", sa.Date(), nullable=True),
        sa.Column("frequency", sa.String(length=32), nullable=True),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_dividend_events_source_sym_ex", "dividend_events", ["source", "symbol", "ex_dividend_date"], unique=True)
    op.create_index("ix_dividend_events_ex_date", "dividend_events", ["ex_dividend_date"], unique=False)
    op.create_index("ix_dividend_events_symbol_ex_date", "dividend_events", ["symbol", "ex_dividend_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_dividend_events_symbol_ex_date", table_name="dividend_events")
    op.drop_index("ix_dividend_events_ex_date", table_name="dividend_events")
    op.drop_index("uq_dividend_events_source_sym_ex", table_name="dividend_events")
    op.drop_table("dividend_events")
