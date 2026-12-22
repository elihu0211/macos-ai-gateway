#!/bin/bash
# De-identification service. Loopback only: it has no authentication. It reads pages through the OCR service,
# so start that one too (services/ocr/run.sh).
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/redact/service.env"
cd "$ROOT"
venv="$ROOT/services/redact/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

export PYTHONPATH="$ROOT/lib:$ROOT/clients/python/src:$ROOT/services/redact/src:$ROOT/services/redact"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
