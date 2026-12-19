#!/bin/bash
# OCR service. Loopback only: it has no authentication.
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/ocr/service.env"
cd "$ROOT"
venv="$ROOT/services/ocr/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

# One model process peaks around 5.5 GB. Keep 16 GB for the system, gateway and database; at most 4.
if [ -z "${OCR_WORKERS:-}" ]; then
  gb=$(($(sysctl -n hw.memsize) / 1073741824))
  OCR_WORKERS=$(((gb - 16) / 10))
  [ "$OCR_WORKERS" -ge 1 ] || OCR_WORKERS=1
  [ "$OCR_WORKERS" -le 4 ] || OCR_WORKERS=4
fi
# Apple Vision: throughput grows with processes, about 0.5 GB each. Half the performance cores, at most 8.
if [ -z "${OCR_VISION_WORKERS:-}" ]; then
  cores=$(sysctl -n hw.perflevel0.physicalcpu 2>/dev/null || sysctl -n hw.physicalcpu)
  OCR_VISION_WORKERS=$((cores / 2))
  [ "$OCR_VISION_WORKERS" -ge 1 ] || OCR_VISION_WORKERS=1
  [ "$OCR_VISION_WORKERS" -le 8 ] || OCR_VISION_WORKERS=8
fi
export OCR_WORKERS OCR_VISION_WORKERS PYTHONPATH="$ROOT/lib:$ROOT/services/ocr"
echo "model processes: $OCR_WORKERS, Vision processes: $OCR_VISION_WORKERS"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
