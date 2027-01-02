#!/bin/bash
# 備份虛擬金鑰檔案（若有設定 BIFROST_KEYS_FILE）、保留最新的 BACKUP_KEEP 份，並輪替大於 LOG_MAX_MB 的日誌。
source "$(dirname "$0")/env.sh"
umask 077

mkdir -p "$BACKUP_DIR"
if [ -n "${BIFROST_KEYS_FILE:-}" ] && [ -f "$BIFROST_KEYS_FILE" ]; then
  file="$BACKUP_DIR/keys-$(date +%Y%m%d-%H%M%S).json"
  cp "$BIFROST_KEYS_FILE" "$file.partial"
  mv "$file.partial" "$file"
  echo "backed up keys to $file"
fi

# 放在備份之後：任何設定錯誤都不該阻止備份，但因設定錯誤而刪除任何東西之前要先檢查
check_settings
if compgen -G "$BACKUP_DIR/keys-*.json" >/dev/null; then
  ls -1t "$BACKUP_DIR"/keys-*.json | tail -n +$((BACKUP_KEEP + 1)) | while read -r old; do rm -- "$old"; done
fi

for log in "$LOG_DIR"/*.log; do
  [ -f "$log" ] || continue
  if [ "$(stat -f %z "$log")" -gt $((LOG_MAX_MB * 1024 * 1024)) ]; then
    cp "$log" "$log.1"
    : >"$log"
  fi
done
