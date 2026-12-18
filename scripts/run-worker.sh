#!/bin/bash
# OCR worker。只聽本機：它沒有驗證。
source "$(dirname "$0")/env.sh"
cd "$ROOT"
[ -x .venv/bin/uvicorn ] || die "尚未安裝，先執行 scripts/setup.sh"
exec .venv/bin/uvicorn worker:app --host 127.0.0.1 --port 8001
