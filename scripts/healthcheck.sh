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

# Does PostgreSQL let a local program in without a password? Homebrew's default does, so any account on this Mac could
# read and change the database, whatever the Keychain holds. It is asked the way another account would come: as the
# superuser and as the gateway over TCP, and as the gateway over the socket (where `peer` lets only the owner of a name in).
database_takes_anyone() {
  local target
  for target in "-h 127.0.0.1 -U ${USER:-$(id -un)} -d postgres" "-h 127.0.0.1 -U litellm -d litellm" "-U litellm -d litellm"; do
    # shellcheck disable=SC2086 # the words are separate arguments
    env -u PGPASSWORD PGPASSFILE=/dev/null PGCONNECT_TIMEOUT=3 psql -w $target -Atqc "select 1" >/dev/null 2>&1 && return 0
  done
  return 1
}

# What only the owner of the Mac can set. Advice, not a failure: an update must not roll back over it.
advise() {
  fdesetup isactive >/dev/null 2>&1 ||
    echo "warning: FileVault is off, so whoever has this Mac can read the documents and the database" >&2
  [ ! -d "$DOCUMENTS_DIR" ] || no_backup "$DOCUMENTS_DIR" ||
    echo "warning: Time Machine keeps copies of deleted documents; run: tmutil addexclusion \"$DOCUMENTS_DIR\"" >&2
  [ "$(pmset -g | awk '$1 == "sleep" { print $2 }')" = 0 ] ||
    echo "warning: this Mac may sleep, which stops the services and can write memory to the disk (docs/en/deploy-server.md, step 1)" >&2
  ! database_takes_anyone ||
    echo "warning: PostgreSQL takes connections without a password, so any account on this Mac can read and change the database (docs/en/deploy-server.md, step 4)" >&2
}

for _ in $(seq "${HEALTH_TRIES:-90}"); do
  if curl -sf -m 5 "$GATEWAY_URL/health/readiness" >/dev/null && services_up; then
    smoke || die "a smoke test failed, see $LOG_DIR"
    advise
    echo "healthy"
    exit 0
  fi
  sleep 2
done
die "the gateway or a service did not answer, see $LOG_DIR"
