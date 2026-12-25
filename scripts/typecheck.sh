#!/bin/bash
# Type-check the Python of the whole repository with pyright, as the editor does: pyrightconfig.json holds the one
# set of settings, strict for the de-identification service, the shared library and the client, standard for the OCR
# service and for every test. Each service is checked against its own virtualenv, which only exists on a Mac (they
# need PyObjC), so this runs here and in the macOS CI jobs, not on Linux.
# Usage: scripts/typecheck.sh [pyright options]
source "$(dirname "$0")/env.sh"
cd "$ROOT"

# the virtualenvs pyright reads; --inexact leaves whatever else is installed in them, and the client group is
# where the example scripts' openai comes from
uv sync --locked --inexact --project services/ocr --group client
uv sync --locked --inexact --project services/redact
uv sync --locked --inexact --project services/mlx-ocr
exec uvx pyright==1.1.414 "$@"
