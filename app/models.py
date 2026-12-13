"""ORM models.

- ``scans``: one row per submitted scan.
- ``scan_targets``: one row per submitted target (IPv4 or hostname). Doubles as the work queue.
- ``scan_results``: one row per scanned IP. A hostname target can produce several rows.

Enums are stored as text with CHECK constraints (``native_enum=False``) rather than Postgres
ENUM types, so adding a value later is a constraint change instead of ``ALTER TYPE``.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class ScanStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    completed = "completed"


class ScanProfile(enum.StrEnum):
    quick = "quick"
    deep = "deep"


class TargetKind(enum.StrEnum):
    ipv4 = "ipv4"
    hostname = "hostname"


class TargetStatus(enum.StrEnum):
    pending = "pending"
    running = "running"
    done = "done"
    failed = "failed"


def _enum(cls: type[enum.Enum], name: str) -> Enum:
    return Enum(
        cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=16,
        values_callable=lambda e: [m.value for m in e],
    )


class Scan(Base):
    __tablename__ = "scans"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    status: Mapped[ScanStatus] = mapped_column(
        _enum(ScanStatus, "scan_status"),
        nullable=False,
        default=ScanStatus.queued,
        server_default=ScanStatus.queued.value,
    )
    profile: Mapped[ScanProfile] = mapped_column(_enum(ScanProfile, "scan_profile"), nullable=False)
    # Exact port set used, so results stay interpretable after profile definitions change.
    ports: Mapped[list[int]] = mapped_column(ARRAY(Integer), nullable=False)
    target_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    targets: Mapped[list["ScanTarget"]] = relationship(
        back_populates="scan", order_by="ScanTarget.id", cascade="all, delete-orphan"
    )


class ScanTarget(Base):
    __tablename__ = "scan_targets"
    __table_args__ = (
        UniqueConstraint("scan_id", "target", name="uq_scan_targets_scan_target"),
        # Claim query: pending work in FIFO order.
        Index(
            "ix_scan_targets_pending",
            "id",
            postgresql_where=text("status = 'pending'"),
        ),
        # Claim (expired-lease branch) and reaper: running targets by lease expiry.
        Index(
            "ix_scan_targets_running_lease",
            "lease_expires_at",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scans.id", ondelete="CASCADE"), nullable=False
    )
    target: Mapped[str] = mapped_column(Text, nullable=False)
    target_kind: Mapped[TargetKind] = mapped_column(
        _enum(TargetKind, "target_kind"), nullable=False
    )
    resolved_ips: Mapped[list[str] | None] = mapped_column(ARRAY(INET))
    skipped_ips: Mapped[list[str] | None] = mapped_column(ARRAY(INET))
    status: Mapped[TargetStatus] = mapped_column(
        _enum(TargetStatus, "target_status"),
        nullable=False,
        default=TargetStatus.pending,
        server_default=TargetStatus.pending.value,
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    scan: Mapped[Scan] = relationship(back_populates="targets")
    results: Mapped[list["ScanResult"]] = relationship(
        back_populates="scan_target", order_by="ScanResult.ip", cascade="all, delete-orphan"
    )


class ScanResult(Base):
    __tablename__ = "scan_results"
    __table_args__ = (
        UniqueConstraint("scan_target_id", "ip", name="uq_scan_results_target_ip"),
        Index("ix_scan_results_scan_ip", "scan_id", "ip"),
        # Host history: newest first, keyset-paginated on (scanned_at, id).
        Index("ix_scan_results_ip_history", "ip", text("scanned_at DESC"), text("id DESC")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # Denormalized from scan_targets so diffs and history don't need a join.
    scan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scans.id", ondelete="CASCADE"), nullable=False
    )
    scan_target_id: Mapped[int] = mapped_column(
        ForeignKey("scan_targets.id", ondelete="CASCADE"), nullable=False
    )
    ip: Mapped[str] = mapped_column(INET, nullable=False)
    open_ports: Mapped[list[int]] = mapped_column(ARRAY(Integer), nullable=False)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    scan_target: Mapped[ScanTarget] = relationship(back_populates="results")
