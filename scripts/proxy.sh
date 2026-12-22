#!/bin/bash
# TLS reverse proxy in front of the gateway (deploy/Caddyfile). Used when PROXY_HOSTNAME is set.
source "$(dirname "$0")/env.sh"
[ -n "${PROXY_HOSTNAME:-}" ] || die "set PROXY_HOSTNAME in settings.env first"
command -v caddy >/dev/null || die "caddy not found (brew install caddy)"

check_settings

# what deploy/Caddyfile reads. PROXY_ADMIN_RANGES: who may reach the Admin UI and management routes, space separated
export PROXY_HOSTNAME PROXY_PORT PROXY_ADMIN_RANGES GATEWAY_LOCAL_HOST GATEWAY_PORT
# one limit for every model, so it has to let through what the most generous service takes
export PROXY_MAX_BODY_MB="${PROXY_MAX_BODY_MB:-$((OCR_MAX_BODY_MB > REDACT_MAX_BODY_MB ? OCR_MAX_BODY_MB : REDACT_MAX_BODY_MB))}"
# the document limit, plus the multipart framing around the file
export PROXY_MAX_DOCUMENT_MB="${PROXY_MAX_DOCUMENT_MB:-$((DOCUMENTS_MAX_MB + 1))}"
exec caddy run --config "$ROOT/deploy/Caddyfile" --adapter caddyfile
