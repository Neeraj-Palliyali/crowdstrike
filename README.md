# Port Scan Service

Scans internal hosts for open TCP ports, stores every result, and diffs scans over time.

FastAPI + Postgres (also the job queue) + async scan workers, on Kubernetes.
More: [DECISIONS](DECISIONS.md) · [CUT_CORNERS](CUT_CORNERS.md) · [AI_USAGE](AI_USAGE.md) · [plan](docs/PLAN.md) · [OpenAPI](docs/openapi.json)

## Run it (local Kubernetes)

Needs Docker, kind, kubectl, make, envsubst.

```bash
./scripts/dev-up.sh   # create cluster, build, deploy
make demo             # scan -> change ports -> rescan -> diff
make down             # delete the cluster
```

| | |
|---|---|
| API docs | http://localhost:8000/docs |
| Test target (toggle its ports) | http://localhost:9000/docs |
| Postgres (DBeaver) | `localhost:5432`, db/user/password `scanner` (dev only) |

Ports busy? `API_PORT=8080 DB_PORT=15432 TARGET_CTL_PORT=9900 ./scripts/dev-up.sh`. After code changes: `make reload`.

## API

| Endpoint | What it does |
|---|---|
| `POST /v1/scans` | `{"targets": ["10.0.0.5", "db-01"], "profile": "quick"}` → 202 + `Location` |
| `GET /v1/scans/{id}` | Status, progress, open ports per target and IP |
| `GET /v1/scans/{a}/diff/{b}` | Opened / closed / unchanged ports per IP |
| `GET /v1/hosts/{ip}/scans` | Scan history for one IP, newest first (paginated) |

- **Targets:** IPv4 addresses or hostnames, up to 1000 per scan. Only internal ranges (`ALLOWED_CIDRS`) are scanned.
- **Profiles:** `quick` scans 114 ports; `deep` scans 4,266.
- **Errors:** `application/problem+json`, with the offending field named.

## Develop

```bash
uv sync
make test     # 89 tests (needs Docker for a throwaway Postgres)
make lint
```

Settings are environment variables, listed in [`app/config.py`](app/config.py).
