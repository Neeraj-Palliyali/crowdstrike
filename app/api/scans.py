"""Scan endpoints: submit, get, diff."""

import uuid
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.config import Settings, SettingsDep
from app.db import SessionDep
from app.errors import FieldError, ProblemError
from app.models import Scan, ScanResult, ScanStatus, ScanTarget, TargetKind, TargetStatus
from app.scanner.ports import profile_ports
from app.schemas import (
    FailedTarget,
    FailedTargets,
    IpResult,
    PortCoverage,
    Progress,
    ScanCreate,
    ScanDetail,
    ScanDiff,
    ScanSummary,
    TargetOut,
)
from app.services.diff import ResultRow, diff_scans
from app.services.targets import InvalidTarget, is_allowed, parse_ipv4, validate_targets

router = APIRouter(prefix="/v1/scans", tags=["scans"])


def _progress(targets: list[ScanTarget]) -> Progress:
    counts = Counter(t.status.value for t in targets)
    return Progress(**counts)


def _summary(scan: Scan, settings: Settings) -> dict:
    return {
        "id": scan.id,
        "status": scan.status,
        "profile": scan.profile,
        "port_count": len(profile_ports(scan.profile, settings)),
        "target_count": scan.target_count,
        "progress": _progress(scan.targets),
        "created_at": scan.created_at,
        "started_at": scan.started_at,
        "finished_at": scan.finished_at,
    }


def _ips(values) -> list[str] | None:
    return None if values is None else [str(v) for v in values]


def _target_out(t: ScanTarget) -> TargetOut:
    warnings = []
    if t.skipped_ips:
        skipped = ", ".join(_ips(t.skipped_ips))
        warnings.append(f"skipped {len(t.skipped_ips)} IP(s) outside ALLOWED_CIDRS: {skipped}")
    return TargetOut(
        target=t.target,
        kind=t.target_kind,
        status=t.status,
        attempts=t.attempts,
        resolved_ips=_ips(t.resolved_ips),
        skipped_ips=_ips(t.skipped_ips),
        warnings=warnings,
        error=t.error,
        completed_at=t.completed_at,
        results=[
            IpResult(ip=str(r.ip), open_ports=r.open_ports, scanned_at=r.scanned_at)
            for r in t.results
        ],
    )


def _load_scan(session: Session, scan_id: uuid.UUID, *, with_results: bool) -> Scan:
    loader = selectinload(Scan.targets)
    if with_results:
        loader = loader.selectinload(ScanTarget.results)
    scan = (
        session.execute(select(Scan).where(Scan.id == scan_id).options(loader))
    ).scalar_one_or_none()
    if scan is None:
        raise ProblemError(404, "Scan not found", f"Scan '{scan_id}' not found")
    return scan


@router.post(
    "",
    status_code=202,
    response_model=ScanSummary,
    summary="Submit a scan",
    description="Queues one scan of the given targets. Returns 202 with a Location header; "
    "poll GET /v1/scans/{id} until status is 'completed'.",
)
def create_scan(
    body: ScanCreate,
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
) -> ScanSummary:
    if len(body.targets) > settings.max_targets:
        raise ProblemError(
            422,
            "Too many targets",
            f"{len(body.targets):,} targets submitted; max is {settings.max_targets:,} per scan. "
            "Split them across several scans.",
        )
    parsed, errors = validate_targets(body.targets)
    if errors:
        raise ProblemError(
            422,
            "Invalid targets",
            f"{len(errors)} of {len(body.targets)} target(s) are invalid; nothing was queued",
            errors=[FieldError(field=f"targets[{e.index}]", message=e.message) for e in errors],
        )
    blocked = [
        t.target
        for t in parsed
        if t.kind is TargetKind.ipv4 and not is_allowed(t.target, settings.allowed_networks)
    ]
    if blocked:
        nets = ", ".join(str(n) for n in settings.allowed_networks)
        raise ProblemError(
            403,
            "Target not allowed",
            f"{', '.join(blocked)} outside ALLOWED_CIDRS ({nets}); this service only scans "
            "internal addresses. Nothing was queued.",
        )

    scan = Scan(
        profile=body.profile,
        target_count=len(parsed),
        targets=[
            ScanTarget(
                target=t.target,
                target_kind=t.kind,
                resolved_ips=[t.target] if t.kind is TargetKind.ipv4 else None,
            )
            for t in parsed
        ],
    )
    session.add(scan)
    session.commit()  # scan + all its queue rows in one transaction
    session.refresh(scan, ["created_at"])  # server default, set by Postgres
    response.headers["Location"] = f"/v1/scans/{scan.id}"
    return ScanSummary(**_summary(scan, settings))


@router.get("/{scan_id}", response_model=ScanDetail, summary="Get a scan and its results")
def get_scan(scan_id: uuid.UUID, session: SessionDep, settings: SettingsDep) -> ScanDetail:
    scan = _load_scan(session, scan_id, with_results=True)
    return ScanDetail(
        **_summary(scan, settings),
        targets=[_target_out(t) for t in scan.targets],
    )


@router.get(
    "/{from_id}/diff/{to_id}",
    response_model=ScanDiff,
    summary="Differences between two scans",
    description="Pairs hosts by scanned IP. Only ports scanned in both scans are compared.",
)
def diff(
    from_id: uuid.UUID,
    to_id: uuid.UUID,
    session: SessionDep,
    settings: SettingsDep,
    ip: Annotated[str | None, Query(description="Only this IPv4 address")] = None,
    changed_only: Annotated[bool, Query(description="Leave out hosts with no changes")] = False,
) -> ScanDiff:
    if ip is not None:
        try:
            ip = str(parse_ipv4(ip))
        except InvalidTarget as exc:
            raise ProblemError(422, "Invalid ip filter", str(exc)) from exc
    scans = {}
    for label, sid in (("from", from_id), ("to", to_id)):
        scan = _load_scan(session, sid, with_results=False)
        if scan.status is not ScanStatus.completed:
            p = _progress(scan.targets)
            raise ProblemError(
                409,
                "Scan not finished",
                f"'{label}' scan {sid} is still {scan.status.value} "
                f"({p.done + p.failed}/{scan.target_count} targets done); "
                "diff it once it is completed",
            )
        scans[label] = scan

    def rows(scan_id: uuid.UUID) -> list[ResultRow]:
        res = session.execute(
            select(ScanResult.ip, ScanTarget.target, ScanResult.open_ports)
            .join(ScanTarget, ScanTarget.id == ScanResult.scan_target_id)
            .where(ScanResult.scan_id == scan_id)
        )
        return [ResultRow(str(r.ip), r.target, r.open_ports) for r in res]

    def failed(scan: Scan) -> list[FailedTarget]:
        return [
            FailedTarget(target=t.target, error=t.error)
            for t in scan.targets
            if t.status is TargetStatus.failed
        ]

    a, b = scans["from"], scans["to"]
    d = diff_scans(
        rows(a.id),
        rows(b.id),
        profile_ports(a.profile, settings),
        profile_ports(b.profile, settings),
        ip=ip,
        changed_only=changed_only,
    )
    return ScanDiff(
        from_scan=a.id,
        to_scan=b.id,
        hosts=d["hosts"],
        only_in_from=d["only_in_from"],
        only_in_to=d["only_in_to"],
        failed_targets=FailedTargets(from_=failed(a), to=failed(b)),
        port_coverage=PortCoverage(from_profile=a.profile, to_profile=b.profile, **d["coverage"]),
    )
