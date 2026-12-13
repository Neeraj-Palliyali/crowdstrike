# Corners cut and imperfections tolerated

The time box was 3–4 hours. Scope was cut up front to fit it, rather than cut after overrunning. Each item says what was cut and what I'd do with more time.

## Cut deliberately to fit the time box
| Cut | Impact | With more time |
|---|---|---|
| **No hand-back on shutdown** | On SIGTERM (deploy, scale-down) the worker just exits. Its running targets wait up to 60s for their leases to expire, and each reclaim uses one of 3 attempts. | Cancel in-flight work on SIGTERM and release it: `status='pending', attempts=attempts-1 WHERE worker_id=:me`. |
| **No custom port lists** | Only the `quick` and `deep` profiles. A `ports` field gets a 422. | Add an optional `ports` field, stored as a nullable `scans.ports` column used only for custom scans (migration). |
| **No docker-compose** | kind is the only packaged environment (processes can still be run by hand; see the README). | Add a compose file for a quick loop without Kubernetes. |
| **No pagination on `GET /v1/scans/{id}`** | All targets (up to 1,000) come back in one response. | Keyset pagination on `scan_targets.id`. |
| **No multi-IP demo in kind** | "Scan every IP of a hostname" is proven by tests only, not live. | A headless Service with 2 replicas of the test target. |
| **No full 65,535-port scan** | `deep` stops at the 4,266 ranked and extra ports. A filtered host would take about 22 minutes at a 1s timeout. | Split a target into port-range chunks so several workers share one host, and add rate limiting. |
| **No hostname history** | History is looked up by IPv4 only. Scans submitted by hostname are included (`via_targets`). | `GET /v1/targets/{hostname}/scans`, plus an index on `scan_targets(target, completed_at)`. |
| **No CIDR or IPv6 input** | One target is one address or one name. | Expand CIDRs in the API (with a cap), and add `AF_INET6` to the validator and resolver. |

## Imperfections tolerated
| Imperfection | Impact | With more time |
|---|---|---|
| No authentication or authorization | Anyone who can reach the API can scan anything in `ALLOWED_CIDRS`. | mTLS or OIDC at the ingress, plus per-team allowlists. |
| No `Idempotency-Key` | If a response is lost, a client retry can create a duplicate scan. | Store the key with a unique constraint and return the existing scan when it repeats. |
| The target is the smallest unit of retry | A worker that dies four minutes into a `deep` scan of a big hostname loses all of that work. | Checkpoint per IP or per port chunk. |
| A duplicate IP within one scan is scanned twice | `10.0.0.5` and `db-01 → 10.0.0.5` in the same scan both get scanned. Reads merge the two rows, so results are correct but the work is redundant. | Deduplicate per scan in the worker (claim-time lookup of IPs already scanned). |
| More than 32 A records fails the target | Very large round-robin names are rejected rather than sampled. | Make the limit configurable per scan. |
| Diffs pair hosts by IP only | A hostname that moved shows up as one IP disappearing and another appearing (both list the name). | Add a `?by=target` diff mode. |
| The test target can't simulate *filtered* ports | It produces only open and closed (RST), never a timeout. | An iptables DROP rule in a privileged sidecar, or a delay-before-accept mode. |
| No per-subnet rate limiting | Many targets in one subnet are scanned as fast as the caps allow. | A token bucket per /24 (Postgres or Redis). |
| The claim query uses `OR` | Under heavy load, Postgres may not use both partial indexes well. | Split it into two `UNION ALL` branches, or have the reaper requeue expired leases so a claim only reads `pending`. |
| No partitioning or retention | `scan_results` grows forever. | Monthly partitions with pg_partman and a retention policy. |
| Single Postgres StatefulSet | No HA. A restart pauses the API (readiness fails) and the workers (they back off). | CloudNativePG with a replica and a pooler. |
| Dev credentials, and Postgres exposed on the host | Convenient for DBeaver; unsafe anywhere shared. Exposure is limited to the `dev` overlay and bound to `127.0.0.1`. | External Secrets or sealed-secrets, and no NodePort outside dev. |
| Logs only | No metrics, tracing or autoscaling. | Prometheus metrics (queue depth, scan latency, lease losses), OpenTelemetry, KEDA on queue depth. |
| Scans store their profile, not their port list | If a profile definition changes (new ranking, `QUICK_TOP_N`, infra extras), old scans are read with the *current* definition: `port_count`, `ports_scanned` and diff coverage may then not match what was actually scanned. Open ports already recorded are unaffected. | Version the profiles (`scans.profile_version`) and keep old definitions, or snapshot the port list again. |
| The port ranking is a snapshot | nmap's frequency data isn't refreshed. Its license (NPSL) needs checking before commercial use. | Regenerate in CI from a pinned nmap release, after a license review. |
| Image size is 319 MB | Larger than necessary. | A distroless or alpine runtime stage. |
