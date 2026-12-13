from ipaddress import IPv4Network

import pytest

from app.config import DEFAULT_ALLOWED_CIDRS, Settings
from app.models import TargetKind
from app.services.targets import (
    InvalidTarget,
    NoAllowedIPs,
    TooManyIPs,
    is_allowed,
    parse_target,
    plan_scan_ips,
    validate_targets,
)

NETS = Settings(allowed_cidrs=DEFAULT_ALLOWED_CIDRS).allowed_networks


@pytest.mark.parametrize(
    ("raw", "expected", "kind"),
    [
        ("10.0.0.5", "10.0.0.5", TargetKind.ipv4),
        ("  192.168.1.1 ", "192.168.1.1", TargetKind.ipv4),
        ("0.0.0.0", "0.0.0.0", TargetKind.ipv4),
        ("db-01", "db-01", TargetKind.hostname),
        ("Host.Example.", "host.example", TargetKind.hostname),
        (
            "scan-target.default.svc.cluster.local",
            "scan-target.default.svc.cluster.local",
            TargetKind.hostname,
        ),
        ("1password.internal", "1password.internal", TargetKind.hostname),
    ],
)
def test_valid_targets(raw, expected, kind):
    t = parse_target(raw)
    assert (t.target, t.kind) == (expected, kind)


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ("", "empty"),
        ("10.0.0.0/24", "CIDR"),
        ("::1", "IPv6"),
        ("fe80::1", "IPv6"),
        ("[::1]", "IPv6"),
        ("10.0.0.5:22", "includes a port"),
        ("10.0.0.300", "octet 300 > 255"),
        ("10.0.0", "not a valid IPv4"),
        ("10.0.0.1.2", "not a valid IPv4"),
        ("10.0.0.010", "leading zero"),
        ("-bad.example", "not a valid IPv4 address or hostname"),
        ("bad-.example", "not a valid IPv4 address or hostname"),
        ("under_score.example", "not a valid IPv4 address or hostname"),
        ("a..b", "empty label"),
        ("a" * 64 + ".example", "over 63"),
        (".".join(["a" * 60] * 5), "maximum is 253"),
    ],
)
def test_invalid_targets(raw, fragment):
    with pytest.raises(InvalidTarget, match=fragment):
        parse_target(raw)


def test_validate_targets_dedupes_and_reports_every_error_with_index():
    parsed, errors = validate_targets(
        ["10.0.0.1", "Host.Example.", "host.example", "10.0.0.0/8", "10.0.0.1", "::1"]
    )
    assert [p.target for p in parsed] == ["10.0.0.1", "host.example"]
    assert [(e.index, e.value) for e in errors] == [(3, "10.0.0.0/8"), (5, "::1")]


@pytest.mark.parametrize(
    ("ip", "allowed"),
    [
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("172.32.0.1", False),
        ("192.168.0.1", True),
        ("127.0.0.1", True),
        ("8.8.8.8", False),
        ("100.64.0.1", False),  # CGNAT is not RFC1918
    ],
)
def test_allowlist(ip, allowed):
    assert is_allowed(ip, NETS) is allowed


def test_plan_scan_ips_scans_allowed_and_skips_others():
    to_scan, skipped = plan_scan_ips("mixed", ["8.8.8.8", "10.0.0.1", "10.0.0.2"], NETS, 32)
    assert to_scan == ["10.0.0.1", "10.0.0.2"]
    assert skipped == ["8.8.8.8"]


def test_plan_scan_ips_fails_when_nothing_allowed():
    with pytest.raises(NoAllowedIPs, match="all outside ALLOWED_CIDRS"):
        plan_scan_ips("example.com", ["93.184.215.14"], NETS, 32)


def test_plan_scan_ips_fails_when_too_many():
    ips = [f"10.0.0.{i}" for i in range(1, 41)]
    with pytest.raises(TooManyIPs, match="resolved to 40 addresses; max is 32"):
        plan_scan_ips("lb", ips, NETS, 32)


def test_custom_allowlist_config():
    nets = Settings(allowed_cidrs="10.1.0.0/16, 192.168.5.0/24").allowed_networks
    assert nets == (IPv4Network("10.1.0.0/16"), IPv4Network("192.168.5.0/24"))
    assert not is_allowed("10.2.0.1", nets)
