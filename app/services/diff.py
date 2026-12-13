"""Pure diff logic between two completed scans (no DB access; unit-tested directly)."""

from dataclasses import dataclass, field
from ipaddress import IPv4Address


@dataclass(frozen=True)
class ResultRow:
    ip: str
    target: str
    open_ports: list[int]


@dataclass
class _Merged:
    open_ports: set[int] = field(default_factory=set)
    targets: set[str] = field(default_factory=set)


def _merge(rows: list[ResultRow]) -> dict[str, _Merged]:
    """One entry per IP. If two targets in one scan hit the same IP, take the union of open
    ports (each row is a valid observation of that IP)."""
    merged: dict[str, _Merged] = {}
    for r in rows:
        m = merged.setdefault(r.ip, _Merged())
        m.open_ports |= set(r.open_ports)
        m.targets.add(r.target)
    return merged


def _ipkey(ip: str) -> IPv4Address:
    return IPv4Address(ip)


def diff_scans(
    from_rows: list[ResultRow],
    to_rows: list[ResultRow],
    from_ports: list[int],
    to_ports: list[int],
    *,
    ip: str | None = None,
    changed_only: bool = False,
) -> dict:
    """Pair hosts by scanned IP. Only ports scanned in *both* scans are compared, so a port
    that only the deeper scan covered is never reported as "opened"."""
    a, b = _merge(from_rows), _merge(to_rows)
    if ip is not None:
        a = {k: v for k, v in a.items() if k == ip}
        b = {k: v for k, v in b.items() if k == ip}
    compared = set(from_ports) & set(to_ports)

    hosts = []
    for addr in sorted(a.keys() & b.keys(), key=_ipkey):
        pa, pb = a[addr].open_ports & compared, b[addr].open_ports & compared
        entry = {
            "ip": addr,
            "opened": sorted(pb - pa),
            "closed": sorted(pa - pb),
            "unchanged": sorted(pa & pb),
            "from_targets": sorted(a[addr].targets),
            "to_targets": sorted(b[addr].targets),
        }
        if changed_only and not (entry["opened"] or entry["closed"]):
            continue
        hosts.append(entry)

    def only(src: dict[str, _Merged], other: dict[str, _Merged]) -> list[dict]:
        return [
            {"ip": k, "targets": sorted(src[k].targets), "open_ports": sorted(src[k].open_ports)}
            for k in sorted(src.keys() - other.keys(), key=_ipkey)
        ]

    return {
        "hosts": hosts,
        "only_in_from": only(a, b),
        "only_in_to": only(b, a),
        "coverage": {
            "compared": len(compared),
            "only_in_from": len(set(from_ports) - set(to_ports)),
            "only_in_to": len(set(to_ports) - set(from_ports)),
        },
    }
