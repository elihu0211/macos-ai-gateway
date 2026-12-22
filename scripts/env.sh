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
LOG_DIR="${LOG_DIR:-$HOME/Library/Logs/macos-ai-gateway}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/Library/Application Support/macos-ai-gateway/backups}"
export DOCUMENTS_DIR="${DOCUMENTS_DIR:-$HOME/Library/Application Support/macos-ai-gateway/documents}"
PGPORT="${PGPORT:-5432}"
export PGPORT
export PRISMA_BINARY_CACHE_DIR="$ROOT/var/prisma"
# launchd passes a very short PATH: add uv, node, psql and friends
export PATH="$ROOT/gateway/.venv/bin:/opt/homebrew/opt/postgresql@18/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH"

# The model services are the folders in services/ that have a service.env
services() {
  local file
  for file in "$ROOT"/services/*/service.env; do basename "$(dirname "$file")"; done
}
port_of() { (. "$ROOT/services/$1/service.env" && echo "$PORT"); }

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
