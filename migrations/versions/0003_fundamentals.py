"""fundamentals: instruments, company profiles, financial statements, provider ratios

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-10 10:00:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

_FK = "instruments.id"


def upgrade() -> None:
    op.create_table(
        "instruments",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("exchange", sa.String(64), nullable=True),
        sa.Column("asset_class", sa.String(20), nullable=False),
        sa.Column("currency", sa.String(8), nullable=True),
        sa.Column("created_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("symbol"),
        mysql_engine="InnoDB",
    )
    op.create_table(
        "company_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=False),
        sa.Column("symbol", sa.String(32), nullable=False),
        sa.Column("company_name", sa.String(255), nullable=True),
        sa.Column("sector", sa.String(128), nullable=True),
        sa.Column("industry", sa.String(192), nullable=True),
        sa.Column("country", sa.String(96), nullable=True),
        sa.Column("exchange", sa.String(96), nullable=True),
        sa.Column("currency", sa.String(8), nullable=True),
        sa.Column("website", sa.String(255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("market_cap", sa.Double(), nullable=True),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], [_FK], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instrument_id", name="uq_company_profiles_instrument"),
        mysql_engine="InnoDB",
    )
    op.create_table(
        "financial_statements",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=False),
        sa.Column("statement_type", sa.String(10), nullable=False),
        sa.Column("period_type", sa.String(10), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=True),
        sa.Column("fiscal_period", sa.String(4), nullable=True),
        sa.Column("period_end_date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("financial_data", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("reported_at", sa.Date(), nullable=True),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], [_FK], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instrument_id", "statement_type", "period_type", "period_end_date", name="uq_fin_stmt_period"),
        mysql_engine="InnoDB",
    )
    op.create_index("ix_fin_stmt_lookup", "financial_statements", ["instrument_id", "statement_type", "period_type", "period_end_date"])
    op.create_table(
        "financial_ratios",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.BigInteger(), nullable=False),
        sa.Column("period_type", sa.String(10), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=True),
        sa.Column("period_end_date", sa.Date(), nullable=False),
        sa.Column("ratio_data", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["instrument_id"], [_FK], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("instrument_id", "period_type", "period_end_date", name="uq_fin_ratio_period"),
        mysql_engine="InnoDB",
    )
    op.create_index("ix_fin_ratio_lookup", "financial_ratios", ["instrument_id", "period_type", "period_end_date"])


def downgrade() -> None:
    op.drop_index("ix_fin_ratio_lookup", table_name="financial_ratios")
    op.drop_table("financial_ratios")
    op.drop_index("ix_fin_stmt_lookup", table_name="financial_statements")
    op.drop_table("financial_statements")
    op.drop_table("company_profiles")
    op.drop_table("instruments")
