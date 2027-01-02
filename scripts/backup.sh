#!/bin/bash
# 備份 Bifrost SQLite 資料庫、保留最新的 BACKUP_KEEP 份，並輪替大於 LOG_MAX_MB 的日誌。
source "$(dirname "$0")/env.sh"
umask 077

mkdir -p "$BACKUP_DIR"
db="$ROOT/var/bifrost/config.db"
[ -f "$db" ] || die "bifrost database not found at $db"
file="$BACKUP_DIR/bifrost-$(date +%Y%m%d-%H%M%S).sqlite"
sqlite3 "$db" ".backup '$file.partial'"
mv "$file.partial" "$file"
echo "backed up to $file"

# 放在備份之後：任何設定錯誤都不該阻止備份，但因設定錯誤而刪除任何東西之前要先檢查
check_settings
ls -1t "$BACKUP_DIR"/bifrost-*.sqlite | tail -n +$((BACKUP_KEEP + 1)) | while read -r old; do rm -- "$old"; done

for log in "$LOG_DIR"/*.log; do
  [ -f "$log" ] || continue
  if [ "$(stat -f %z "$log")" -gt $((LOG_MAX_MB * 1024 * 1024)) ]; then
    cp "$log" "$log.1"
    : >"$log"
  fi
done
