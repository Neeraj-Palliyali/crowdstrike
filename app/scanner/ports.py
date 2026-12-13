"""Which ports are "interesting": scan profiles.

The ranking comes from nmap's open-frequency data (scripts/gen_ports.py), which reflects the
public internet. Internal infrastructure ports rank poorly or are missing there: in the
snapshot used, Docker API 2375 is #1635 and Redis 6379 #2110, while kube-apiserver 6443,
kubelet 10250, etcd, Kafka, Memcached and CouchDB aren't listed at all. On an internal
network these are exactly the exposures an audit cares about, so they are always added.
"""

from functools import lru_cache
from pathlib import Path

from app.config import Settings
from app.models import ScanProfile

DATA_FILE = Path(__file__).parent / "data" / "top_tcp_ports.txt"

INFRA_EXTRAS: dict[int, str] = {
    2375: "Docker API (plain)",
    2376: "Docker API (TLS)",
    2379: "etcd client",
    2380: "etcd peer",
    6443: "Kubernetes API server",
    10250: "kubelet",
    6379: "Redis",
    9200: "Elasticsearch HTTP",
    9300: "Elasticsearch transport",
    27017: "MongoDB",
    11211: "Memcached",
    5432: "PostgreSQL",
    3306: "MySQL",
    1433: "MSSQL",
    9092: "Kafka",
    5984: "CouchDB",
    5900: "VNC",
    3389: "RDP",
    8080: "HTTP alternate",
    8443: "HTTPS alternate",
    9090: "Prometheus / admin UIs",
}


@lru_cache
def ranked_ports() -> tuple[int, ...]:
    """All ranked TCP ports, most frequently open first."""
    lines = DATA_FILE.read_text().splitlines()
    return tuple(int(x) for x in lines if x.strip() and not x.startswith("#"))


def profile_ports(profile: ScanProfile, settings: Settings) -> list[int]:
    """Sorted, de-duplicated port list for a profile."""
    ranked = ranked_ports()
    n = settings.quick_top_n if profile is ScanProfile.quick else settings.deep_top_n
    top = ranked if n <= 0 else ranked[:n]
    return sorted(set(top) | set(INFRA_EXTRAS))
