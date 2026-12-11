"""fundamentals tables

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-11 17:00:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "company_profiles",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("company_name", sa.String(length=255), nullable=False),
        sa.Column("sector", sa.String(length=64), nullable=True),
        sa.Column("industry", sa.String(length=120), nullable=True),
        sa.Column("country", sa.String(length=64), nullable=True),
        sa.Column("exchange", sa.String(length=64), nullable=True),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("website", sa.String(length=255), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("market_cap", sa.Float(), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("updated_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_company_profiles_symbol", "company_profiles", ["symbol"], unique=True)

    op.create_table(
        "financial_statements",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("statement_type", sa.String(length=24), nullable=False),
        sa.Column("period_type", sa.String(length=16), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("fiscal_period", sa.String(length=16), nullable=False),
        sa.Column("period_end_date", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("financial_data", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("reported_at", mysql.DATETIME(fsp=6), nullable=True),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index(
        "uq_fin_stmt_inst_type_period_end_src",
        "financial_statements",
        ["instrument_id", "statement_type", "period_type", "period_end_date", "source"],
        unique=True,
    )
    op.create_index(
        "ix_fin_stmt_lookup",
        "financial_statements",
        ["instrument_id", "statement_type", "period_type", "period_end_date"],
        unique=False,
    )

    op.create_table(
        "financial_ratios",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("instrument_id", sa.String(length=64), nullable=False),
        sa.Column("period_type", sa.String(length=16), nullable=False),
        sa.Column("fiscal_year", sa.Integer(), nullable=False),
        sa.Column("period_end_date", sa.Date(), nullable=False),
        sa.Column("ratio_data", sa.JSON(), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index(
        "uq_fin_ratios_inst_period_end_src",
        "financial_ratios",
        ["instrument_id", "period_type", "period_end_date", "source"],
        unique=True,
    )
    op.create_index(
        "ix_fin_ratios_lookup",
        "financial_ratios",
        ["instrument_id", "period_type", "period_end_date"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_fin_ratios_lookup", table_name="financial_ratios")
    op.drop_index("uq_fin_ratios_inst_period_end_src", table_name="financial_ratios")
    op.drop_table("financial_ratios")

    op.drop_index("ix_fin_stmt_lookup", table_name="financial_statements")
    op.drop_index("uq_fin_stmt_inst_type_period_end_src", table_name="financial_statements")
    op.drop_table("financial_statements")

    op.drop_index("uq_company_profiles_symbol", table_name="company_profiles")
    op.drop_table("company_profiles")
