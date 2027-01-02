#!/bin/bash
# 備份資料庫、保留最新的 BACKUP_KEEP 份，並輪替大於 LOG_MAX_MB 的日誌。
source "$(dirname "$0")/env.sh"
umask 077

mkdir -p "$BACKUP_DIR"
if [ "${GATEWAY_ENGINE:-litellm}" = "bifrost" ]; then
  db="$ROOT/var/bifrost/config.db"
  [ -f "$db" ] || die "bifrost database not found at $db"
  file="$BACKUP_DIR/bifrost-$(date +%Y%m%d-%H%M%S).sqlite"
  sqlite3 "$db" ".backup '$file.partial'"
  mv "$file.partial" "$file"
  echo "backed up to $file"
  check_settings
  ls -1t "$BACKUP_DIR"/bifrost-*.sqlite | tail -n +$((BACKUP_KEEP + 1)) | while read -r old; do rm -- "$old"; done
else
  url="$(kc_get LITELLM_DATABASE_URL)"
  rest="${url#postgresql://litellm:}"
  address="${rest#*@}"
  address="${address%%/*}"

  file="$BACKUP_DIR/litellm-$(date +%Y%m%d-%H%M%S).dump"
  PGPASSWORD="${rest%%@*}" pg_dump -h "${address%:*}" -p "${address##*:}" -U litellm -d litellm -Fc -f "$file.partial"
  mv "$file.partial" "$file"
  echo "backed up to $file"

  # 放在備份之後：任何設定錯誤都不該阻止備份，但因設定錯誤而刪除任何東西之前要先檢查
  check_settings
  ls -1t "$BACKUP_DIR"/litellm-*.dump | tail -n +$((BACKUP_KEEP + 1)) | while read -r old; do rm -- "$old"; done
fi

for log in "$LOG_DIR"/*.log; do
  [ -f "$log" ] || continue
  if [ "$(stat -f %z "$log")" -gt $((LOG_MAX_MB * 1024 * 1024)) ]; then
    cp "$log" "$log.1"
    : >"$log"
  fi
done
