"""source URLs on events, IPO record type / filing metadata

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-12 18:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("economic_events", sa.Column("source_url", sa.String(length=512), nullable=True))
    op.add_column("dividend_events", sa.Column("source_url", sa.String(length=512), nullable=True))
    op.add_column("ipo_events", sa.Column("source_url", sa.String(length=512), nullable=True))
    op.add_column("ipo_events", sa.Column("record_type", sa.String(length=32), nullable=True))  # confirmed_ipo | regulatory_filing_detected
    op.add_column("ipo_events", sa.Column("pipeline_stage", sa.String(length=32), nullable=True))  # IPO_pipeline stage label
    op.add_column("ipo_events", sa.Column("filing_form", sa.String(length=16), nullable=True))
    op.add_column("ipo_events", sa.Column("filing_date", sa.Date(), nullable=True))
    op.add_column("ipo_events", sa.Column("registrant_id", sa.String(length=32), nullable=True))  # e.g. SEC CIK


def downgrade() -> None:
    for c in ("registrant_id", "filing_date", "filing_form", "pipeline_stage", "record_type", "source_url"):
        op.drop_column("ipo_events", c)
    op.drop_column("dividend_events", "source_url")
    op.drop_column("economic_events", "source_url")
