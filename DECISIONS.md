# Decisions

| Area | Choice | Why |
|---|---|---|
| Language | Python 3.12, FastAPI | Typed models, free OpenAPI docs, asyncio for scanning |
| API | Sync endpoints, SQLAlchemy + psycopg | Simple CRUD; easy to read and test |
| Worker | Async, asyncpg | The scanner is asyncio, so everything runs in one event loop |
| Storage | Postgres 16 | `INET`, arrays, and `SKIP LOCKED` for the queue |
| Queue | A Postgres table, `FOR UPDATE SKIP LOCKED` | No extra broker; a scan and its jobs are saved in one transaction |
| Scan technique | TCP connect with timeouts | No root needed; easy to test |
| Targets | IPv4 or hostname | Matches the spec; hostnames are resolved by the worker and every IP is scanned |
| Local k8s | kind + Kustomize | Runs in Docker; no registry needed |

## Interesting ports
- `quick` (default): nmap's top 100 ports + 14 infra ports = **114**.
- `deep`: every port nmap ranks + the infra ports = **4,266**.
- **Why the infra ports:** nmap's ranking comes from the internet, so it ranks internal services low or leaves them out. Docker API 2375 is #1635; kubelet 10250, etcd and Kafka aren't ranked at all. On an internal network these are the exposures that matter.

## Data model
- `scans`: one row per scan, storing only the **profile**. The port list is derived from it.
- `scan_targets`: one row per submitted target. This is also the work queue.
- `scan_results`: one row per scanned IP, with `open_ports INT[]` (far fewer rows than one per port).

## Crash safety
- **Leases:** a worker's claim on a target lasts 60s and is renewed every 20s. If the worker dies, another worker takes the target over.
- **Fencing:** results are only saved if this worker still owns the target.
- **Limits:** after 3 attempts a target is marked failed, and the scan still completes.

## Safety
- Only `ALLOWED_CIDRS` (private ranges by default) are ever scanned.
- Hostnames are checked after DNS resolution.

## Scaling next
In order: partition `scan_results` by month → read replicas → Kafka/SQS queue → shard by IP → autoscale workers on queue depth.
