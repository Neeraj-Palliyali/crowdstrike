#!/usr/bin/env bash
# One-shot local Kubernetes environment: checks prerequisites, then `make up`.
# Host ports can be changed: API_PORT=8080 DB_PORT=15432 TARGET_CTL_PORT=9900 ./scripts/dev-up.sh
set -euo pipefail
cd "$(dirname "$0")/.."

missing=()
for tool in docker kind kubectl envsubst make; do
  command -v "$tool" >/dev/null || missing+=("$tool")
done
if ((${#missing[@]})); then
  echo "missing tools: ${missing[*]}" >&2
  echo "install: docker, kind (https://kind.sigs.k8s.io), kubectl, gettext (envsubst), make" >&2
  exit 1
fi
docker info >/dev/null 2>&1 || { echo "docker daemon is not running" >&2; exit 1; }

for port in "${API_PORT:-8000}" "${DB_PORT:-5432}" "${TARGET_CTL_PORT:-9000}"; do
  if ! kind get clusters 2>/dev/null | grep -qx "${CLUSTER:-portscan}" \
     && (echo >"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    echo "host port $port is already in use; pick another, e.g. DB_PORT=15432 $0" >&2
    exit 1
  fi
done

make up
