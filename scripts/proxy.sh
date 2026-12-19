#!/bin/bash
# TLS reverse proxy in front of the gateway (deploy/Caddyfile). Used when PROXY_HOSTNAME is set.
source "$(dirname "$0")/env.sh"
[ -n "${PROXY_HOSTNAME:-}" ] || die "set PROXY_HOSTNAME in settings.env first"
command -v caddy >/dev/null || die "caddy not found (brew install caddy)"

export PROXY_HOSTNAME
export PROXY_PORT="${PROXY_PORT:-443}"
# who may reach the Admin UI and management routes, space separated
export PROXY_ADMIN_RANGES="${PROXY_ADMIN_RANGES:-127.0.0.1/32 ::1/128}"
export PROXY_MAX_BODY_MB="${PROXY_MAX_BODY_MB:-${OCR_MAX_BODY_MB:-32}}"
# the document limit, plus the multipart framing around the file
export PROXY_MAX_DOCUMENT_MB="${PROXY_MAX_DOCUMENT_MB:-$((${DOCUMENTS_MAX_MB:-50} + 1))}"
exec caddy run --config "$ROOT/deploy/Caddyfile" --adapter caddyfile
