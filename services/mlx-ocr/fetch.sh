#!/bin/bash
# Fetch mlx-community/PaddleOCR-VL-1.8-bf16 weights for services/mlx-ocr.
# Public Apache 2.0 model (~2 GB). SKIP_GATED_MODELS=1 skips the download in CI.
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

if [ "${SKIP_GATED_MODELS:-0}" = 1 ]; then
  echo "SKIP_GATED_MODELS: skipping PaddleOCR-VL-1.8-bf16 download for CI"
  exit 0
fi

python="$ROOT/services/mlx-ocr/.venv/bin/python"
[ -x "$python" ] || die "not installed, run scripts/setup.sh first"

target="${MLX_OCR_MODEL_DIR:-$ROOT/models/paddleocr-vl-1.8-bf16}"
if [ -f "$target/config.json" ]; then
  echo "mlx-ocr weights already present: $target"
  exit 0
fi

mkdir -p "$target"
echo "downloading mlx-community/PaddleOCR-VL-1.8-bf16 -> $target"
"$python" -c '
import sys
from huggingface_hub import snapshot_download
snapshot_download(repo_id="mlx-community/PaddleOCR-VL-1.8-bf16", local_dir=sys.argv[1])
' "$target"
