#!/bin/bash
# 共用路徑、Keychain 存取與 PATH；以 `source` 載入。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# 僅屬本機的設定，不進版控（列於 docs/zh-TW/configuration.md）
SETTINGS_FILE="${SETTINGS_FILE:-$HOME/Library/Application Support/macos-ai-gateway/settings.env}"
if [ -f "$SETTINGS_FILE" ]; then
  set -a
  . "$SETTINGS_FILE"
  set +a
fi
# 只監聽本機某一位址的閘道不會回應 loopback
case "${GATEWAY_HOST:-}" in
"" | 0.0.0.0 | 127.0.0.1 | localhost) ;;
*) export GATEWAY_LOCAL_HOST="${GATEWAY_LOCAL_HOST:-$GATEWAY_HOST}" ;;
esac
# 到此尚未設定的項目套用預設值。預設值不 export：Python 服務讀同一個檔案（lib/aigw/settings.py），且 update.sh 不得把舊
# 版的預設值交給新版的腳本。
load_defaults() {
  local line name
  while IFS= read -r line; do
    case "$line" in [A-Z]*=*) ;; *) continue ;; esac
    name="${line%%=*}"
    [ -n "${!name:-}" ] || eval "$line"
  done <"$ROOT/config/defaults.env"
}
load_defaults
# launchd 傳入的 PATH 很短：加入 uv、caddy、sqlite3 等（var/bin 供測試覆寫）
export PATH="$ROOT/var/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH"

# 模型服務就是 services/ 中帶有 service.env 的資料夾
services() {
  local file
  for file in "$ROOT"/services/*/service.env; do basename "$(dirname "$file")"; done
}
port_of() { (. "$ROOT/services/$1/service.env" && echo "$PORT"); }

# macOS 系統 /usr/bin/python3 為 3.9，aigw.settings 需要 3.10+；優先用已安裝的服務 venv，測試環境則走 PATH 的 python3
py3() {
  if [ -x "$ROOT/services/ocr/.venv/bin/python" ]; then
    "$ROOT/services/ocr/.venv/bin/python" "$@"
  else
    python3 "$@"
  fi
}

# 設定值無法使用時在此停止，在任何東西因它而啟動或刪除之前
check_settings() {
  SETTINGS_FILE="$SETTINGS_FILE" PYTHONPATH="$ROOT/lib" py3 -m aigw.settings ||
    die "correct it in $SETTINGS_FILE (names and defaults: config/defaults.env)"
}

# KEYCHAIN_PREFIX 讓測試使用另一組項目，不動到真正的那組
kc_name() { printf '%s%s' "${KEYCHAIN_PREFIX:-}" "$1"; }
kc_has() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" >/dev/null 2>&1; }
kc_get() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" -w; }
# 值經由 stdin 傳給 security，因此永遠不會出現在程序參數中
kc_set() {
  printf 'add-generic-password -a "%s" -s "%s" -U -w "%s"\n' "$USER" "$(kc_name "$1")" "$2" | security -i
}

# 資料夾上是否掛著另一個磁碟區
mounted() { [ -d "$1" ] && mount | grep -qF " on $(cd "$1" && pwd -P) ("; }
# 卸載並釋放分段續傳的記憶體磁碟
eject_uploads() {
  local folder="$DOCUMENTS_DIR/uploads" device
  mounted "$folder" || return 0
  device="$(df "$folder" | awk 'NR == 2 { print $1 }')"
  diskutil unmount force "$folder" >/dev/null && hdiutil detach "$device" >/dev/null 2>&1
}

# Time Machine 是否排除此檔案或資料夾？
no_backup() { tmutil isexcluded "$1" 2>/dev/null | grep -q '^\[Excluded\]'; }

die() {
  echo "error: $*" >&2
  exit 1
}

# 同一時間只做一個更新、安裝或重啟：兩個同時進行會互相卸載對方的 job。此鎖持有到本程序結束為止，不論如何結束。
take_lock() {
  mkdir -p "$ROOT/var"
  exec 9>"$ROOT/var/update.lock"
  python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null ||
    die "an update or an install is running; try again when it has ended"
}
