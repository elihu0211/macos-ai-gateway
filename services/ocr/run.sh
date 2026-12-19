#!/bin/bash
# OCR service. Loopback only: it has no authentication.
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/ocr/service.env"
cd "$ROOT"
venv="$ROOT/services/ocr/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

# Process and thread counts: services/ocr/config/ocr_config.yaml
export PYTHONPATH="$ROOT/lib:$ROOT/services/ocr/src:$ROOT/services/ocr"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
