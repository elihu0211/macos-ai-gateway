#!/bin/bash
# MLX VLM OCR service (PaddleOCR-VL-1.8 BF16). Loopback only: it has no authentication.
source "$(dirname "$0")/../../scripts/env.sh"
source "$ROOT/services/mlx-ocr/service.env"
cd "$ROOT"
venv="$ROOT/services/mlx-ocr/.venv"
[ -x "$venv/bin/uvicorn" ] || die "not installed, run scripts/setup.sh first"

export PYTHONPATH="$ROOT/lib:$ROOT/services/mlx-ocr"
exec "$venv/bin/uvicorn" worker:app --host 127.0.0.1 --port "$PORT"
