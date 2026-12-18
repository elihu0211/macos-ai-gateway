#!/bin/bash
# 安裝相依、產生金鑰、建立資料庫。可重複執行：既有的金鑰與資料不會被換掉。
source "$(dirname "$0")/env.sh"
cd "$ROOT"

for tool in uv psql pg_isready node security openssl; do
  command -v "$tool" >/dev/null || die "找不到 $tool（brew install uv postgresql@18 node）"
done
pg_isready -q || die "PostgreSQL 沒有在埠 $PGPORT 回應（brew services start postgresql@18）"

echo "== 安裝相依（依鎖檔）"
uv sync --locked
uv sync --locked --project gateway

site="$(gateway/.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
[ -f "$site/litellm/proxy/_experimental/out/index.html" ] ||
  die "這個 LiteLLM 版本的套件沒有附 Admin UI，請用 gateway/pyproject.toml 釘的版本"

echo "== 產生 Prisma client"
prisma generate --schema "$site/litellm/proxy/schema.prisma"

echo "== 金鑰（存 Keychain，已存在的保留）"
db_exists="$(psql -d postgres -Atc "select 1 from pg_database where datname = 'litellm'")"
if [ -n "$db_exists" ] && ! kc_has LITELLM_SALT_KEY; then
  die "資料庫 litellm 已存在但 Keychain 沒有 LITELLM_SALT_KEY。換掉 salt 會讓已存的憑證無法解密，請先放回原值"
fi
kc_has LITELLM_MASTER_KEY || kc_set LITELLM_MASTER_KEY "sk-$(openssl rand -hex 32)"
kc_has LITELLM_SALT_KEY || kc_set LITELLM_SALT_KEY "sk-$(openssl rand -hex 32)"
kc_has LITELLM_UI_PASSWORD || kc_set LITELLM_UI_PASSWORD "$(openssl rand -hex 16)"
kc_has LITELLM_DATABASE_URL ||
  kc_set LITELLM_DATABASE_URL "postgresql://litellm:$(openssl rand -hex 24)@127.0.0.1:$PGPORT/litellm"

echo "== 資料庫"
url="$(kc_get LITELLM_DATABASE_URL)"
password="${url#postgresql://litellm:}"
password="${password%%@*}"
# 只把 SCRAM 雜湊送進 SQL，明文密碼不會留在伺服器日誌
verifier="$(printf '%s' "$password" | gateway/.venv/bin/python scripts/scram.py)"
[ -n "$(psql -d postgres -Atc "select 1 from pg_roles where rolname = 'litellm'")" ] ||
  psql -d postgres -qc "create role litellm login nosuperuser nocreatedb nocreaterole"
printf "alter role litellm password '%s';\n" "$verifier" | psql -d postgres -q -v ON_ERROR_STOP=1
[ -n "$db_exists" ] || psql -d postgres -qc "create database litellm owner litellm"
psql -d postgres -q -v ON_ERROR_STOP=1 <<'SQL'
revoke connect on database litellm from public;
-- LiteLLM 靠英文錯誤訊息判斷資料表是否存在；繁中環境的訊息是中文
alter database litellm set lc_messages = 'C';
SQL
PGPASSWORD="$password" psql -h 127.0.0.1 -U litellm -d litellm -Atqc "select 1" >/dev/null ||
  die "用角色 litellm 連不上資料庫"

mkdir -p "$LOG_DIR"
cat <<MSG

完成。
  前景啟動：scripts/run-worker.sh 與 scripts/run-gateway.sh（各開一個終端機）
  常駐服務：scripts/service.sh install
  管理介面：http://127.0.0.1:4000/ui （帳號 admin）
  讀取密碼：security find-generic-password -a "\$USER" -s $(kc_name LITELLM_UI_PASSWORD) -w
  請把 $(kc_name LITELLM_SALT_KEY) 另存一份到密碼管理器，遺失後資料庫裡的憑證無法解密。
MSG
