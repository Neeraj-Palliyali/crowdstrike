"""Target validation, normalization and allowlist checks.

A target is exactly one IPv4 address or one RFC 1123 hostname. CIDRs, IPv6 and host:port are
rejected with a message saying what *is* accepted.
"""

import re
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network

from app.models import TargetKind

_IPV4_SHAPE = re.compile(r"^[0-9.]+$")
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


@dataclass(frozen=True)
class TargetError:
    index: int
    value: str
    message: str


@dataclass(frozen=True)
class ParsedTarget:
    target: str
    kind: TargetKind


class InvalidTarget(ValueError):
    pass


def parse_ipv4(value: str) -> IPv4Address:
    """Strict dotted quad: four decimal octets 0-255, no leading zeros."""
    parts = value.split(".")
    if len(parts) != 4 or any(not p.isdigit() for p in parts):
        raise InvalidTarget(f"'{value}' is not a valid IPv4 address")
    for p in parts:
        if len(p) > 1 and p.startswith("0"):
            raise InvalidTarget(
                f"'{value}' has a leading zero in an octet; leading zeros are ambiguous "
                "(octal in some tools), write e.g. 10.0.0.8 instead of 10.0.0.010"
            )
        if int(p) > 255:
            raise InvalidTarget(f"'{value}' is not a valid IPv4 address (octet {p} > 255)")
    return IPv4Address(value)


def parse_target(raw: str) -> ParsedTarget:
    value = raw.strip()
    if not value:
        raise InvalidTarget("target is empty")
    if "/" in value:
        raise InvalidTarget(
            f"'{value}' looks like a CIDR range; ranges are not supported, "
            "list IPv4 addresses or hostnames individually"
        )
    if value.count(":") >= 2 or value.startswith("["):
        raise InvalidTarget(f"'{value}' looks like IPv6; IPv6 is not supported, use IPv4")
    if ":" in value:
        raise InvalidTarget(
            f"'{value}' includes a port; targets are hosts only, ports come from the 'profile'"
        )
    if _IPV4_SHAPE.match(value):
        return ParsedTarget(str(parse_ipv4(value)), TargetKind.ipv4)

    host = value.lower().rstrip(".")
    if len(host) > 253:
        raise InvalidTarget(f"hostname is {len(host)} characters; the maximum is 253")
    for label in host.split("."):
        if not label:
            raise InvalidTarget(f"'{value}' has an empty label (two dots in a row?)")
        if len(label) > 63:
            raise InvalidTarget(f"'{value}': label '{label[:20]}...' is over 63 characters")
        if not _LABEL.match(label):
            raise InvalidTarget(
                f"'{value}' is not a valid IPv4 address or hostname "
                "(hostnames use letters, digits and '-', not at the start or end of a label)"
            )
    return ParsedTarget(host, TargetKind.hostname)


def validate_targets(raw: list[str]) -> tuple[list[ParsedTarget], list[TargetError]]:
    """Parse every target, de-duplicate (keeping first-seen order) and collect *all* errors,
    so a client can fix a whole request in one go."""
    seen: set[str] = set()
    parsed: list[ParsedTarget] = []
    errors: list[TargetError] = []
    for i, item in enumerate(raw):
        try:
            t = parse_target(item)
        except InvalidTarget as exc:
            errors.append(TargetError(i, item, str(exc)))
            continue
        if t.target not in seen:
            seen.add(t.target)
            parsed.append(t)
    return parsed, errors


def is_allowed(ip: IPv4Address | str, networks: tuple[IPv4Network, ...]) -> bool:
    addr = IPv4Address(str(ip))
    return any(addr in net for net in networks)


class NoAllowedIPs(Exception):
    pass


class TooManyIPs(Exception):
    pass


def plan_scan_ips(
    hostname: str, resolved: list[str], networks: tuple[IPv4Network, ...], max_ips: int
) -> tuple[list[str], list[str]]:
    """Split a hostname's resolved IPs into (to_scan, skipped). Every allowed IP is scanned;
    IPs outside the allowlist are skipped and reported. Raises if none are allowed or if
    the name resolves to more addresses than we are willing to scan."""
    if len(resolved) > max_ips:
        raise TooManyIPs(
            f"{hostname} resolved to {len(resolved)} addresses; max is {max_ips} per hostname"
        )
    allowed = [ip for ip in resolved if is_allowed(ip, networks)]
    skipped = [ip for ip in resolved if ip not in allowed]
    if not allowed:
        raise NoAllowedIPs(
            f"{hostname} resolved to {', '.join(resolved)}, all outside ALLOWED_CIDRS; not scanned"
        )
    return allowed, skipped
