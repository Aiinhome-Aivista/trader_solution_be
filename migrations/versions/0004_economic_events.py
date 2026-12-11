"""economic events

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11 16:10:00
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "economic_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("provider_event_id", sa.String(length=191), nullable=False),
        sa.Column("event_name", sa.String(length=255), nullable=False),
        sa.Column("country", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=16), nullable=True),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("impact", sa.String(length=16), nullable=True),
        sa.Column("previous_value", sa.String(length=64), nullable=True),
        sa.Column("forecast_value", sa.String(length=64), nullable=True),
        sa.Column("actual_value", sa.String(length=64), nullable=True),
        sa.Column("unit", sa.String(length=32), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("original_timezone", sa.String(length=64), nullable=False),
        sa.Column("event_date", mysql.DATETIME(fsp=6), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", mysql.DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        mysql_engine="InnoDB",
    )
    op.create_index("uq_economic_events_source_event", "economic_events", ["source", "provider_event_id"], unique=True)
    op.create_index("ix_economic_events_date", "economic_events", ["event_date"], unique=False)
    op.create_index("ix_economic_events_country_date", "economic_events", ["country", "event_date"], unique=False)
    op.create_index("ix_economic_events_impact_date", "economic_events", ["impact", "event_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_economic_events_impact_date", table_name="economic_events")
    op.drop_index("ix_economic_events_country_date", table_name="economic_events")
    op.drop_index("ix_economic_events_date", table_name="economic_events")
    op.drop_index("uq_economic_events_source_event", table_name="economic_events")
    op.drop_table("economic_events")
