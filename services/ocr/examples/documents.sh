#!/bin/bash
# Upload a PDF or an image, wait, print the text and delete it, with curl and plutil only (both ship with macOS).
#
#   export OCR_API_KEY=sk-...    a key that may use documents: scripts/documents-key.sh
#   services/ocr/examples/documents.sh scan.pdf [text|markdown|json]
# OCR_MODEL picks the engine (hybrid-ocr by default), OCR_BASE_URL the gateway. To trust one root only, use
# documents.py --ca-file: the curl of macOS also accepts what the system trusts, whatever --cacert says.
set -euo pipefail

base="${OCR_BASE_URL:-http://127.0.0.1:4000}"
base="${base%/v1}" # client.py takes the address with /v1, so accept both
file="${1:?usage: documents.sh FILE [text|markdown|json]}"
: "${OCR_API_KEY:?set OCR_API_KEY}"

# the key goes to curl on stdin, so it does not show up in `ps`
api() { printf 'header = "Authorization: Bearer %s"\n' "$OCR_API_KEY" | curl -sS --fail-with-body -K - "$@"; }
field() { plutil -extract "$1" raw -o - -; }

document="$(api -F "file=@\"$file\"" -F "model=${OCR_MODEL:-hybrid-ocr}" "$base/v1/documents")" || { echo "$document" >&2; exit 1; }
id="$(echo "$document" | field id)"
trap 'api -X DELETE "$base/v1/documents/$id" >/dev/null' EXIT

while :; do
  status="$(api "$base/v1/documents/$id" | field status)"
  [ "$status" = completed ] || [ "$status" = failed ] && break
  sleep 2
done

api "$base/v1/documents/$id/result?format=${2:-text}"
echo
[ "$status" = completed ]
