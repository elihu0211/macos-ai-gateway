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
# PROXY_CLIENT_CA: only callers with a certificate of this authority get in (scripts/client-cert.sh). A file that is
# not there stops the proxy: starting without the check would open what was meant to be closed.
if [ -n "${PROXY_CLIENT_CA:-}" ]; then
  [ -r "$PROXY_CLIENT_CA" ] || die "PROXY_CLIENT_CA: cannot read $PROXY_CLIENT_CA"
  export PROXY_CLIENT_CA PROXY_TLS=client_tls
else
  export PROXY_TLS=server_tls
fi
exec caddy run --config "$ROOT/deploy/Caddyfile" --adapter caddyfile
