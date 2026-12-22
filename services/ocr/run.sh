#!/bin/bash
# OCR service. Loopback only: it has no authentication.
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/ocr/service.env"
cd "$ROOT"
venv="$ROOT/services/ocr/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

# Uploads and results are deleted within hours, but a copy in a Time Machine backup would stay.
# The exclusion belongs to the folder, so this runs once (it takes about ten seconds).
mkdir -p "$DOCUMENTS_DIR"
chmod 700 "$DOCUMENTS_DIR"
no_backup "$DOCUMENTS_DIR" || tmutil addexclusion "$DOCUMENTS_DIR" ||
  echo "warning: could not exclude $DOCUMENTS_DIR from Time Machine" >&2

# Process and thread counts: services/ocr/config/ocr_config.yaml
export PYTHONPATH="$ROOT/lib:$ROOT/services/ocr/src:$ROOT/services/ocr"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
