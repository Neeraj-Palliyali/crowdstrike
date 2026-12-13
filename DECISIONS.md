# Decisions

These are the choices the spec leaves open, each with its reasoning. The full design, including the alternatives considered, is in [`docs/PLAN.md`](docs/PLAN.md).

## Language and framework: Python 3.12 and FastAPI
- FastAPI gives typed request and response models, validation, and OpenAPI docs for free.
- Python's asyncio handles thousands of concurrent TCP connects without threads.

## API sync, worker async
- **API: sync.** The endpoints are plain `def`, use a SQLAlchemy `Session` on psycopg 3, and run in FastAPI's threadpool. The API is simple request/response work, and sync code is easier to read, debug and test.
- **Worker: async** (asyncpg). The scanner is asyncio, so claiming, resolving, scanning, heartbeats and completing all run in one event loop.
- **Cost:** two DB drivers. Both are built from one driver-agnostic `DATABASE_URL`.
- Planning started all-async. The API was changed to sync during the build.

## Storage: Postgres 16
- It has native `INET` and integer arrays.
- `FOR UPDATE SKIP LOCKED` lets the database double as the queue.
- Partitioning gives a scaling path (below).
- Enums are stored as text with CHECK constraints, so adding a value doesn't need `ALTER TYPE`.

**Data model:**

| Table | Holds | Why |
|---|---|---|
| `scans` | One row per scan, with its **profile** (`quick` or `deep`); the port list is derived from the profile, not stored | Smaller rows; the profile is what users choose and compare |
| `scan_targets` | One row per submitted target; **also the queue** | Leases, attempts and errors live per target |
| `scan_results` | One row per **scanned IP**, `open_ports INT[]` | One hostname can resolve to several IPs, and history and diffs are keyed by IP |

**Why `open_ports INT[]` instead of a row per port:**
- It's about 10× fewer rows and index entries when there are millions of scans per host.
- A diff becomes a set operation.
- Closed ports are implied: anything in the scan profile's port list that isn't in `open_ports`.
- **Trade-off:** if a profile definition changes later, old scans are interpreted with the current definition (see CUT_CORNERS). The port list was stored per scan at first; it was dropped during review (migration `0002`).

## Queue: a Postgres table with `SKIP LOCKED`
- **Enqueueing is transactional.** A scan and all its targets are inserted in one transaction, so no job is ever lost or orphaned.
- **No broker to run.** There's no Redis or RabbitMQ to deploy, secure or keep consistent with the DB.
- **The unit of work is one target**, not one scan. A large scan fans out across every worker, and a slow host can't hold the rest back.
- **Crash safety:**
  - Every claim is a lease (60s), renewed by a heartbeat every 20s.
  - A dead worker's targets are reclaimed when the lease expires.
  - Every write is *fenced* (`WHERE worker_id = me AND status = 'running'`), so a worker that lost its lease can't overwrite the new owner's results.
  - After 3 attempts the target is marked failed, and the scan still completes.
  - Delivery is at-least-once scanning with exactly-once recording. See the failure table in [`docs/PLAN.md` §7a](docs/PLAN.md).
- **Two concurrency bugs** were found and fixed during the build (see [`AI_USAGE.md`](AI_USAGE.md)):
  1. "Close the scan when no targets remain" needs a scan-row lock taken in a separate statement first.
  2. That lock must be `FOR NO KEY UPDATE`, or it deadlocks with the foreign-key lock taken by result inserts.
- **Limit:** one Postgres primary handles several thousand claims per second. Beyond that, swap the queue for Kafka or SQS behind `app/worker/queue.py`.

## Scan technique: asyncio TCP connect
- A port is open if the full handshake succeeds within `CONNECT_TIMEOUT`. Refused, timed out (filtered) or unreachable all mean not open.
- It needs no root or `NET_RAW`, so the worker pod drops every capability.
- It's easy to test against real local sockets.
- A SYN scan would be faster and stealthier, but needs privileges.
- There are two concurrency caps: a global one (500) bounds the worker's sockets, and a per-host one (50) avoids hammering a single machine.

## Which ports are "interesting"
There are two profiles, built from nmap's open-frequency data (`scripts/gen_ports.py` → `app/scanner/data/top_tcp_ports.txt`):
- `quick` (the default): the top 100 ports plus the infrastructure extras, **114** in total. It's meant for frequent change monitoring.
- `deep`: **every port nmap ranks** (4,259) plus the extras, **4,266** in total. It's meant for periodic audits.
  - The plan said "top 5000", but nmap only ranks 4,259 TCP ports; anything beyond that would be arbitrary.

**The infra extras exist because nmap's data reflects the internet, not internal networks.** In the snapshot used:
- Docker API 2375 ranks #1635 and Redis 6379 #2110.
- kube-apiserver 6443, kubelet 10250, etcd 2379/2380, Kafka 9092, Memcached 11211 and CouchDB 5984 aren't ranked at all.

Internally, those are exactly the exposures an audit should catch. The full list is in `app/scanner/ports.py`.

**License note:** nmap's data is © Insecure.Com LLC under the Nmap Public Source License. Only the derived ranking of port numbers is committed. Check the license before shipping this commercially.

## Targets: IPv4 addresses and hostnames
- No CIDRs and no IPv6. Every input is exactly one target, so there's no fan-out risk.
- **Hostnames, short names included,** are resolved by the worker at scan time, through the pod's DNS search path.
- **Every resolved IP is scanned**, up to 32 per hostname.
- **`ALLOWED_CIDRS`** (RFC1918 + loopback by default) stops this being used as an external scanner:
  - IPv4 targets are checked at submit time and get a 403.
  - Resolved hostname IPs are checked in the worker. Disallowed IPs are skipped and reported; if none are allowed, the target fails. Checking after resolution also catches DNS that changes between submit and scan.
- **Diffs and history pair hosts by scanned IP.** Each one shows which submitted names led there (`via_targets`, `from_targets`/`to_targets`).

## Scaling path (millions of hosts and scans)
**Built:**
- Stateless API and worker replicas.
- Per-target fan-out.
- Keyset-paginated history on `(ip, scanned_at DESC, id DESC)`.
- Compact results.
- Diffs that never load more than two scans (each at most 1,000 targets).

**Next steps, in order:**
1. Range-partition `scan_results` by month (pg_partman), with retention.
2. Serve history and diff reads from replicas.
3. Move the queue to Kafka or SQS once claims become the bottleneck.
4. Shard by `hash(ip)` (Citus) for very large host counts.
5. Autoscale workers on queue depth (KEDA).

## Kubernetes and local environment
- **Kustomize:** a base plus a `dev` overlay, applied with `kubectl apply -k`, so no extra tooling is needed.
- **kind:** runs in Docker, and `kind load` means no registry is needed.
- **Host access:** NodePorts mapped through `extraPortMappings` to `127.0.0.1`. There's no `port-forward` to keep alive.
- **Migrations** run as a Job on every deploy.
- **The test target's Service is headless.** A ClusterIP Service only forwards the ports it declares, so ports opened at runtime would never show up as open.
