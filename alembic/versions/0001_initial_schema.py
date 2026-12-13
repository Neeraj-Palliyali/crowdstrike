"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-13 20:54:46.640170

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "scans",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "running",
                "completed",
                name="scan_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="queued",
            nullable=False,
        ),
        sa.Column(
            "profile",
            sa.Enum(
                "quick",
                "deep",
                name="scan_profile",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("ports", postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column("target_count", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "scan_targets",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("scan_id", sa.UUID(), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column(
            "target_kind",
            sa.Enum(
                "ipv4",
                "hostname",
                name="target_kind",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("resolved_ips", postgresql.ARRAY(postgresql.INET()), nullable=True),
        sa.Column("skipped_ips", postgresql.ARRAY(postgresql.INET()), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "running",
                "done",
                "failed",
                name="target_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["scan_id"], ["scans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scan_id", "target", name="uq_scan_targets_scan_target"),
    )
    op.create_index(
        "ix_scan_targets_pending",
        "scan_targets",
        ["id"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_scan_targets_running_lease",
        "scan_targets",
        ["lease_expires_at"],
        unique=False,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_table(
        "scan_results",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("scan_id", sa.UUID(), nullable=False),
        sa.Column("scan_target_id", sa.BigInteger(), nullable=False),
        sa.Column("ip", postgresql.INET(), nullable=False),
        sa.Column("open_ports", postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column(
            "scanned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["scan_id"], ["scans.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["scan_target_id"], ["scan_targets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("scan_target_id", "ip", name="uq_scan_results_target_ip"),
    )
    op.create_index(
        "ix_scan_results_ip_history",
        "scan_results",
        ["ip", sa.literal_column("scanned_at DESC"), sa.literal_column("id DESC")],
        unique=False,
    )
    op.create_index("ix_scan_results_scan_ip", "scan_results", ["scan_id", "ip"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_scan_results_scan_ip", table_name="scan_results")
    op.drop_index("ix_scan_results_ip_history", table_name="scan_results")
    op.drop_table("scan_results")
    op.drop_index(
        "ix_scan_targets_running_lease",
        table_name="scan_targets",
        postgresql_where=sa.text("status = 'running'"),
    )
    op.drop_index(
        "ix_scan_targets_pending",
        table_name="scan_targets",
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_table("scan_targets")
    op.drop_table("scans")
