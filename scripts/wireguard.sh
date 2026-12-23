#!/bin/bash
# Calls over WireGuard. wireproxy connects from this Mac to the peers in wireproxy.conf, and what they send to the
# gateway's port on the VPN goes to the gateway, which keeps listening on loopback. It runs in user space: no network
# interface and no administrator rights. How to set it up: docs/en/deploy-server.md, step 10.
# Usage: scripts/wireguard.sh [--check]    --check only reads the configuration
source "$(dirname "$0")/env.sh"

case "${1:-}" in
"" | --check) ;;
*) die "usage: scripts/wireguard.sh [--check]" ;;
esac

config="$(dirname "$SETTINGS_FILE")/wireproxy.conf"
[ -f "$config" ] || die "no $config; copy deploy/wireproxy.example.conf there and fill it in"
command -v wireproxy >/dev/null || die "wireproxy not found, see docs/en/deploy-server.md, step 10"
grep -qE '^[[:space:]]*PrivateKey[[:space:]]*=[[:space:]]*[$]WIREGUARD_PRIVATE_KEY[[:space:]]*$' "$config" ||
  die "write PrivateKey = \$WIREGUARD_PRIVATE_KEY in $config; the key itself belongs in the Keychain"
WIREGUARD_PRIVATE_KEY="$(kc_get WIREGUARD_PRIVATE_KEY)" ||
  die "cannot read $(kc_name WIREGUARD_PRIVATE_KEY) from the Keychain: it is not there, or the Keychain is locked"
# wireproxy writes a key it cannot use into its log
[[ "$WIREGUARD_PRIVATE_KEY" =~ ^[A-Za-z0-9+/]{43}=$ ]] ||
  die "$(kc_name WIREGUARD_PRIVATE_KEY) in the Keychain is not a WireGuard key"
export WIREGUARD_PRIVATE_KEY

[ "${1:-}" != --check ] || exec wireproxy -n -c "$config"

# wireproxy 1.1.3 keeps a call open without an answer when nothing listens on the gateway's port. So it starts after the
# gateway, and service.sh restarts it after the gateway too.
until curl -s -m 5 -o /dev/null "$GATEWAY_URL/health/liveliness"; do sleep 2; done
# It runs wireproxy, and ends with it when the tunnel is dead: launchd starts this script again.
exec "$ROOT/gateway/.venv/bin/python" "$ROOT/scripts/wireguard_watch.py" "$config"
