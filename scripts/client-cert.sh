#!/bin/bash
# Client certificates for the bundled Caddy (mutual TLS, optional): with PROXY_CLIENT_CA set, the proxy answers only
# callers who show a certificate signed by that authority. A caller makes a key and a request on their own computer
# and sends the request, so the key never travels (docs/en/deploy-server.md, client certificates).
#   scripts/client-cert.sh sign REQUEST.csr [DAYS] > certificate.pem
source "$(dirname "$0")/env.sh"

usage="usage: scripts/client-cert.sh sign REQUEST.csr [DAYS]"
[ "${1:-}" = sign ] && [ -n "${2:-}" ] || die "$usage"
request="$2" days="${3:-365}"
case "$days" in '' | 0* | *[!0-9]*) die "$usage" ;; esac
[ -f "$request" ] || die "no such file: $request"

work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
openssl req -in "$request" -noout -verify >/dev/null 2>&1 || die "$request is not a certificate request"
# the openssl of macOS writes an elliptic key's curve out in numbers unless told to name it, and the proxy takes a
# certificate for such a key from nobody
if openssl req -in "$request" -noout -text 2>/dev/null | grep -q 'Field Type'; then
  die "the key of $request does not name its curve: make it again with -pkeyopt ec_param_enc:named_curve"
fi

# the authority these certificates come from: made on first use, next to settings.env
folder="$(dirname "$SETTINGS_FILE")/client-ca"
ca="$folder/ca.pem" key="$folder/ca.key"
umask 077
if [ ! -f "$key" ]; then
  mkdir -p "$folder"
  printf '%s\n' '[req]' 'distinguished_name = name' '[name]' '[authority]' \
    'basicConstraints = critical, CA:TRUE, pathlen:0' 'keyUsage = critical, keyCertSign' \
    'subjectKeyIdentifier = hash' >"$work/authority.cnf"
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -pkeyopt ec_param_enc:named_curve -nodes \
    -sha256 -days 3650 \
    -config "$work/authority.cnf" -extensions authority -subj "/CN=macos-ai-gateway callers" \
    -keyout "$key" -out "$ca" 2>"$work/log" || die "could not make the authority: $(cat "$work/log")"
fi

# these three lines are all a certificate gets: nothing the request asks for is copied
printf '%s\n' 'basicConstraints = critical, CA:FALSE' 'keyUsage = critical, digitalSignature' \
  'extendedKeyUsage = clientAuth' >"$work/caller.cnf"
openssl x509 -req -sha256 -in "$request" -CA "$ca" -CAkey "$key" -set_serial "0x$(openssl rand -hex 16)" \
  -days "$days" -extfile "$work/caller.cnf" -out "$work/certificate.pem" 2>"$work/log" ||
  die "could not sign: $(cat "$work/log")"

echo "signed for $(openssl x509 -in "$work/certificate.pem" -noout -subject), valid $days days" >&2
if [ "${PROXY_CLIENT_CA:-}" != "$ca" ]; then
  echo "To require certificates, add to $SETTINGS_FILE and run scripts/service.sh restart:" >&2
  echo "  PROXY_CLIENT_CA=\"$ca\"" >&2
fi
cat "$work/certificate.pem"
