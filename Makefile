# Port scan service: local dev on kind. `make up` builds everything; `make help` lists targets.
# Every kubectl call pins --context kind-$(CLUSTER), so other clusters are never touched.

CLUSTER         ?= portscan
NS              ?= portscan
IMAGE           ?= portscan:dev
API_PORT        ?= 8000
DB_PORT         ?= 5432
TARGET_CTL_PORT ?= 9000
export API_PORT DB_PORT TARGET_CTL_PORT

KUBECTL := kubectl --context kind-$(CLUSTER)
K       := $(KUBECTL) -n $(NS)

.PHONY: help up kind-up build load deploy reload demo info test lint openapi status logs down

help: ## List targets
	@grep -hE '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

up: kind-up build load deploy info ## Create the cluster, build, deploy everything, print URLs

kind-up: ## Create the kind cluster (host ports from API_PORT/DB_PORT/TARGET_CTL_PORT)
	@if kind get clusters 2>/dev/null | grep -qx '$(CLUSTER)'; then \
		echo "kind cluster '$(CLUSTER)' already exists"; \
	else \
		envsubst < deploy/kind/cluster.yaml | kind create cluster --name $(CLUSTER) --config - --wait 120s; \
	fi

build: ## Build the image (api, worker, migrations and test target share it)
	docker build -t $(IMAGE) .

load: ## Load the image into kind (no registry needed)
	kind load docker-image $(IMAGE) --name $(CLUSTER)

deploy: ## Apply manifests, run migrations, wait for every rollout
	$(K) delete job migrate --ignore-not-found
	$(KUBECTL) apply -k deploy/k8s/overlays/dev
	$(K) rollout status statefulset/postgres --timeout=180s
	$(K) wait --for=condition=complete job/migrate --timeout=180s
	$(K) rollout status deploy/api deploy/worker deploy/scan-target --timeout=180s

reload: build load ## Rebuild the image and restart pods (same tag, so pods must restart)
	$(K) delete job migrate --ignore-not-found
	$(KUBECTL) apply -k deploy/k8s/overlays/dev
	$(K) wait --for=condition=complete job/migrate --timeout=180s
	$(K) rollout restart deploy/api deploy/worker deploy/scan-target
	$(K) rollout status deploy/api deploy/worker deploy/scan-target --timeout=180s

demo: ## Scan the test target, change its ports, rescan, diff (needs a running cluster)
	./scripts/demo.sh

info: ## Print URLs and dev DB credentials
	@echo ""
	@echo "  API            http://localhost:$(API_PORT)"
	@echo "  API docs       http://localhost:$(API_PORT)/docs"
	@echo "  Test target    http://localhost:$(TARGET_CTL_PORT)/docs   (open/close its ports)"
	@echo "  Postgres       localhost:$(DB_PORT)  db=scanner user=scanner password=scanner  (dev only)"
	@echo ""

status: ## Show pods
	$(K) get pods -o wide

logs: ## Recent worker logs
	$(K) logs -l app=worker --tail=50 --prefix

test: ## Run unit + integration tests (needs Docker for testcontainers)
	uv run pytest -q

lint: ## Lint and format check
	uv run ruff check . && uv run ruff format --check .

openapi: ## Export the OpenAPI spec to docs/openapi.json
	uv run python -c "import json; from app.main import app; print(json.dumps(app.openapi(), indent=2))" > docs/openapi.json

down: ## Delete this project's kind cluster (CLUSTER, default portscan) only
	kind delete cluster --name $(CLUSTER)
