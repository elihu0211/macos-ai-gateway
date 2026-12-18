#!/bin/bash
# Deploy with git as the source of truth: pull, back up, apply, check, and roll back on failure.
# Run by a person on the server.
source "$(dirname "$0")/env.sh"

services_up() {
  local name
  for name in $(services); do
    curl -sf -m 5 "http://127.0.0.1:$(port_of "$name")/health" >/dev/null || return 1
  done
}

# A health endpoint only proves a process answers; the smoke tests prove it can still do its job
smoke() {
  local name
  for name in $(services); do
    [ -f "$ROOT/services/$name/smoke.py" ] || continue
    "$ROOT/services/$name/.venv/bin/python" "$ROOT/services/$name/smoke.py" "$(port_of "$name")" || return 1
  done
}

healthy() {
  for _ in $(seq "${HEALTH_TRIES:-90}"); do
    if curl -sf -m 5 http://127.0.0.1:4000/health/readiness >/dev/null && services_up; then
      smoke
      return
    fi
    sleep 2
  done
  return 1
}

apply() {
  "$ROOT/scripts/setup.sh" && "$ROOT/scripts/service.sh" install && healthy
}

# wrapped in a function: bash reads it whole before running, so pulling a new version of this file is safe
main() {
  cd "$ROOT"
  [ -z "$(git status --porcelain)" ] ||
    die "the checkout has local changes. Put machine settings in settings.env and commit everything else"
  local old new
  old="$(git rev-parse HEAD)"
  git fetch --quiet
  new="$(git rev-parse '@{upstream}')"
  if [ "$old" = "$new" ]; then
    echo "already up to date (${old:0:7})"
    return
  fi
  git merge-base --is-ancestor "$old" "$new" || die "local and remote histories diverged; resolve by hand"

  echo "applying:"
  git --no-pager log --oneline "$old..$new"
  "$ROOT/scripts/backup.sh"
  git merge --ff-only --quiet "$new"
  if apply; then
    echo "updated to ${new:0:7}"
    return
  fi
  echo "apply failed, rolling back to ${old:0:7}" >&2
  git reset --quiet --keep "$old"
  apply || die "still unhealthy after rolling back, see $LOG_DIR"
  die "rolled back to ${old:0:7}. If the new version migrated tables, restore the backup made above"
}

main "$@"
exit
