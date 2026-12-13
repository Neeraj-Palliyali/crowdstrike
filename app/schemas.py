"""API request and response models."""

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models import ScanProfile, ScanStatus, TargetKind, TargetStatus


class ScanCreate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [{"targets": ["10.0.0.5", "db-01", "scan-target"], "profile": "quick"}]
        },
    )

    targets: list[str] = Field(
        min_length=1,
        description="IPv4 addresses or hostnames (short names allowed). No CIDRs, no IPv6.",
    )
    profile: ScanProfile = Field(
        ScanProfile.quick,
        description="quick: top 100 + infra ports (114). deep: every ranked port (4,266).",
    )


class Progress(BaseModel):
    pending: int = 0
    running: int = 0
    done: int = 0
    failed: int = 0


class ScanSummary(BaseModel):
    id: uuid.UUID
    status: ScanStatus
    profile: ScanProfile
    port_count: int
    target_count: int
    progress: Progress
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class IpResult(BaseModel):
    ip: str
    open_ports: list[int]
    scanned_at: datetime


class TargetOut(BaseModel):
    target: str
    kind: TargetKind
    status: TargetStatus
    attempts: int
    resolved_ips: list[str] | None
    skipped_ips: list[str] | None
    warnings: list[str] = []
    error: str | None
    completed_at: datetime | None
    results: list[IpResult]


class ScanDetail(ScanSummary):
    ports: list[int]
    targets: list[TargetOut]


class HostScan(BaseModel):
    scan_id: uuid.UUID
    profile: ScanProfile
    scanned_at: datetime
    open_ports: list[int]
    ports_scanned: int
    via_targets: list[str] = Field(description="Submitted targets that led to this IP")


class HostHistory(BaseModel):
    ip: str
    scans: list[HostScan]
    next_cursor: str | None = Field(
        description="Pass as ?before= to get the next (older) page; null on the last page"
    )


class HostDiff(BaseModel):
    ip: str
    opened: list[int]
    closed: list[int]
    unchanged: list[int]
    from_targets: list[str]
    to_targets: list[str]


class IpOnlyIn(BaseModel):
    ip: str
    targets: list[str]
    open_ports: list[int]


class FailedTarget(BaseModel):
    target: str
    error: str | None


class FailedTargets(BaseModel):
    from_: list[FailedTarget] = Field(alias="from", serialization_alias="from")
    to: list[FailedTarget]

    model_config = ConfigDict(populate_by_name=True)


class PortCoverage(BaseModel):
    from_profile: ScanProfile
    to_profile: ScanProfile
    compared: int
    only_in_from: int
    only_in_to: int


class ScanDiff(BaseModel):
    from_scan: uuid.UUID
    to_scan: uuid.UUID
    hosts: list[HostDiff]
    only_in_from: list[IpOnlyIn]
    only_in_to: list[IpOnlyIn]
    failed_targets: FailedTargets
    port_coverage: PortCoverage
