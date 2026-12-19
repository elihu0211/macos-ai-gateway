#!/bin/bash
# Let a virtual key use the documents API (/v1/documents).
#
#   scripts/documents-key.sh new ALIAS [USER_ID]   make a key and print it once
#   scripts/documents-key.sh grant                 add the access to an existing key, read from the terminal
#
# Keys of one USER_ID see each other's documents; a key without a user sees only its own.
source "$(dirname "$0")/env.sh"

usage="usage: scripts/documents-key.sh new ALIAS [USER_ID] | grant"
case "${1:-}" in
  new) [ -n "${2:-}" ] || die "$usage" ;;
  grant)
    # typed or piped, never an argument: arguments show up in the shell history and in `ps`
    [ -t 0 ] && printf 'API key to grant: ' >&2
    IFS= read -rs KEY || true
    [ -t 0 ] && echo >&2
    [ -n "${KEY:-}" ] || die "no key given"
    ;;
  *) die "$usage" ;;
esac

MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
export MASTER_KEY KEY="${KEY:-}" GATEWAY="${GATEWAY_URL:-http://127.0.0.1:4000}"

exec python3 - "$@" <<'EOF'
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ACCESS = ["llm_api_routes", "info_routes", "/v1/documents", "/v1/documents/*"]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(path, body=None):
    request = urllib.request.Request(os.environ["GATEWAY"] + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Authorization": "Bearer " + os.environ["MASTER_KEY"],
                                              "Content-Type": "application/json"})
    try:
        with opener.open(request, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        sys.exit(f"error: {path.split('?')[0]} answered {error.code}: {error.read().decode()[:300]}")
    except OSError as error:
        sys.exit(f"error: cannot reach the gateway at {os.environ['GATEWAY']}: {error}")


if sys.argv[1] == "new":
    body = {"key_alias": sys.argv[2], "allowed_routes": ACCESS}
    if len(sys.argv) > 3:
        body["user_id"] = sys.argv[3]
    print(call("/key/generate", body)["key"])
else:
    key = os.environ["KEY"]
    info = call("/key/info?key=" + urllib.parse.quote(key))["info"]
    before = info.get("allowed_routes") or []
    call("/key/update", {"key": key, "allowed_routes": before + [r for r in ACCESS if r not in before]})
    print("granted. The key can now use: " + ", ".join(before + [r for r in ACCESS if r not in before]))
    if not before:
        print("Note: it had no route list before; it is now limited to these.")
EOF
