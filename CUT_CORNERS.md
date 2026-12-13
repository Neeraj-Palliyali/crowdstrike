# Cut corners

The time box was 3–4h. Scope was cut up front to fit it. Most important first.

### Security
| Cut / imperfection | With more time |
|---|---|
| No authentication | OIDC or mTLS at the ingress |
| Dev credentials, and Postgres exposed on localhost | Real secrets; no NodePort outside dev |
| No rate limit per subnet | A token bucket per /24 |

### Features
| Cut / imperfection | With more time |
|---|---|
| No SYN scanning (nmap's default half-open scan): we use full TCP connects. SYN needs raw sockets (root / `NET_RAW`) and packet crafting, too much for the time box | A privileged SYN-scan worker pool (e.g. scapy or an nmap/masscan wrapper) behind the same scanner interface: faster and stealthier |
| No full 65,535-port scan | Chunk rows (see Reliability), then a `full` profile |
| No custom port lists, only `quick` / `deep` | Optional `ports` field and a nullable column |
| History by IP only, not by hostname | `GET /v1/targets/{hostname}/scans` |
| No IPv6 | Add IPv6 to the validator and resolver |

### Reliability
| Cut / imperfection | With more time |
|---|---|
| Queue is FIFO across scans: a big scan delays small ones submitted after it | Round-robin: add a new `seq` column (each target's position within its scan) and claim `ORDER BY seq, id`, with aging so big scans still finish |
| One worker scans a whole target: a `deep` hostname with many IPs takes minutes on one worker, and a crash loses all of it | Split work into chunk rows: resolve once, then one row per (IP, port range, e.g. 500 ports); cap running chunks per IP so workers don't gang up on one host; merge chunk results on read. ~15–25 min with AI, but it touches the trickiest locking code |
| A crashed worker restarts the whole target | Save progress per IP (or chunk rows, above) |
| No hand-back on shutdown: a deploy delays running scans up to 60s and uses one retry | Release in-flight targets on SIGTERM |
| No idempotency key: a retried submit can create a duplicate scan | `Idempotency-Key` header |
| Scans store their profile, not their port list: if a profile changes, old scans are read with the new one | Version the profiles |
| A single Postgres instance | CloudNativePG with a replica |

### Scale
| Cut / imperfection | With more time |
|---|---|
| No partitioning or retention | Monthly partitions plus a retention policy |
| No pagination of targets in `GET /v1/scans/{id}` (max 1000) | Keyset pagination |
| An IP reached by two targets in one scan is scanned twice | Deduplicate per scan |

### Dev / ops
| Cut / imperfection | With more time |
|---|---|
| No metrics or tracing | Prometheus, OpenTelemetry, KEDA autoscaling |
| Re-running `dev-up.sh` after a code change keeps the old image running: the tag is always `portscan:dev` and `make up` doesn't restart pods. Workaround: `make reload` | Tag images per build (e.g. git SHA) or restart deployments in `make up` |
| `make info` prints the requested ports, not the real ones, if the cluster was created with different `API_PORT` / `DB_PORT` / `TARGET_CTL_PORT` | Read the actual mappings from `docker port` and warn on mismatch |
| No docker-compose | Add one for a quick loop without k8s |
| The test target can't fake filtered ports | A delay-before-accept mode or an iptables rule |
| nmap port data is a snapshot under the Nmap license | Refresh it in CI after a license review |
