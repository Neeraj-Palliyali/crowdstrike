# Port Scan Service: Design Plan

> **Status:** Built (steps 1–6 committed). Kept as the design record; deviations made during the build are noted inline and in §10b.
> **Spec:** [`../port-scan-assessment.md`](../port-scan-assessment.md)
> **Time box:** ~3–4 hours

---

## 1. Goal

This is an internal auditing service. It scans hosts for open "interesting" TCP ports, keeps every result, and makes changes over time easy to see.

**The API must support:**
1. Submitting a scan (a set of targets: **IPv4 addresses or hostnames**)
2. Getting a scan by ID
3. Getting all scan results for one IP
4. Diffing two scans

**Non-functional requirements:**
- Scalable, or with a clear path to millions of hosts and millions of scans per host
- An intuitive API with helpful errors
- Containerized, with k8s manifests and a one-command local k8s environment
- **Local access from the host machine** (in kind):
  - The API is reachable at `http://localhost:8000`, with the interactive FastAPI docs at `http://localhost:8000/docs` (Swagger UI) and `/redoc`.
  - Postgres is reachable at `localhost:5432`, so GUI clients such as DBeaver can connect. The dev credentials are printed by `make info` and listed in the README.
  - The test target's control API is reachable at `http://localhost:9000/docs`, for opening and closing its ports by hand.
  - The host ports can be overridden (`API_PORT`, `DB_PORT`, `TARGET_CTL_PORT`) to avoid clashing with a local Postgres.
- **A controllable test target:** a test server whose open ports can be changed at runtime, so scans and diffs can be checked against known, changing ground truth (§7b).

---

## 2. Key decisions

| Area | Choice | Why |
|---|---|---|
| Language / API | Python 3.12, **FastAPI** | Typed request and response models, OpenAPI docs for free, async-native. |
| ORM / DB | **SQLAlchemy 2.0**, **Postgres 16**, Alembic. **API: sync** (`def` endpoints, psycopg 3, FastAPI threadpool). **Worker: async** (asyncpg). | The API is plain request/response CRUD, so sync is simpler to read and debug and allows lazy loading. The worker is asyncio-native because the scanner is, so claim, scan and complete run in one event loop. Postgres gives `INET`, arrays, partitioning and `SKIP LOCKED`. |
| Queue | **Postgres table + `FOR UPDATE SKIP LOCKED`** | No extra broker to run. A scan and its jobs are enqueued in **one transaction**, so no job is lost or orphaned. This is good for well over 10k jobs/s on one node, and the queue sits behind an interface so it can be swapped for Kafka or SQS. |
| Target input | **IPv4 addresses and hostnames only.** No CIDRs, no IPv6. | Every input is exactly one target, so the API needs no expansion logic and has no risk of a huge fan-out. Hostnames are resolved to IPv4 (A records) by the worker; see §7. |
| Scan profiles | **`quick`** (top 100 + infra extras = 114 ports, the default) and **`deep`** (every port nmap ranks, 4,259, + extras = 4,266) | `quick` suits frequent monitoring, and `deep` is for periodic thorough audits. Scanning all 65,535 ports is a cut. See §6. |
| Scan technique | **asyncio TCP connect** | Needs no root or `NET_RAW`, so it runs in a locked-down pod. Concurrency and timeouts are bounded. It is easy to test against local sockets. A SYN scan would be faster but needs privileges. |
| Local k8s | **kind** + **Kustomize** | Runs in Docker, `kind load` avoids needing a registry, and Kustomize is built into kubectl. |
| Tooling | `uv`, `ruff`, `pytest`, `pytest-asyncio`, `testcontainers` | Locking dependencies is fast, and the tests run against real Postgres, which the `SKIP LOCKED` semantics need. |

### Sync API, async worker (changed during step 3)
Planning chose async SQLAlchemy everywhere. During step 3 the user switched **the API to sync**: plain `def` endpoints with a sync `Session` (psycopg 3), which FastAPI runs in its threadpool (40 threads by default; the API pool is sized at 10 + 20 overflow).
- **Why:** the API is simple CRUD. Sync code is easier to read, debug and test (TestClient), and avoids async pitfalls such as `MissingGreenlet` on lazy loads, which already caught two AI-written tests.
- **Worker stays async (asyncpg):** the scanner is asyncio, and one event loop runs claim, scan, heartbeat and complete.
- **Cost:** two drivers, built from one driver-agnostic `DATABASE_URL`. Alembic uses the sync driver.

---

## 3. Architecture

```
            ┌──────────────┐  INSERT scan + targets (1 txn)  ┌────────────┐
client ───▶ │  api (xN)    │ ──────────────────────────────▶ │            │
   HTTP     │  FastAPI     │ ◀───────── reads ────────────── │  Postgres  │
            └──────────────┘                                 │            │
            ┌──────────────┐  claim (SKIP LOCKED) / complete │            │
            │  worker (xM) │ ◀─────────────────────────────▶ │            │
            │  asyncio scan│                                 └────────────┘
            └──────┬───────┘
                   │ TCP connect
                   ▼
              target hosts
```

- **One image, three entrypoints:** `uvicorn app.main:app` (API), `python -m app.worker` (worker), and `python -m testtarget` (the test target, used only in dev and tests).
- **The unit of work is one (scan, target)**, not a whole scan. A large scan fans out across every worker, and one slow or filtered host can't hold up the rest.
- The API and the workers scale horizontally and independently.

### Local access (no `kubectl port-forward` needed)
| Component | kind |
|---|---|
| API (`/docs`, `/v1/...`) | `NodePort` Service on 30080, mapped to `localhost:${API_PORT:-8000}` through kind `extraPortMappings` |
| Postgres | `NodePort` Service on 30432, mapped to `localhost:${DB_PORT:-5432}` through kind `extraPortMappings` |
| Test-target control API | `NodePort` Service on 30900, mapped to `localhost:${TARGET_CTL_PORT:-9000}` |

- The port mappings live in `deploy/kind/cluster.yaml`. kind can only set them when the cluster is created, so changing them means recreating the cluster (`make kind-down kind-up`).
- The NodePort for Postgres is added **only in the dev overlay**. In the base manifests Postgres stays `ClusterIP`.
- On WSL2, Windows apps such as DBeaver reach these ports on `localhost` through WSL's localhost forwarding.

---

## 4. Data model

### `scans`
| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `status` | enum `queued \| running \| completed` | There is no scan-level `failed`. Failure is per target, and a scan always completes once every target is `done` or `failed`, so it can never hang. |
| `profile` | enum `quick \| deep` | |
| `ports` | `INT[]` | The exact port set used, so the scan stays reproducible after the profiles change. Up to 4,266 integers, about 17 KB per scan, which is acceptable. |
| `target_count` | int | |
| `created_at`, `started_at`, `finished_at` | timestamptz | |

### `scan_targets` (the queue: one row per submitted target)
| Column | Type | Notes |
|---|---|---|
| `id` | BIGSERIAL PK | |
| `scan_id` | UUID FK | |
| `target` | text | As submitted, normalized: lowercased, trailing dot removed. |
| `target_kind` | enum `ipv4 \| hostname` | |
| `resolved_ips` | `INET[]` (nullable) | Every A record a hostname resolved to. For an IPv4 target this is just that address. |
| `skipped_ips` | `INET[]` (nullable) | Resolved IPs that were outside `ALLOWED_CIDRS` and were not scanned (Q6). |
| `status` | enum `pending \| running \| done \| failed` | |
| `attempts` | int | |
| `lease_expires_at`, `worker_id` | | For recovering from crashed workers. |
| `error` | text | |
| `completed_at` | timestamptz | |

**Indexes:** `UNIQUE (scan_id, target)`, and a partial index `(id) WHERE status = 'pending'` for the claim query.

### `scan_results` (one row per scanned IP)
| Column | Type | Notes |
|---|---|---|
| `id` | BIGSERIAL PK | |
| `scan_id` | UUID FK | Denormalized from the target so diffs don't need a join. |
| `scan_target_id` | BIGINT FK | |
| `ip` | `INET` | |
| `open_ports` | `INT[]` (sorted) | |
| `scanned_at` | timestamptz | |

**Indexes:** `UNIQUE (scan_target_id, ip)`, `(scan_id, ip)` for diffs, and `(ip, scanned_at DESC)` for IP history.

**Why two tables?** Every resolved IP gets scanned (Q2), so one submitted target can produce several results. Claiming, leases and retries stay per target, while results are stored per IP, which is what history and diffs are keyed on.
- An IPv4 target produces exactly one result row.
- A hostname produces one row per A record, up to `MAX_IPS_PER_HOSTNAME` (default 32). A name with more records than that fails with a clear error rather than being silently truncated.
- If two targets in one scan land on the same IP (for example `10.0.0.5` and `db-01` → `10.0.0.5`), the IP is scanned twice and stored twice. Diffs and history merge those rows by **taking the union of their open ports**. This is simpler than coordinating deduplication across workers, and it's listed as a cut.

**Why `open_ports INT[]` rather than one row per port?** With millions of scans per host, storing one row per IP per scan is roughly 10× smaller and needs far fewer index entries. A diff becomes a set difference over two arrays. Closed ports are implied: a port in `scans.ports` that is missing from `open_ports` was closed.

### Scale path (documented, not built)
1. Partition `scan_results` by `scanned_at` (monthly), and `scan_targets` by `completed_at`,, with a retention policy that drops old partitions.
2. Serve history and diff reads from read replicas.
3. Swap the queue for Kafka or SQS behind `worker/queue.py` once write throughput on the primary becomes the bottleneck.
4. Shard by `hash(ip)` (Citus) for very large host counts.

---

## 5. API

Everything is under `/v1`. Errors use **RFC 7807** `application/problem+json`, with `type`, `title`, `status`, `detail` and, where useful, `errors[]` holding field paths.

### `POST /v1/scans`
```json
{ "targets": ["10.0.0.5", "db-01", "scan-target.default.svc.cluster.local"], "profile": "deep" }
```
- `profile` is `quick` (the default) or `deep`. Custom port lists are a cut.
- Each target must be an **IPv4 address** (dotted quad, no leading zeros) or an **RFC 1123 hostname** (labels of 1–63 characters, 253 in total). **Short names** such as `db-01` are allowed and resolve through the worker's DNS search domains (Q5). CIDRs and IPv6 get a 422 that says plainly they are not supported.
- Targets are normalized and duplicates removed. A target cap applies (`MAX_TARGETS`, default 1000).
- **Allowlist:** each scanned address must fall inside `ALLOWED_CIDRS` (default: RFC1918 + loopback). This is an internal tool, and the check stops it being turned into an external scanner.
  - IPv4 targets are checked **in the API**, and a violation gets a 403.
  - Hostnames are checked **in the worker, after resolution** (Q6). Allowed IPs are scanned, and disallowed ones are never connected to; they're recorded in `skipped_ips` and returned as a warning. If **every** resolved IP is disallowed, the target fails. Checking after resolution also covers DNS records that change between submit and scan.
  - `ALLOWED_CIDRS` itself is operator config and uses CIDR notation. Only the API input drops CIDR support.
- Returns **202 Accepted** with a `Location: /v1/scans/{id}` header and a body holding the scan summary.

### `GET /v1/scans/{scan_id}`
Returns:
- status and timestamps
- the port set used
- progress counts (`pending`, `running`, `done`, `failed`)
- per-target results, all returned in one response (there are at most 1000; pagination is a cut). Each target includes `target`, `status`, `resolved_ips`, `skipped_ips` (with a `warnings` entry when it isn't empty), `error`, `completed_at`, and a `results` list with `ip`, `open_ports` and `scanned_at` for each IP

### `GET /v1/hosts/{ip}/scans`
The scan history for **one IPv4 address**, newest first: `scan_id`, `scanned_at`, `open_ports`, `ports_scanned`, and `via_targets` (the submitted targets that led to this IP, such as `db-01.internal.example`). It uses keyset pagination (`?limit=&before=<timestamp,id>`).
- Matching is on the **scanned IP**, so scans submitted by hostname show up too.
- A hostname in the path gets a 422: `history is looked up by IPv4 address; hostname history is not supported yet`. Hostname history is listed as a cut.

### `GET /v1/scans/{a}/diff/{b}`
```json
{
  "from_scan": "a", "to_scan": "b",
  "hosts": [
    { "ip": "10.0.0.5", "opened": [8080], "closed": [6379], "unchanged": [22, 80],
      "from_targets": ["db-01.internal.example"], "to_targets": ["10.0.0.5"] }
  ],
  "only_in_from": [{ "ip": "10.0.0.9", "targets": ["db-01.internal.example"] }],
  "only_in_to": [{ "ip": "10.0.0.7", "targets": ["db-01.internal.example"] }],
  "failed_targets": { "from": [], "to": [{ "target": "db-02.internal.example", "error": "NXDOMAIN" }] },
  "port_coverage": { "from_profile": "quick", "to_profile": "deep", "compared": 100, "only_in_from": 0, "only_in_to": 4900 }
}
```
- Hosts are matched on the **scanned IP**. If a hostname moved from 10.0.0.9 to 10.0.0.7, the old IP appears in `only_in_from` and the new one in `only_in_to`; the `targets` lists show that both came from the same name.
- Only ports scanned in both scans are compared. `port_coverage` summarizes the overlap as counts rather than port lists, since a quick-vs-deep diff would otherwise list 4,900 ports. Ports open in the deep scan but outside the quick scan's set are **not** reported as `opened`.
- Failed targets produce no result rows, so they can't be misread as "every port closed". They are listed under `failed_targets` so the gap is visible.
- `?ip=` filters the diff to a single IP. `?changed_only=true` leaves out hosts with no changes.
- Returns **409** if either scan is unfinished, with a `detail` naming which one.

### Health
`GET /healthz` checks liveness. `GET /readyz` checks readiness and pings the DB.

### Error examples
| Case | Status | Detail |
|---|---|---|
| Malformed target | 422 | `targets[1]: '10.0.0.300' is not a valid IPv4 address or hostname` |
| CIDR submitted | 422 | `targets[0]: CIDR ranges are not supported; list IPv4 addresses or hostnames individually` |
| IPv6 submitted | 422 | `targets[2]: IPv6 is not supported; use an IPv4 address or hostname` |
| Too many targets | 422 | `1,204 targets submitted; max is 1000 per scan` |
| Unknown profile | 422 | `profile must be one of: quick, deep` |
| IPv4 outside the allowlist | 403 | `8.8.8.8 is outside ALLOWED_CIDRS (10.0.0.0/8, 172.16.0.0/12, ...)` |
| Hostname resolves outside the allowlist | target `failed` | `example.com resolved to 93.184.215.14, outside ALLOWED_CIDRS; not scanned` |
| Hostname does not resolve | target `failed` | `db-02.internal.example: NXDOMAIN` |
| Hostname with too many A records | target `failed` | `lb.internal.example resolved to 40 addresses; max is 32 per hostname` |
| Hostname in the history path | 422 | `'db-01' is not an IPv4 address; history is looked up by IP` |
| Unknown ID | 404 | `Scan 'abc…' not found` |
| Diff of an unfinished scan | 409 | `Scan 'abc…' is still running (37/256 targets done)` |

---

## 6. Interesting ports: scan profiles

| Profile | Ports | Typical use | Worst-case time per IP* |
|---|---|---|---|
| `quick` (default) | nmap's **top 100** TCP ports, plus the 14 infra ports below that aren't already in it (**114** in total) | Frequent change monitoring | ~3 s |
| `deep` | **Every TCP port nmap ranks** (4,259 with non-zero open-frequency), plus the 7 infra ports nmap doesn't list (**4,266** in total). The plan originally said "top 5000", but nmap only ranks 4,259; padding to 5,000 would add arbitrary ports. | Periodic thorough audit | ~90 s |

\*A fully filtered host at a 1s connect timeout with 50 connections per host. Hosts that are up and refuse connections finish much faster.

- The rankings come from the frequency data in nmap's `nmap-services` file. `scripts/gen_ports.py` turns it into `app/scanner/data/top_tcp_ports.txt`, a plain list of port numbers that is checked in. Each profile takes a prefix of that list. The nmap data is under the Nmap license, which needs checking before this ships; only the derived port numbers are checked in, and the source is credited in DECISIONS.md.
- **Infra extras:** these ports are added to both profiles even where they aren't in nmap's top 100, because an exposed one is almost always an audit finding:

| Port | Service |
|---|---|
| 2375 / 2376 | Docker API |
| 2379 / 2380 | etcd |
| 6443 | kube-apiserver |
| 10250 | kubelet |
| 6379 | Redis |
| 9200 / 9300 | Elasticsearch |
| 27017 | MongoDB |
| 11211 | Memcached |
| 5432, 3306, 1433 | Postgres, MySQL, MSSQL |
| 9092 | Kafka |
| 5984 | CouchDB |
| 5900, 3389 | VNC, RDP |
| 8080, 8443, 9090 | Alternate HTTP, Prometheus |

The profile sizes can be configured (`QUICK_TOP_N`, `DEEP_TOP_N`).

---

## 7. Worker

**Claiming work (atomic, safe under concurrency):**
```sql
UPDATE scan_targets
SET status = 'running', attempts = attempts + 1,
    lease_expires_at = now() + :lease, worker_id = :worker
WHERE id IN (
  SELECT id FROM scan_targets
  WHERE status = 'pending'
     OR (status = 'running' AND lease_expires_at < now())   -- crashed workers
  ORDER BY id
  LIMIT :batch
  FOR UPDATE SKIP LOCKED
)
RETURNING id, scan_id, target, target_kind;
```
- The claim query skips targets that have already used `MAX_ATTEMPTS` (default 3), by adding `AND attempts < :max` to the expired-lease branch.
- The first claim for a scan moves it from `queued` to `running`.

**Reaper (runs before each claim):** marks targets that have run out of attempts as failed, then closes their scans. Without this, a target whose worker died on its last attempt would stay `running` forever, and so would its scan:
```sql
UPDATE scan_targets SET status = 'failed', completed_at = now(),
       error = 'worker lost during scan ' || attempts || ' times; giving up'
WHERE status = 'running' AND lease_expires_at < now() AND attempts >= :max
RETURNING scan_id;   -- then run the scan-completion update below for each scan_id
```

**Completing a target (fenced):** the worker writes the target's `scan_results` rows (one per IP) and its `done` status in one transaction. The status update is guarded by **`WHERE id = :id AND worker_id = :me AND status = 'running'`**. If it matches 0 rows, this worker lost its lease (a GC pause or network partition, for example) and another worker now owns the target, so the transaction is **rolled back** and no results are written. Without this guard, a worker that was presumed dead could later write duplicate or stale results. In the same transaction the scan is marked completed. **Corrected during the build:** the single conditional update below is *not* race-free under READ COMMITTED. Two workers finishing the last two targets at once each see the other's target as still running, and neither closes the scan. The implementation first takes `SELECT ... FOR NO KEY UPDATE` on the scan row in its own statement, then runs the check in a fresh statement, so the second worker sees the first one's commit. It uses `NO KEY UPDATE` rather than `FOR UPDATE` because inserting `scan_results` takes a foreign-key `KEY SHARE` lock on the same row, and `FOR UPDATE` deadlocked against it:
```sql
UPDATE scans SET status = 'completed', finished_at = now()
WHERE id = :scan_id AND status <> 'completed'
  AND NOT EXISTS (SELECT 1 FROM scan_targets
                  WHERE scan_id = :scan_id AND status IN ('pending','running'));
```

**Resolving (hostname targets only):** `loop.getaddrinfo(host, None, family=AF_INET)`, with a timeout.
- All A records are deduplicated, sorted and stored in `resolved_ips`, and **every one is scanned** (up to `MAX_IPS_PER_HOSTNAME`). The IPs are scanned concurrently, within the global and per-host connection caps.
- Every address is checked against `ALLOWED_CIDRS` before any connection is made. Disallowed IPs go into `skipped_ips` and the rest are scanned. If none are allowed, the target fails (Q6).
- Short names resolve through the worker pod's `/etc/resolv.conf` search domains (Q5).
- NXDOMAIN (the name doesn't exist) fails the target immediately, with no retry. A timeout or SERVFAIL (a temporary DNS failure) is retried up to `MAX_ATTEMPTS`.

**Lease heartbeat:** a `deep` scan of a hostname with many IPs can run for minutes. For example, 32 filtered IPs × 4,266 ports is about 136k connects, which takes around 5 minutes at the global cap of 500. A fixed lease would either expire mid-scan or be uselessly long. Instead, the lease is short (default 60s), and while a target is running a background task extends it every 20s (`UPDATE ... SET lease_expires_at = now() + :lease WHERE id = :id AND worker_id = :me`). If the worker crashes, the heartbeat stops and the target is reclaimed within about a minute. If a heartbeat update matches 0 rows, another worker has taken the target over, so this worker cancels its scan of that target. The fenced complete step is the backstop if the cancellation comes too late.

**Scanning:** `asyncio.wait_for(asyncio.open_connection(ip, port), timeout)`.
- A successful connect means **open**. Refused, timeout or unreachable means **not open**.
- Sockets are closed immediately.
- A global semaphore caps in-flight connections (default 500).
- A second cap of 50 per host avoids hammering one machine.

**Loop:** reap, claim a batch, scan the targets concurrently, complete each one, and back off with jitter when idle.

**Shutdown (SIGTERM, e.g. a rolling deploy or scale-down):** the worker stops claiming and exits. Any targets still running are **not** handed back. Their heartbeats stop, so their leases expire within 60s, and another worker reclaims them; each reclaim uses one attempt. Hand-back on shutdown (releasing targets immediately without using an attempt) was cut to fit the time box; see §10.

---

## 7a. Failure handling: what happens when a pod dies mid-run

Results only become visible when a target **completes**, in a single transaction. A crash therefore never leaves partial results behind: a target is either fully recorded or redone from scratch. Scanning is read-only and idempotent, so redoing it is safe (the host just gets probed again).

| Failure | What happens | Recovery time |
|---|---|---|
| **Worker killed hard** (OOMKilled, node lost, SIGKILL) | Its heartbeats stop, its leases expire, and other workers reclaim its targets on their next claim. Each reclaim uses one attempt. | ≤ lease (60s) + poll interval |
| **Worker gets SIGTERM** (deploy, scale-down, eviction) | Same as a hard kill: its leases expire and other workers reclaim its targets, using one attempt each. Hand-back is a cut. | ≤ lease (60s) |
| **Worker stalls** (GC pause, network partition) but later comes back | Its lease expires and another worker takes over. When the stalled worker returns, its heartbeat or fenced complete matches 0 rows, so it rolls back and discards its results. The first scan that completes is the one recorded. | ≤ lease |
| **A target that kills its worker every time** (e.g. a pathological host causing OOM) | After `MAX_ATTEMPTS` (3) the reaper marks it `failed` with a reason, and the rest of the scan still completes. The scan doesn't hang. | ~3 × lease |
| **API pod dies during `POST /v1/scans`** | The scan and its targets are inserted in one transaction, so they either all exist or none do. The client gets no response and may retry, which can create a duplicate scan; supporting an `Idempotency-Key` header is a cut. | Next request (other replicas, Service failover) |
| **API pod dies during a GET** | Reads are stateless, so the client simply retries. | Immediate |
| **Postgres pod restarts** | Data persists on the PVC. `/readyz` fails, so API pods drop out of the Service, and workers back off and retry their DB calls instead of crash-looping. Scans in flight carry on in memory and get written once the DB is back, if their lease is still valid; otherwise the fence rejects them and they are rescanned. | Pod restart time (single replica; HA is a cut) |
| **The whole cluster goes down** | All state is in Postgres, so on restart expired leases are reclaimed and work resumes where it stopped. | Startup + 60s |

**Delivery guarantee:** each target is scanned **at least once**, and its result is **recorded exactly once**. The fenced complete step and `UNIQUE (scan_target_id, ip)` together ensure this.

---

## 7b. Test target: a server with controllable open ports

The scanner and the diff need ground truth that **changes on demand**. `testtarget/` is a small FastAPI app that opens and closes real TCP listeners at runtime.

**Control API** (port 9000, Swagger UI at `/docs`):
| Method | Path | Effect |
|---|---|---|
| GET | `/ports` | `{"open": [22, 80, 443, 6379]}` |
| PUT | `/ports` | Body `{"open": [...]}`. Replaces the whole set: listeners not in the list are closed and new ones opened. Idempotent, which makes it handy for scripted tests. |
| POST | `/ports/{port}` | Opens one port. A 409 says why if the port is in use or is the control port. |
| DELETE | `/ports/{port}` | Closes one port. Returns 404 if it isn't open. |

- **Listeners:** each open port is an `asyncio.start_server` that accepts and immediately closes the connection. A closed port has no listener, so the kernel answers with a RST, which is a genuine "closed" result. The initial set comes from `OPEN_PORTS` (default `22,80,443,6379`).
- **Privileged ports (< 1024) without root:** the pod sets the sysctl `net.ipv4.ip_unprivileged_port_start=0`, which is a safe sysctl allowed by default since k8s 1.22, and runs as non-root.
- **Must be a headless Service.** A normal ClusterIP Service only forwards the ports declared in its spec, so ports opened at runtime would never show up as open. The `scan-target` Service is therefore `clusterIP: None`: DNS returns the pod IP, and the scanner hits the pod directly. A separate NodePort Service exposes only the control port to the host.
- **Always open:** the control port (9000) shows up as open in any profile that includes it. It is constant, so it never affects a diff.
- **In tests:** pytest starts the same listener manager in-process on `127.0.0.1`, as the ground truth for the scanner unit tests and the end-to-end API test. The test lowers the profile's port list to unprivileged ports through a settings fixture.

## 8. Repository layout

```
app/
  main.py              FastAPI app, routers, exception handlers
  config.py            pydantic-settings
  db.py                async engine / session dependency
  models.py            Scan, ScanTarget, ScanResult
  schemas.py           Pydantic request/response models
  errors.py            problem+json model and handlers
  api/scans.py
  api/hosts.py
  services/targets.py  IPv4/hostname validation, normalization, dedupe, allowlist
  scanner/resolve.py   async A-record resolution with timeout
  services/diff.py     pure diff logic
  scanner/ports.py     profiles (quick/deep) built from the ranked list + infra extras
  scanner/data/top_tcp_ports.txt   ranked port numbers, generated by scripts/gen_ports.py
  scanner/tcp.py       asyncio connect scanner
  worker/__main__.py   worker loop
  worker/queue.py      claim / reap / heartbeat / complete
testtarget/
  __main__.py          control API (FastAPI) + startup from OPEN_PORTS
  listeners.py         ListenerManager: open/close asyncio TCP listeners (also used by tests)
alembic/, alembic.ini  async migrations
tests/unit/            targets, profiles, resolver, diff, scanner + testtarget (in-process listeners)
tests/integration/     testcontainers Postgres: API flow end-to-end, concurrent claims, fencing, reaper
Dockerfile             multi-stage uv build, non-root (api, worker and testtarget share the image)
deploy/k8s/base/       api, worker, postgres StatefulSet, migrate Job, ConfigMap, Secret
deploy/k8s/overlays/dev/  NodePorts (API, Postgres, test-target control), scan-target (headless, 1 replica)
deploy/kind/cluster.yaml  kind cluster config with extraPortMappings (8000, 5432, 9000)
scripts/demo.sh        end-to-end: scan → close a port via the control API → rescan → diff
Makefile               kind-up, build, load, deploy, demo, test, info (URLs + DB creds), openapi (export openapi.json), down
scripts/dev-up.sh      one-shot local k8s setup
README.md, DECISIONS.md, CUT_CORNERS.md, AI_USAGE.md
```

---

## 9. Build order

| # | Step | Estimate |
|---|---|---|
| 1 | Scaffold: uv, config, db, 3 models, Alembic migration | 30m |
| 2 | Target validation, port profiles + generator, DNS resolver, TCP scanner, unit tests | 40m |
| 2b | Test target: ListenerManager, control API, tests | 20m |
| 3 | 4 API endpoints, problem+json, diff service, tests | 50m |
| 4 | Worker: claim, reaper, heartbeat, fenced complete, integration tests | 50m |
| 5 | Dockerfile, Kustomize (incl. headless scan-target), kind config with port mappings, Makefile, demo script | 25m |
| 6 | README, DECISIONS, CUT_CORNERS, AI_USAGE | 20m |
| | **Total** | **≈3h55m**, plus debugging slack |

**Already cut** (each recorded in CUT_CORNERS.md):
- Custom port lists: only the `quick` and `deep` profiles. The data model already stores each scan's exact port set, so adding them later needs no schema change.
- docker-compose: kind is the only local environment.
- Pagination of targets on `GET /v1/scans/{id}`: at most 1000 targets, so all are returned.
- Hand-back on shutdown: on SIGTERM, workers just exit and lease expiry recovers their targets.
- The multi-IP demo service in kind: scanning every IP of a hostname is covered by unit tests only.

**Next to cut if we run over:** the `deep` profile (~15m), then hostname support (~40m, back to the spec's IPv4-only input).

**Not cut, because they are the core of the exercise:** the four endpoints, the worker's correctness (claiming, fencing, the reaper), the concurrency integration tests, and the kind setup.

---

## 10. Planned cuts (to go in CUT_CORNERS.md)

- No authentication or authorization (the next step would be mTLS or OIDC at the ingress, plus a per-team allowlist).
- TCP connect only: no UDP, no SYN scanning, no banner or service detection. With more time, add a privileged SYN-scan worker pool (`NET_RAW`) behind the same scanner interface, and a banner grab on open ports.
- No recurring or scheduled scans. With more time, add a `schedules` table and a scheduler loop (or a k8s CronJob) that submits scans through the API.
- No `Idempotency-Key` on `POST /v1/scans`, so a client retry after a lost response can create a duplicate scan. With more time, store the key with a unique constraint and return the existing scan when it repeats.
- No custom port lists, only the `quick` and `deep` profiles. With more time, add an optional `ports` field; `scans.ports` already stores each scan's exact set, so no schema change is needed.
- No docker-compose; kind is the only local environment. With more time, add a compose file for a faster loop that doesn't need k8s.
- No pagination of targets on `GET /v1/scans/{id}`; up to 1000 are returned at once. With more time, add keyset pagination on `scan_targets.id`.
- No hand-back on shutdown. On SIGTERM the worker just exits, so after a deploy running targets wait up to 60s for their leases to expire, and each reclaim uses one of 3 attempts. With more time, cancel in-flight work on SIGTERM and release it with `SET status='pending', attempts=attempts-1 WHERE worker_id=:me`.
- Multi-IP hostnames are not shown live in kind, only in unit tests. With more time, add a headless Service with 2 replicas of the test target.
- The test target can't simulate a *filtered* port (one that drops packets, so the connect times out); it only produces open or closed (RST). With more time, add an iptables DROP rule in a privileged sidecar, or a delay-before-accept mode.
- A target is the smallest unit of retry. A worker that dies 4 minutes into a `deep` scan loses all of that work; checkpointing per IP or per port chunk would fix this.
- No per-subnet rate limiting. With more time, add a token bucket per /24, kept in Postgres or Redis and checked before each connect batch.
- No CIDR input and no IPv6 (by design for v1). With more time, expand CIDRs in the API (with a cap) and add `AF_INET6` to the resolver and validator.
- **No full 65,535-port scan.** `deep` stops at the 4,266 ranked + extra ports. A `full` profile would be a one-line addition, but in practice it needs rate limiting and per-host sharding: a filtered host at a 1s timeout would take about 22 minutes. The next step is to split a target into port-range chunks so several workers can scan one host in parallel.
- The port ranking is a snapshot of nmap's frequency data. Nothing refreshes it automatically. With more time, regenerate it in CI from a pinned nmap release.
- Scan history is looked up by IPv4 only. A hostname history endpoint (`GET /v1/targets/{hostname}/scans`, matching on the submitted target) would be the next step; the data already supports it, it just needs an index on `scan_targets(target, completed_at)`.
- If two targets in one scan resolve to the same IP, it is scanned twice. Reads merge the duplicate rows; deduplicating per scan in the worker would remove the redundant work.
- Hostnames with more than 32 A records are rejected rather than sampled. With more time, make the limit configurable per scan.
- A diff pairs hosts by IP only, with no "this hostname moved" view. That can be worked out from the `targets` fields. With more time, add a `?by=target` diff mode.
- No table partitioning or retention. With more time, add monthly range partitions with pg_partman and a retention job (see the scale path in §4).
- Postgres runs as a single StatefulSet, not an operator such as CloudNativePG. With more time, use CloudNativePG with a replica and a pooler.
- The dev DB credentials are plain values in a dev-only Secret, and Postgres is exposed on the host for convenience. Neither belongs in any shared environment. With more time, use External Secrets or sealed-secrets, and drop the NodePort outside the dev overlay.
- Structured logs only: no metrics, tracing or HPA. With more time, add Prometheus metrics (queue depth, scan latency, claim conflicts), OpenTelemetry tracing, and a KEDA autoscaler driven by queue depth for the workers.

---

## 10a. Spec traceability (cross-check against `port-scan-assessment.md`)

| Spec item | Where it's covered | Status |
|---|---|---|
| HTTP API that performs scans and persists results | §3, §5, §7 | ✅ |
| Decide and **justify**: interesting ports, scan technique, language, storage, queueing | §2, §6 → `DECISIONS.md` | ✅ |
| Req 1: submit a scan (a set of IP addresses) | `POST /v1/scans` | ✅ Goes beyond the spec: hostnames are accepted too |
| Req 2: retrieve a scan by ID | `GET /v1/scans/{id}` | ✅ |
| Req 3: all scan results for one IP address | `GET /v1/hosts/{ip}/scans` | ✅ |
| Req 4: differences between 2 scans | `GET /v1/scans/{a}/diff/{b}` | ✅ |
| "according to the API spec" | OpenAPI served at `/docs`, plus `openapi.json` exported into the repo (`make openapi`) | ✅ Added after the cross-check |
| Scalable to millions of hosts and millions of scans per host | Horizontal workers, per-target queue, compact `INT[]` results, keyset pagination, §4 scale path | ✅ The path is documented; partitioning is not built |
| Intuitive API, helpful errors | RFC 7807 bodies, error table in §5 | ✅ |
| Source code | repo | ✅ |
| Dockerfile | `Dockerfile` | ✅ |
| k8s artifacts for **all** components and dependencies | `deploy/k8s` (api, worker, Postgres, migrate Job; scan-target in dev) | ✅ |
| Script that sets up a local k8s dev environment | `scripts/dev-up.sh`, `make kind-up deploy` | ✅ |
| Short README (how to run and use) | `README.md` | ✅ |
| Cut corners **and how to address them with more time** | §10 → `CUT_CORNERS.md` | ✅ Remedies added to every item after the cross-check |
| **Time box ~3–4h: "cut scope rather than overrun, and tell us what you cut"** | §9 | ✅ About 3h55m (option 2) after cutting custom ports, compose, pagination, hand-back on shutdown and the multi-IP demo. Further cuts are ordered in §9 |
| AI usage: tooling (models, harness, IDE, config, time) | `AI_USAGE.md` | ⚠️ Needs a time log kept from the start |
| AI usage: key prompts and **session transcript** | `AI_USAGE.md` + `docs/transcripts/` | ⚠️ Needs a plan to export Claude Code sessions |
| AI usage: plan/spec contents | This doc and its git history | ✅ |
| AI usage: 1–2 examples where the AI was wrong | `AI_USAGE.md` | ⚠️ Real candidates from planning are logged in §10b. The write-up is yours |
| AI usage: verification, rejected output, manual tests, turn count | `AI_USAGE.md` | ⚠️ Partly yours; the test and chaos results will be recorded as we go |
| AI usage: reflection | `AI_USAGE.md` | ✍️ Yours to write; I won't draft opinions for you |

## 10b. Running log for AI_USAGE.md (facts only)

- **Tooling:** Claude Code CLI, model Claude Opus 5.5 (`claude-opus-5-5`), on WSL2. Planning used plan mode and `AskUserQuestion`. No `CLAUDE.md` or `AGENTS.md`. MCP servers (artifacts, docs) were available but not used for code.
- **Candidate "AI was wrong" examples from planning:**
  0. **Scope creep: CIDR input.** The spec asks for "a set of IP addresses", but the AI's first plan added CIDR range expansion (with a 4,096 cap and network/broadcast handling). The user asked to change it: "don't support CIDRs just hostnames and IPv4s".
  1. **The worker failure handling had holes.** The first plan said a worker would "finish in-flight targets" on SIGTERM, which a 5-minute deep scan can't do within k8s's 30s grace period. It also had no fencing on complete (a stale worker could write results) and no reaper (a target that ran out of attempts left its scan `running` forever). **Found** when the user asked "what happens if a pod breaks mid run?". **Fixed** with §7a, the fenced complete and the reaper. Release-on-SIGTERM was designed, then cut for time.
  2. **Scope versus the time box.** The AI's estimates grew to about 4h15m and it proposed accepting the overrun, even though the spec says to cut scope rather than overrun. **Found** in this spec cross-check.
  3. **Smaller items:** a DNS-failure bullet landed in the wrong section of the doc. The AI also defaulted to scanning only one IP per hostname and to diffing by hostname; the user overrode both.
- **Caught during the build (step 1–2):**
  - **"Top 5000" was never checked against the data.** The AI planned a top-5000 `deep` profile; generating it showed nmap ranks only 4,259 TCP ports. Fixed: `deep` = all ranked + extras (4,266), user decision.
  - **Two AI-written tests were wrong, not the code:** one touched an unloaded relationship (async `MissingGreenlet`); a concurrency test measured server-side connection lifetime instead of client-side in-flight probes, so it "failed" on correct code. Both rewritten; the second now uses a counting fake.
  - **Evidence for the infra-extras decision:** in nmap's data, Docker API 2375 ranks #1635, Redis #2110, and 6443/10250/etcd/Kafka/Memcached are absent.
- **Caught during the build (step 4), both concurrency bugs in the AI's own design:**
  - **Race in "close the scan when no targets remain".** The plan claimed a single `UPDATE ... WHERE NOT EXISTS` was race-free. Under READ COMMITTED it isn't: two workers finishing the last two targets would each see the other's as running, so the scan would hang. Found by reasoning about the implementation; fixed with a scan-row lock taken in a separate statement first. `test_last_two_targets_finishing_at_once_still_close_the_scan` reproduces the interleaving deterministically.
  - **The fix introduced a deadlock.** `FOR UPDATE` on the scan row conflicted with the foreign-key `KEY SHARE` lock taken when inserting `scan_results`. Found by the end-to-end worker test (`deadlock detected`); fixed with `FOR NO KEY UPDATE`.
  - **Other test bugs:** wrong assumptions in AI-written tests (a datetime passed into SQL, listeners bound to 127.0.0.1 expected to answer on 127.0.0.2). Fixed in the tests; the code was right.
- **Caught during the build (step 5):** a kustomize `images:` rule placed in the base silently skipped `scan-target` (added by the overlay), which would have pulled a non-existent `portscan:latest`; caught by rendering and inspecting the manifests before deploying. The demo script also had a quoting bug, caught on the first run.
- **Verified in kind (step 5):** `make up` deployed on the first try; the demo diff was exact; host access to 8000/9000/5432 worked; force-killing the worker mid-`deep`-scan led to a takeover after 53s (attempts=2) and the scan completed.
- **User change in step 3:** the API was switched from async to sync endpoints with a sync DB session; the worker stays async. See §2.
- **Rejected output:** the user rejected leaving plan mode straight into coding ("write it as an md doc first"), and rejected starting the build before this spec cross-check.

---

## 11. Decisions on hostname handling

| # | Question | Decision |
|---|---|---|
| Q1 | Where are hostnames resolved? | ✅ **In the worker**, at scan time. |
| Q2 | Which A records get scanned when a hostname has several? | ✅ **All of them**, up to 32, giving one `scan_results` row per IP. |
| Q3 | How does host history match? | ✅ **IPv4 only**, matched on the scanned IP. Hostname history is a cut. |
| Q4 | What does the diff match hosts on? | ✅ **The scanned IP.** Submitted targets are shown alongside for context. |
| Q5 | Are short hostnames allowed? | ✅ **Yes.** They resolve through the worker's DNS search domains. |
| Q6 | What happens to resolved IPs outside `ALLOWED_CIDRS`? | ✅ **Allowed IPs are scanned and the others skipped**, recorded in `skipped_ips` with a warning. If every IP is outside, the target fails. |
| Q7 | Port coverage | ✅ **Two profiles: `quick` (top 100 + infra extras = 114, the default) and `deep` (all 4,259 ranked + extras = 4,266)**. Custom port lists and a full-range scan are cuts. |
| Q7b | Target cap per scan | ✅ **1000 entries per `POST /v1/scans`, for both profiles** (configurable through `MAX_TARGETS`). Larger batches are submitted as several scans. |

---

## 12. Verification

**Automated (`make test`):**
- Unit tests:
  - target validation: valid IPv4 and hostnames, plus rejecting CIDR, IPv6, leading zeros, oversized labels and empty input
  - normalization and dedupe, e.g. `Host.Example.` and `host.example` count as the same target
  - allowlist edge cases
  - resolution with a stubbed resolver: NXDOMAIN, timeout, multiple A records (all scanned), more than 32 records, a mix of allowed and disallowed IPs (partial scan plus `skipped_ips`), and all IPs disallowed (target fails)
  - profiles: `quick` and `deep` have the expected sizes, contain the infra extras, and have no duplicates; an unknown profile or a `ports` field is rejected with 422
  - lease heartbeat: the lease is extended while running, and the worker abandons the target when the heartbeat matches 0 rows
  - the diff function: pairing by IP, merging duplicate IPs within a scan, a hostname whose IP moved, failed targets, and quick-vs-deep coverage (ports outside the overlap are never reported as `opened`)
  - test target: `ListenerManager` opens and closes ports, so a raw connect succeeds and then is refused; `PUT /ports` turns the current set into the requested one; the control port can't be closed
  - the scanner against the in-process test target, checking open vs closed detection, including a port closed between two scans
- Integration tests against real Postgres in testcontainers:
  - **the full API flow end to end:** with the in-process test target on 127.0.0.1, submit, let an in-process worker run it, check `open_ports`, close a port through `ListenerManager`, rescan, and check that the diff shows it under `closed`
  - **two concurrent workers never claim the same target**
  - **an expired lease is reclaimed**
  - a scan is completed exactly once
  - **fencing:** worker A claims a target, its lease expires, and worker B reclaims and completes it. When A then tries to complete, it gets 0 rows, rolls back, and B's results are the only ones stored
  - **reaper:** a target with an expired lease that has used up its attempts is marked `failed`, and its scan still completes

**Chaos check (manual, in kind):**
1. Start a `deep` scan of `scan-target`, and `kubectl delete pod --grace-period=0 --force` the worker partway through. Within about a minute another worker should pick up the target and the scan should complete; `attempts` in DBeaver should be 2.
2. `kubectl rollout restart deploy/worker` during a scan. Targets should be reclaimed within about 60s, with `attempts` going up by 1.
3. `kubectl delete pod postgres-0` during a scan. The workers should log their retries and not crash-loop, and the scan should complete once Postgres is back.

**Manual (kind; `make demo` scripts steps 1–5):**
1. `POST /v1/scans` with the **hostname** `scan-target`. It's a headless Service, so it resolves straight to the pod IP.
2. Poll `GET /v1/scans/{id}` until it is completed. 22, 80, 443 and 6379 should be open (the control port 9000 is ranked #141, so only `deep` scans it), and `resolved_ips` should hold the pod IP.
3. Change the ground truth: `curl -X PUT localhost:9000/ports -d '{"open":[22,80,8080]}'`, which closes 443 and 6379 and opens 8080. Then scan again, this time by **IP**.
4. `GET /v1/scans/{a}/diff/{b}` should show `closed: [443, 6379]` and `opened: [8080]`.
5. `GET /v1/hosts/{ip}/scans` should list both scans, because they match on the scanned IP, with `via_targets` showing `scan-target` and the IP. `GET /v1/hosts/scan-target/scans` should return a 422 explaining that history is looked up by IP.
6. Run a `deep` scan of `scan-target` and diff it against an earlier `quick` scan. `port_coverage` should show the overlap, and nothing outside it should be reported as opened.
7. Error paths, each returning a clear problem+json body or target error:
   - a malformed IP
   - a CIDR
   - an IPv6 address
   - a public IP (403)
   - a hostname that doesn't exist (target fails with NXDOMAIN)
   - a hostname that resolves to a public IP (target fails with an allowlist error)
   - an unknown profile, or a `ports` field (422)
   - an unknown ID
   - a diff against an unfinished scan

**Local access checks (kind):**
- `http://localhost:9000/docs` loads the test target's control UI, and toggling a port there is reflected in the next scan.
- `http://localhost:8000/docs` loads Swagger UI, and "Try it out" on `POST /v1/scans` works.
- `curl localhost:8000/readyz` returns 200.
- DBeaver (or `psql -h localhost -p 5432`) connects with the dev credentials and can browse `scans`, `scan_targets` and `scan_results`.
- On WSL2, the same URLs work from a browser and from DBeaver on Windows.
