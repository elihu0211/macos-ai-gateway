#!/bin/bash
# The unit tests and the type check, run on this Mac. A pull request does not run them on a GitHub macOS runner (those are slow to
# get and the minutes cost many times a Linux one): run this before you push. CI runs the same script on main,
# every week and on demand, so what passes here is what has to pass there.
# Usage: scripts/test.sh [--live]    --live also runs the smoke test of every service that is up
source "$(dirname "$0")/env.sh"
cd "$ROOT"

case "${1:-}" in
  "" | --live) ;;
  *) die "usage: scripts/test.sh [--live]" ;;
esac

run() {
  echo "==> $*"
  "$@"
}

# queues, arbiter and the deploy script; the Documents API over HTTP; de-identification
run uv run --locked --project services/ocr python -m unittest discover -s tests
run uv run --locked --project services/ocr python -m unittest discover -s services/ocr/tests
run uv run --locked --project services/redact python -m unittest discover -s services/redact/tests
run uv run --locked --project services/mlx-ocr python -m unittest discover -s services/mlx-ocr/tests
run scripts/typecheck.sh

if [ "${1:-}" = "--live" ]; then
  # a few tries only: the services are expected to be running already (scripts/service.sh install)
  HEALTH_TRIES="${HEALTH_TRIES:-5}" run scripts/healthcheck.sh
fi
echo "all passed"
