#!/bin/bash
# Type-check the de-identification service with pyright: strict for the service, standard for its tests (the
# settings are in services/redact/pyproject.toml). Pyright reads the packages from the service's own virtualenv,
# which only exists on a Mac (the service needs PyObjC), so this runs here and in the macOS CI jobs, not on Linux.
# Usage: scripts/typecheck.sh
source "$(dirname "$0")/env.sh"
cd "$ROOT"

uv sync --locked --project services/redact  # the virtualenv pyright reads
exec uvx pyright==1.1.414 --project services/redact
