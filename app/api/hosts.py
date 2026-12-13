"""Host history: every scan result for one IPv4 address, newest first."""

import base64
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import and_, or_, select, tuple_

from app.config import SettingsDep
from app.db import SessionDep
from app.errors import ProblemError
from app.models import Scan, ScanResult, ScanTarget
from app.scanner.ports import profile_ports
from app.schemas import HostHistory, HostScan
from app.services.targets import InvalidTarget, parse_ipv4

router = APIRouter(prefix="/v1/hosts", tags=["hosts"])


def _encode_cursor(ts: datetime, row_id: int) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{row_id}".encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime, int]:
    try:
        ts, row_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        return datetime.fromisoformat(ts), int(row_id)
    except Exception as exc:
        raise ProblemError(
            422, "Invalid cursor", "'before' must be a next_cursor value from a previous page"
        ) from exc


@router.get(
    "/{ip}/scans",
    response_model=HostHistory,
    summary="All scan results for an IPv4 address",
    description="Matches on the scanned IP, so scans submitted by hostname are included "
    "(see via_targets). Keyset-paginated, newest first.",
)
def host_history(
    ip: str,
    session: SessionDep,
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    before: Annotated[str | None, Query(description="next_cursor from the previous page")] = None,
) -> HostHistory:
    try:
        ip = str(parse_ipv4(ip))
    except InvalidTarget as exc:
        raise ProblemError(
            422,
            "Not an IPv4 address",
            f"{exc}. History is looked up by IPv4 address; hostname history is not supported.",
        ) from exc

    q = (
        select(
            ScanResult.id,
            ScanResult.scan_id,
            ScanResult.scanned_at,
            ScanResult.open_ports,
            ScanTarget.target,
            Scan.profile,
        )
        .join(ScanTarget, ScanTarget.id == ScanResult.scan_target_id)
        .join(Scan, Scan.id == ScanResult.scan_id)
        .where(ScanResult.ip == ip)
        .order_by(ScanResult.scanned_at.desc(), ScanResult.id.desc())
    )
    if before:
        ts, row_id = _decode_cursor(before)
        q = q.where(tuple_(ScanResult.scanned_at, ScanResult.id) < tuple_(ts, row_id))
    rows = list((session.execute(q.limit(limit + 1))).all())

    has_more = len(rows) > limit
    rows = rows[:limit]
    # Rare case: two targets of one scan resolved to this IP and the page boundary falls
    # between their rows. Pull the rest of that scan's rows in so a scan is never split.
    if has_more and rows:
        last = rows[-1]
        extra = session.execute(
            q.where(
                and_(
                    ScanResult.scan_id == last.scan_id,
                    or_(
                        ScanResult.scanned_at < last.scanned_at,
                        and_(ScanResult.scanned_at == last.scanned_at, ScanResult.id < last.id),
                    ),
                )
            )
        )
        rows += list(extra.all())

    scans: dict[uuid.UUID, HostScan] = {}
    for r in rows:
        h = scans.get(r.scan_id)
        if h is None:
            scans[r.scan_id] = HostScan(
                scan_id=r.scan_id,
                profile=r.profile,
                scanned_at=r.scanned_at,
                open_ports=sorted(r.open_ports),
                ports_scanned=len(profile_ports(r.profile, settings)),
                via_targets=[r.target],
            )
        else:  # merge duplicate rows of one scan (union of observations)
            h.open_ports = sorted(set(h.open_ports) | set(r.open_ports))
            h.via_targets = sorted(set(h.via_targets) | {r.target})

    cursor = _encode_cursor(rows[-1].scanned_at, rows[-1].id) if has_more and rows else None
    return HostHistory(ip=ip, scans=list(scans.values()), next_cursor=cursor)
