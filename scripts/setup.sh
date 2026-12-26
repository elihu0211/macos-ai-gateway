#!/bin/bash
# Install dependencies, create secrets and the database. Safe to repeat: existing keys and data stay.
source "$(dirname "$0")/env.sh"
cd "$ROOT"

for tool in uv psql pg_isready node security openssl; do
  command -v "$tool" >/dev/null || die "$tool not found (brew install uv postgresql@18 node)"
done
pg_isready -q || die "PostgreSQL does not answer on port $PGPORT (brew services start postgresql@18)"

echo "== installing dependencies from the lockfiles"
for name in $(services); do uv sync --locked --project "services/$name"; done
if command -v swiftc >/dev/null && [ -f lib/aigw/pdfchild.swift ]; then
  echo "== building native PDF sandbox helper (lib/aigw/pdfchild-native)"
  swiftc -O lib/aigw/pdfchild.swift -o lib/aigw/pdfchild-native ||
    echo "warning: could not compile lib/aigw/pdfchild-native; falling back to pdfchild.py" >&2
fi
if command -v swiftc >/dev/null && [ -f services/ocr/src/pipeline/vision_docs.swift ]; then
  echo "== building native Vision documents helper (services/ocr/vision-docs-native)"
  swiftc -O -parse-as-library services/ocr/src/pipeline/vision_docs.swift -o services/ocr/vision-docs-native ||
    echo "warning: could not compile services/ocr/vision-docs-native; RecognizeDocumentsRequest disabled" >&2
fi
if command -v swiftc >/dev/null && [ -f services/redact/src/redaction/find_names.swift ]; then
  echo "== building native name finder (services/redact/find-names-native)"
  swiftc -O -parse-as-library services/redact/src/redaction/find_names.swift -o services/redact/find-names-native ||
    echo "warning: could not compile services/redact/find-names-native; names are found by their labels only" >&2
fi
if command -v clang++ >/dev/null && [ -f services/ocr/src/pipeline/preprocess/native_lighting.cpp ]; then
  echo "== building native preprocessing library (services/ocr/libpreprocess_native.dylib)"
  clang++ -O3 -std=c++17 -shared -fPIC \
    services/ocr/src/pipeline/preprocess/native_lighting.cpp \
    services/ocr/src/pipeline/preprocess/native_geometry.cpp \
    -o services/ocr/libpreprocess_native.dylib ||
    echo "warning: could not compile services/ocr/libpreprocess_native.dylib; falling back to NumPy" >&2
fi
for name in $(services); do
  [ ! -x "services/$name/fetch.sh" ] || "services/$name/fetch.sh"
done
uv sync --locked --project gateway

site="$(gateway/.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
[ -f "$site/litellm/proxy/_experimental/out/index.html" ] ||
  die "this LiteLLM version ships without the Admin UI; use the one pinned in gateway/pyproject.toml"

echo "== generating the Prisma client"
prisma generate --schema "$site/litellm/proxy/schema.prisma"

echo "== secrets (kept in the Keychain; existing ones are not replaced)"
db_exists="$(psql -d postgres -Atc "select 1 from pg_database where datname = 'litellm'")"
if [ -n "$db_exists" ] && ! kc_has LITELLM_SALT_KEY; then
  die "database litellm exists but the Keychain has no LITELLM_SALT_KEY. A new salt cannot decrypt stored credentials; put the original back first"
fi
kc_has LITELLM_MASTER_KEY || kc_set LITELLM_MASTER_KEY "sk-$(openssl rand -hex 32)"
kc_has LITELLM_SALT_KEY || kc_set LITELLM_SALT_KEY "sk-$(openssl rand -hex 32)"
kc_has LITELLM_UI_PASSWORD || kc_set LITELLM_UI_PASSWORD "$(openssl rand -hex 16)"
kc_has LITELLM_DATABASE_URL ||
  kc_set LITELLM_DATABASE_URL "postgresql://litellm:$(openssl rand -hex 24)@127.0.0.1:$PGPORT/litellm"

echo "== database"
url="$(kc_get LITELLM_DATABASE_URL)"
password="${url#postgresql://litellm:}"
password="${password%%@*}"
# only the SCRAM verifier reaches SQL, so the password stays out of the server log
verifier="$(printf '%s' "$password" | gateway/.venv/bin/python scripts/scram.py)"
[ -n "$(psql -d postgres -Atc "select 1 from pg_roles where rolname = 'litellm'")" ] ||
  psql -d postgres -qc "create role litellm login nosuperuser nocreatedb nocreaterole"
printf "alter role litellm password '%s';\n" "$verifier" | psql -d postgres -q -v ON_ERROR_STOP=1
[ -n "$db_exists" ] || psql -d postgres -qc "create database litellm owner litellm"
psql -d postgres -q -v ON_ERROR_STOP=1 <<'SQL'
revoke connect on database litellm from public;
-- LiteLLM recognises missing tables by the English error message
alter database litellm set lc_messages = 'C';
SQL
PGPASSWORD="$password" psql -h 127.0.0.1 -U litellm -d litellm -Atqc "select 1" >/dev/null ||
  die "cannot connect as role litellm"

mkdir -p "$LOG_DIR"
cat <<MSG

Done.
  Run in the foreground, one terminal each: services/ocr/run.sh, services/redact/run.sh and gateway/run.sh
  Run as background services:               scripts/service.sh install
  Admin UI:       $GATEWAY_URL/ui  (user $UI_USERNAME)
  Read password:  security find-generic-password -a "\$USER" -s $(kc_name LITELLM_UI_PASSWORD) -w
  Store $(kc_name LITELLM_SALT_KEY) in your password manager too: without it, credentials in the database cannot be decrypted.
MSG
