"""ipo events and corporate actions

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-11 16:48:00
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ipo_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("exchange", sa.String(length=64), nullable=True),
        sa.Column("country", sa.String(length=64), nullable=True),
        sa.Column("industry", sa.String(length=64), nullable=True),
        sa.Column("expected_date", sa.Date(), nullable=True),
        sa.Column("price_range", sa.String(length=64), nullable=True),
        sa.Column("final_price", sa.Float(), nullable=True),
        sa.Column("shares_offered", sa.Float(), nullable=True),
        sa.Column("deal_size", sa.Float(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_ipo_events_source_company_date", "ipo_events", ["source", "company_name", "expected_date"], unique=True)
    op.create_index("ix_ipo_events_expected_date", "ipo_events", ["expected_date"], unique=False)
    op.create_index("ix_ipo_events_status_date", "ipo_events", ["status", "expected_date"], unique=False)

    op.create_table(
        "corporate_actions",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("announcement_date", sa.Date(), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index(
        "uq_corp_actions_source_sym_type_date", "corporate_actions", ["source", "symbol", "action_type", "effective_date"], unique=True
    )
    op.create_index("ix_corp_actions_effective_date", "corporate_actions", ["effective_date"], unique=False)
    op.create_index("ix_corp_actions_symbol_date", "corporate_actions", ["symbol", "effective_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_corp_actions_symbol_date", table_name="corporate_actions")
    op.drop_index("ix_corp_actions_effective_date", table_name="corporate_actions")
    op.drop_index("uq_corp_actions_source_sym_type_date", table_name="corporate_actions")
    op.drop_table("corporate_actions")

    op.drop_index("ix_ipo_events_status_date", table_name="ipo_events")
    op.drop_index("ix_ipo_events_expected_date", table_name="ipo_events")
    op.drop_index("uq_ipo_events_source_company_date", table_name="ipo_events")
    op.drop_table("ipo_events")
