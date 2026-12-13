"""Generate app/scanner/data/top_tcp_ports.txt from nmap's nmap-services frequency data.

Usage:
    curl -fsSL -o /tmp/nmap-services \
        https://raw.githubusercontent.com/nmap/nmap/master/nmap-services
    python scripts/gen_ports.py /tmp/nmap-services [--top N]   # default: every ranked port

Output: one TCP port number per line, most frequently open first (ties broken by port number).
Only the derived port ranking is committed, not the nmap file itself. The source data is
(C) Insecure.Com LLC under the Nmap Public Source License; see DECISIONS.md.
"""

import argparse
import hashlib
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "scanner" / "data" / "top_tcp_ports.txt"


def rank_tcp_ports(lines: list[str]) -> list[int]:
    freq: dict[int, float] = {}
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) < 3 or not fields[1].endswith("/tcp"):
            continue
        port = int(fields[1].split("/")[0])
        f = float(fields[2])
        if f > 0 and 1 <= port <= 65535:
            freq[port] = max(f, freq.get(port, 0.0))
    return sorted(freq, key=lambda p: (-freq[p], p))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("nmap_services", type=Path)
    ap.add_argument("--top", type=int, default=0, help="0 = every port with non-zero frequency")
    args = ap.parse_args()

    raw = args.nmap_services.read_bytes()
    ranked = rank_tcp_ports(raw.decode("utf-8", "replace").splitlines())
    args.top = args.top or len(ranked)
    if len(ranked) < args.top:
        print(f"only {len(ranked)} TCP ports with non-zero frequency", file=sys.stderr)
        return 1
    top = ranked[: args.top]
    header = (
        f"# Top {args.top} TCP ports by open-frequency, most frequent first.\n"
        f"# Derived from nmap-services (sha256 {hashlib.sha256(raw).hexdigest()}),\n"
        "# (C) Insecure.Com LLC, Nmap Public Source License. Regenerate: scripts/gen_ports.py\n"
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(header + "\n".join(map(str, top)) + "\n")
    print(f"wrote {len(top)} ports to {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
