#!/bin/bash
# 各腳本共用的路徑、Keychain 存取與 PATH；用 source 載入。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# 這台機器專屬的設定（OCR_WORKERS、OCR_QUEUE、GATEWAY_HOST、PGPORT），不進版控
SETTINGS_FILE="${SETTINGS_FILE:-$HOME/Library/Application Support/macos-ocr-gateway/settings.env}"
if [ -f "$SETTINGS_FILE" ]; then
  set -a
  . "$SETTINGS_FILE"
  set +a
fi
LOG_DIR="${LOG_DIR:-$HOME/Library/Logs/macos-ocr-gateway}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/Library/Application Support/macos-ocr-gateway/backups}"
PGPORT="${PGPORT:-5432}"
export PGPORT
export PRISMA_BINARY_CACHE_DIR="$ROOT/var/prisma"
# launchd 給的 PATH 很短：uv、node、psql 都要自己補
export PATH="$ROOT/gateway/.venv/bin:/opt/homebrew/opt/postgresql@18/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH"

# KEYCHAIN_PREFIX 讓測試用另一組項目，不碰正式金鑰
kc_name() { printf '%s%s' "${KEYCHAIN_PREFIX:-}" "$1"; }
kc_has() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" >/dev/null 2>&1; }
kc_get() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" -w; }
# 值經 stdin 交給 security，不出現在程序參數裡
kc_set() {
  printf 'add-generic-password -a "%s" -s "%s" -U -w "%s"\n' "$USER" "$(kc_name "$1")" "$2" | security -i
}

die() {
  echo "錯誤：$*" >&2
  exit 1
}
