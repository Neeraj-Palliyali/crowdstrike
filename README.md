# Port Scan Service

An internal service that scans hosts for open "interesting" TCP ports, stores every result, and shows how a host changed over time.

- **API:** FastAPI (sync endpoints), with OpenAPI docs at `/docs` and the spec exported to [`docs/openapi.json`](docs/openapi.json).
- **Storage and queue:** Postgres 16. The queue is a table that workers claim from with `FOR UPDATE SKIP LOCKED`.
- **Workers:** asyncio TCP connect scanning. They need no root and no `NET_RAW`, and they scale horizontally.
- **Runs on:** Kubernetes (Kustomize), with a one-command local kind environment.

Design and reasoning: [`DECISIONS.md`](DECISIONS.md). Full plan: [`docs/PLAN.md`](docs/PLAN.md). Known gaps: [`CUT_CORNERS.md`](CUT_CORNERS.md). How AI was used: [`AI_USAGE.md`](AI_USAGE.md).

## Quick start (local Kubernetes)

Prerequisites: Docker, [kind](https://kind.sigs.k8s.io), kubectl, make, envsubst (gettext). For the tests you also need [uv](https://docs.astral.sh/uv/).

```bash
./scripts/dev-up.sh   # checks prerequisites and free ports, then: make up
make demo             # scan -> change ports on the test target -> rescan -> diff
make down             # delete the kind cluster (only the one named "portscan")
```

| What | Where |
|---|---|
| API and Swagger UI | http://localhost:8000/docs |
| Test target control (open and close its ports) | http://localhost:9000/docs |
| Postgres, e.g. for DBeaver | `localhost:5432`, db/user/password `scanner` (**dev only**) |

The ports bind to `127.0.0.1`, and WSL2 forwards them to Windows. If a port is taken, change it with `API_PORT=8080 DB_PORT=15432 TARGET_CTL_PORT=9900 ./scripts/dev-up.sh`. The cluster pins host ports when it's created, so changing them later means `make down up`.

After a code change, `make reload` rebuilds the image and restarts the pods. `make help` lists every target.

## Using the API

```bash
# Submit a scan: IPv4 addresses and/or hostnames (short names OK). profile: quick (default) | deep
curl -s -X POST localhost:8000/v1/scans -H 'content-type: application/json' \
  -d '{"targets": ["scan-target", "10.244.0.5"], "profile": "quick"}'
# -> 202 Accepted, Location: /v1/scans/{id}

curl -s localhost:8000/v1/scans/{id}                 # status, progress, per-target results
curl -s localhost:8000/v1/scans/{a}/diff/{b}         # opened / closed / unchanged per IP
curl -s 'localhost:8000/v1/hosts/10.244.0.5/scans?limit=20'   # history, newest first, paginated
```

| Endpoint | Notes |
|---|---|
| `POST /v1/scans` | Up to 1000 targets. Every target is validated in one pass, and all errors are returned together. An IPv4 address outside `ALLOWED_CIDRS` gets a 403. CIDR, IPv6 and `host:port` input get a 422 explaining what's accepted. |
| `GET /v1/scans/{id}` | `status` is `queued`, `running` or `completed`. Each target shows its resolved IPs, skipped IPs (with a warning), an error if it failed, and one result per scanned IP. |
| `GET /v1/scans/{a}/diff/{b}` | Pairs hosts by scanned IP, and compares only ports both scans covered (see `port_coverage`). Failed targets are listed, never shown as "all closed". Returns 409 if a scan is unfinished. Filters: `?ip=`, `?changed_only=true`. |
| `GET /v1/hosts/{ip}/scans` | Every scan that reached this IP, including scans submitted by hostname (see `via_targets`). Cursor pagination: pass `next_cursor` as `?before=`. |
| `GET /healthz`, `/readyz` | Liveness; readiness also checks the DB. |

Every error is RFC 7807 `application/problem+json`, with a field path for each problem:

```json
{"type": "/problems/invalid-targets", "title": "Invalid targets", "status": 422,
 "detail": "1 of 2 target(s) are invalid; nothing was queued",
 "errors": [{"field": "targets[1]", "message": "'10.0.0.0/24' looks like a CIDR range; ranges are not supported, list IPv4 addresses or hostnames individually"}]}
```

**Profiles:**
- `quick`: nmap's top 100 TCP ports plus 14 infrastructure ports, 114 in total.
- `deep`: every port nmap ranks, plus the extras, 4,266 in total.

The extras are ports like the Docker API, etcd, kubelet, kube-apiserver, Redis and Kafka. nmap's internet-derived ranking places them low or omits them, but on an internal network they are the findings that matter. See [`DECISIONS.md`](DECISIONS.md).

## Development

```bash
uv sync
make test        # 89 tests: unit + integration on a throwaway Postgres (testcontainers, needs Docker)
make lint
make openapi     # regenerate docs/openapi.json
```

To run the processes directly, start a Postgres and point `DATABASE_URL` at it:

```bash
export DATABASE_URL=postgresql://scanner:scanner@localhost:5432/scanner
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000      # API
uv run python -m app.worker                  # worker (as many as you like)
CONTROL_PORT=9000 OPEN_PORTS=6379,8080 uv run python -m testtarget   # optional test target
```

**Configuration:** environment variables, all defined in [`app/config.py`](app/config.py).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://scanner:scanner@localhost:5432/scanner` | Any postgresql driver prefix works |
| `ALLOWED_CIDRS` | RFC1918 + `127.0.0.0/8` | The only ranges that will ever be scanned |
| `MAX_TARGETS` / `MAX_IPS_PER_HOSTNAME` | 1000 / 32 | Request and per-hostname caps |
| `CONNECT_TIMEOUT` / `DNS_TIMEOUT` | 1.0 / 3.0 | In seconds |
| `GLOBAL_CONCURRENCY` / `PER_HOST_CONCURRENCY` | 500 / 50 | Per-worker connection caps |
| `LEASE_SECONDS` / `HEARTBEAT_SECONDS` / `MAX_ATTEMPTS` | 60 / 20 / 3 | Crash recovery |
| `QUICK_TOP_N` / `DEEP_TOP_N` | 100 / 0 (all) | Profile sizes |

## Layout

```
app/            api/ (routes), services/ (targets, diff), scanner/ (ports, resolve, tcp), worker/ (queue, runner)
testtarget/     controllable test server (dev and tests only)
alembic/        migrations
tests/          unit/ and integration/ (real Postgres)
deploy/         k8s/base, k8s/overlays/dev, kind/cluster.yaml
scripts/        dev-up.sh, demo.sh, gen_ports.py
```
