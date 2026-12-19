#!/bin/bash
# Wait until the gateway and every service answer, then run one real recognition per engine.
# A health endpoint only proves a process answers; the smoke tests prove it can still do its job.
# Usage: scripts/healthcheck.sh    HEALTH_TRIES bounds the wait (2 seconds apart, 90 by default)
source "$(dirname "$0")/env.sh"

services_up() {
  local name
  for name in $(services); do
    curl -sf -m 5 "http://127.0.0.1:$(port_of "$name")/health" >/dev/null || return 1
  done
}

smoke() {
  local name
  for name in $(services); do
    [ -f "$ROOT/services/$name/smoke.py" ] || continue
    "$ROOT/services/$name/.venv/bin/python" "$ROOT/services/$name/smoke.py" "$(port_of "$name")" || return 1
  done
}

for _ in $(seq "${HEALTH_TRIES:-90}"); do
  if curl -sf -m 5 http://127.0.0.1:4000/health/readiness >/dev/null && services_up; then
    smoke || die "a smoke test failed, see $LOG_DIR"
    echo "healthy"
    exit 0
  fi
  sleep 2
done
die "the gateway or a service did not answer, see $LOG_DIR"
