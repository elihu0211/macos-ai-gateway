#!/bin/bash
# Shared paths, Keychain access and PATH; load with `source`.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Settings of this machine only, not in version control (listed in docs/en/configuration.md)
SETTINGS_FILE="${SETTINGS_FILE:-$HOME/Library/Application Support/macos-ai-gateway/settings.env}"
if [ -f "$SETTINGS_FILE" ]; then
  set -a
  . "$SETTINGS_FILE"
  set +a
fi
# A gateway that listens on one address of this Mac does not answer on loopback
case "${GATEWAY_HOST:-}" in
"" | 0.0.0.0 | 127.0.0.1 | localhost) ;;
*) export GATEWAY_LOCAL_HOST="${GATEWAY_LOCAL_HOST:-$GATEWAY_HOST}" ;;
esac
# Everything not set by now gets its default. Defaults are not exported: the Python services read the same file
# (lib/aigw/settings.py), and update.sh must not hand the defaults of the old version to the scripts of the new one.
load_defaults() {
  local line name
  while IFS= read -r line; do
    case "$line" in [A-Z]*=*) ;; *) continue ;; esac
    name="${line%%=*}"
    [ -n "${!name:-}" ] || eval "$line"
  done <"$ROOT/config/defaults.env"
}
load_defaults
export PGPORT # for psql and pg_isready
export PRISMA_BINARY_CACHE_DIR="$ROOT/var/prisma"
# launchd passes a very short PATH: add uv, node, psql and friends
export PATH="$ROOT/gateway/.venv/bin:/opt/homebrew/opt/postgresql@18/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH"

# The model services are the folders in services/ that have a service.env
services() {
  local file
  for file in "$ROOT"/services/*/service.env; do basename "$(dirname "$file")"; done
}
port_of() { (. "$ROOT/services/$1/service.env" && echo "$PORT"); }

# Stop here when a setting has a value that cannot be used, before anything is started or deleted because of it
check_settings() {
  SETTINGS_FILE="$SETTINGS_FILE" PYTHONPATH="$ROOT/lib" "$ROOT/gateway/.venv/bin/python" -m aigw.settings ||
    die "correct it in $SETTINGS_FILE (names and defaults: config/defaults.env)"
}

# KEYCHAIN_PREFIX lets tests use a separate set of items and leave the real ones alone
kc_name() { printf '%s%s' "${KEYCHAIN_PREFIX:-}" "$1"; }
kc_has() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" >/dev/null 2>&1; }
kc_get() { security find-generic-password -a "$USER" -s "$(kc_name "$1")" -w; }
# the value goes to security on stdin, so it never appears in process arguments
kc_set() {
  printf 'add-generic-password -a "%s" -s "%s" -U -w "%s"\n' "$USER" "$(kc_name "$1")" "$2" | security -i
}

# Does Time Machine leave this file or folder out?
no_backup() { tmutil isexcluded "$1" 2>/dev/null | grep -q '^\[Excluded\]'; }

die() {
  echo "error: $*" >&2
  exit 1
}

# One update, install or restart at a time: two at once unload each other's jobs. Held until this process ends,
# however it ends.
take_lock() {
  mkdir -p "$ROOT/var"
  exec 9>"$ROOT/var/update.lock"
  python3 -c 'import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)' 2>/dev/null ||
    die "an update or an install is running; try again when it has ended"
}
