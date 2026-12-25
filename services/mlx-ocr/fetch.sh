#!/bin/bash
# Fetch MLX OCR weights for services/mlx-ocr (public Apache 2.0 models).
# SKIP_GATED_MODELS=1 skips downloads in CI.
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

if [ "${SKIP_GATED_MODELS:-0}" = 1 ]; then
  echo "SKIP_GATED_MODELS: skipping MLX OCR model downloads for CI"
  exit 0
fi

python="$ROOT/services/mlx-ocr/.venv/bin/python"
[ -x "$python" ] || die "not installed, run scripts/setup.sh first"

fetch_model() {
  local repo="$1"
  local target="$2"
  if [ -f "$target/config.json" ]; then
    echo "mlx-ocr weights already present: $target"
    return
  fi
  mkdir -p "$target"
  echo "downloading $repo -> $target"
  "$python" -c '
import sys
from huggingface_hub import snapshot_download
snapshot_download(repo_id=sys.argv[1], local_dir=sys.argv[2])
' "$repo" "$target"
}

fetch_model "mlx-community/PaddleOCR-VL-1.8-bf16" "${MLX_OCR_MODEL_DIR:-$ROOT/models/paddleocr-vl-1.8-bf16}"
fetch_model "Uzhi-AI/Uzhi-OCR-Luma-3.1" "${MLX_OCR_UZHI_MODEL_DIR:-$ROOT/models/uzhi-ocr-luma-3.1}"
