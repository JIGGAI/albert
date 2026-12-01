"""Native-adapter setup links: record the agent family a link was issued for.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("connection_links", sa.Column("adapter_family", sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_column("connection_links", "adapter_family")
