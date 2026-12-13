#!/usr/bin/env bash
# End-to-end demo against a running cluster (make up):
#   scan the test target by hostname -> change its open ports -> rescan by IP -> diff -> history
set -euo pipefail
API="http://localhost:${API_PORT:-8000}"
CTL="http://localhost:${TARGET_CTL_PORT:-9000}"

json() { python3 -c "import json,sys; d=json.load(sys.stdin); $1"; }
post_scan() {
  curl -sf -X POST "$API/v1/scans" -H 'content-type: application/json' -d "$1" | json 'print(d["id"])'
}
wait_scan() {
  for _ in $(seq 1 120); do
    status=$(curl -sf "$API/v1/scans/$1" | json 'print(d["status"])')
    [[ "$status" == completed ]] && return 0
    sleep 1
  done
  echo "scan $1 did not complete in time" >&2; exit 1
}
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

step "Reset test target to its default ports"
curl -sf -X PUT "$CTL/ports" -H 'content-type: application/json' -d '{"open":[22,80,443,6379]}'
echo

step "Scan A: hostname 'scan-target' (short name, resolved by the worker's DNS)"
A=$(post_scan '{"targets":["scan-target"],"profile":"quick"}')
wait_scan "$A"
IP=$(curl -sf "$API/v1/scans/$A" | json 'print(d["targets"][0]["results"][0]["ip"])')
curl -sf "$API/v1/scans/$A" | json 't=d["targets"][0]; print("scan", d["id"], "| resolved", t["resolved_ips"], "| open", t["results"][0]["open_ports"])'

step "Change ground truth: close 443 and 6379, open 8080"
curl -sf -X PUT "$CTL/ports" -H 'content-type: application/json' -d '{"open":[22,80,8080]}'
echo

step "Scan B: the same host by IP ($IP)"
B=$(post_scan "{\"targets\":[\"$IP\"]}")
wait_scan "$B"
curl -sf "$API/v1/scans/$B" | json 't=d["targets"][0]; print("scan", d["id"], "| open", t["results"][0]["open_ports"])'

step "Diff A -> B"
curl -sf "$API/v1/scans/$A/diff/$B" | json 'h=d["hosts"][0]; print({k: h[k] for k in ("ip","opened","closed","unchanged","from_targets","to_targets")})'

step "History of $IP (newest first)"
curl -sf "$API/v1/hosts/$IP/scans" | json '[print(s["scan_id"], " via", s["via_targets"], " open", s["open_ports"]) for s in d["scans"]]'

step "Restore test target defaults"
curl -sf -X PUT "$CTL/ports" -H 'content-type: application/json' -d '{"open":[22,80,443,6379]}'
echo
