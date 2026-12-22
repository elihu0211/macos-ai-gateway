#!/bin/bash
# Print the SHA-256 fingerprint of the root certificate the bundled Caddy gives this server. Callers compare it with
# the file they received, so send it by another channel than the file (docs/en/deploy-server.md, step 10).
source "$(dirname "$0")/env.sh"

root="$HOME/Library/Application Support/Caddy/pki/authorities/local/root.crt"
[ -f "$root" ] || die "no $root yet: Caddy makes it when it first runs (set PROXY_HOSTNAME, then scripts/service.sh install)"
echo "$root"
openssl x509 -in "$root" -noout -fingerprint -sha256
