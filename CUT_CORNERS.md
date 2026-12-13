# Cut corners

The time box was 3–4h. Scope was cut up front to fit it.

| Cut / imperfection | With more time |
|---|---|
| No hand-back on shutdown: a deploy delays running scans up to 60s and uses one retry | Release in-flight targets on SIGTERM |
| No custom port lists, only `quick` / `deep` | Optional `ports` field and a nullable column |
| One worker scans a whole target: a `deep` hostname with many IPs takes minutes on one worker, and a crash loses all of it. No full 65,535-port scan for the same reason | Split work into chunk rows: resolve once, then one row per (IP, port range, e.g. 500 ports); cap running chunks per IP so workers don't gang up on one host; merge chunk results on read. ~15–25 min with AI, but it touches the trickiest locking code |
| History by IP only, not by hostname | `GET /v1/targets/{hostname}/scans` |
| No IPv6 | Add IPv6 to the validator and resolver |
| No docker-compose | Add one for a quick loop without k8s |
| No pagination of targets in `GET /v1/scans/{id}` (max 1000) | Keyset pagination |
| Scans store their profile, not their port list: if a profile changes, old scans are read with the new one | Version the profiles |
| Queue is FIFO across scans: a big scan delays small ones submitted after it | Round-robin: add a new `seq` column (each target's position within its scan) and claim `ORDER BY seq, id`, with aging so big scans still finish |
| No authentication | OIDC or mTLS at the ingress |
| No idempotency key: a retried submit can create a duplicate scan | `Idempotency-Key` header |
| A crashed worker restarts the whole target | Save progress per IP |
| An IP reached by two targets in one scan is scanned twice | Deduplicate per scan |
| The test target can't fake filtered ports | A delay-before-accept mode or an iptables rule |
| No rate limit per subnet | A token bucket per /24 |
| No partitioning or retention | Monthly partitions plus a retention policy |
| A single Postgres instance | CloudNativePG with a replica |
| Dev credentials, and Postgres exposed on localhost | Real secrets; no NodePort outside dev |
| No metrics or tracing | Prometheus, OpenTelemetry, KEDA autoscaling |
| nmap port data is a snapshot under the Nmap license | Refresh it in CI after a license review |
