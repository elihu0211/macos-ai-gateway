#!/bin/bash
# Back up the database, keep the latest BACKUP_KEEP, and rotate logs larger than LOG_MAX_MB.
source "$(dirname "$0")/env.sh"
umask 077

url="$(kc_get LITELLM_DATABASE_URL)"
rest="${url#postgresql://litellm:}"
address="${rest#*@}"
address="${address%%/*}"

mkdir -p "$BACKUP_DIR"
file="$BACKUP_DIR/litellm-$(date +%Y%m%d-%H%M%S).dump"
PGPASSWORD="${rest%%@*}" pg_dump -h "${address%:*}" -p "${address##*:}" -U litellm -d litellm -Fc -f "$file.partial"
mv "$file.partial" "$file"
echo "backed up to $file"

# after the backup, which no mistake in a setting should prevent, and before anything is deleted because of one
check_settings
ls -1t "$BACKUP_DIR"/litellm-*.dump | tail -n +$((BACKUP_KEEP + 1)) | while read -r old; do rm -- "$old"; done

for log in "$LOG_DIR"/*.log; do
  [ -f "$log" ] || continue
  if [ "$(stat -f %z "$log")" -gt $((LOG_MAX_MB * 1024 * 1024)) ]; then
    cp "$log" "$log.1"
    : >"$log"
  fi
done
