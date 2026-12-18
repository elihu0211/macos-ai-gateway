#!/bin/bash
# OCR worker。只聽本機：它沒有驗證。
source "$(dirname "$0")/env.sh"
cd "$ROOT"
[ -x .venv/bin/uvicorn ] || die "尚未安裝，先執行 scripts/setup.sh"

# 每個模型程序尖峰約 9 GB。保留 16 GB 給系統、閘道與資料庫，其餘分給模型程序，最多 4 個。
if [ -z "${OCR_WORKERS:-}" ]; then
  gb=$(($(sysctl -n hw.memsize) / 1073741824))
  OCR_WORKERS=$(((gb - 16) / 10))
  [ "$OCR_WORKERS" -ge 1 ] || OCR_WORKERS=1
  [ "$OCR_WORKERS" -le 4 ] || OCR_WORKERS=4
fi
export OCR_WORKERS
echo "模型程序數：$OCR_WORKERS"
exec .venv/bin/uvicorn worker:app --host 127.0.0.1 --port 8001
