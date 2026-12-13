"""drop scans.ports: the port list is derived from the scan profile

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("scans", "ports")


def downgrade() -> None:
    # The per-scan port lists are gone; restore the column as nullable (not backfilled).
    op.add_column("scans", sa.Column("ports", postgresql.ARRAY(sa.Integer()), nullable=True))
