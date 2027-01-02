#!/bin/bash
# LiteLLM Proxy 與 Admin UI。監聽 loopback；其他機器經 Cloudflare Tunnel、WireGuard 或內部 HTTPS 進來。
source "$(dirname "$0")/../scripts/env.sh"
cd "$ROOT"
if [ "${GATEWAY_ENGINE:-litellm}" = "bifrost" ]; then
  exec "$ROOT/gateway/bifrost/run.sh"
fi
[ -x gateway/.venv/bin/litellm ] || die "not installed, run scripts/setup.sh first"
check_settings

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
LITELLM_SALT_KEY="$(kc_get LITELLM_SALT_KEY)"
DATABASE_URL="$(kc_get LITELLM_DATABASE_URL)"
UI_PASSWORD="$(kc_get LITELLM_UI_PASSWORD)"
export LITELLM_MASTER_KEY LITELLM_SALT_KEY DATABASE_URL UI_PASSWORD
export UI_USERNAME

# gateway/config.yaml 會讀的值
export GATEWAY_MAX_REQUESTS
OCR_API_BASE="http://127.0.0.1:$(port_of ocr)/v1"
REDACT_API_BASE="http://127.0.0.1:$(port_of redact)/v1"
MLX_OCR_API_BASE="http://127.0.0.1:$(port_of mlx-ocr)/v1"
OCR_DOCUMENTS_URL="$OCR_API_BASE/documents"
# 呼叫端至少要等到服務允許工作執行的時間
OCR_REQUEST_TIMEOUT=$((OCR_JOB_TIMEOUT > 600 ? OCR_JOB_TIMEOUT : 600))
REDACT_REQUEST_TIMEOUT=$((REDACT_JOB_TIMEOUT > 900 ? REDACT_JOB_TIMEOUT : 900))
MLX_OCR_REQUEST_TIMEOUT=$((MLX_OCR_JOB_TIMEOUT > 600 ? MLX_OCR_JOB_TIMEOUT : 600))
export OCR_API_BASE REDACT_API_BASE MLX_OCR_API_BASE OCR_DOCUMENTS_URL
export OCR_REQUEST_TIMEOUT REDACT_REQUEST_TIMEOUT MLX_OCR_REQUEST_TIMEOUT

# PRODUCTION 讓 load_dotenv 不去讀散落的 .env
export LITELLM_MODE=PRODUCTION
export LITELLM_LOG
# settings.env 會匯出其中每個名稱，這裡若是 `true` 會蓋過 gateway/config.yaml 的
# store_prompts_in_spend_logs。另一個會記錄內容的變數是 LITELLM_LOG=DEBUG：check_settings 會拒絕它。
export STORE_PROMPTS_IN_SPEND_LOGS=false
# 不對外抓取價目表、公告或範本，也沒有遙測
export LITELLM_LOCAL_MODEL_COST_MAP=True
export LITELLM_LOCAL_BLOG_POSTS=True
export LITELLM_LOCAL_WHATS_NEW=True
export LITELLM_LOCAL_POLICY_TEMPLATES=true
export LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=True
export LITELLM_LOCAL_AUTOROUTER_PRESETS=True
export LITELLM_TELEMETRY_DISABLED=true
# 任何呼叫端都不會得知服務與資料庫在哪裡監聽，或 LiteLLM 的版本：見 gateway/hide_internals.py。
# 不執行啟動 hook 的 LiteLLM 會不讀該變數而照樣透露，所以根本不啟動它。
grep -qs LITELLM_WORKER_STARTUP_HOOKS gateway/.venv/lib/python*/site-packages/litellm/proxy/proxy_server.py ||
  die "this LiteLLM version runs no startup hooks, which gateway/hide_internals.py needs"
# 第二個 hook 把呼叫端位址寫進每筆用量紀錄：見 gateway/record_caller.py
# 第三個讓所有公開路由回相同的錯誤，並拿掉 /v1/ocr：見 gateway/api_contract.py。
# 它回應的是前兩者處理後的內容。它和各服務共用 lib/aigw/errors.py。
# 第四個讓能呼叫 API 的金鑰都能使用文件 API：見 gateway/documents_access.py。
# 最後一個轉送分段續傳：見 gateway/uploads_route.py。
export PYTHONPATH="$ROOT/gateway:$ROOT/lib"
export LITELLM_WORKER_STARTUP_HOOKS=hide_internals:install,record_caller:install,api_contract:install,documents_access:install,uploads_in_memory:install,uploads_route:install
# API 參考與 OpenAPI schema 不需登入，所以除非要求否則保持關閉
[ "${API_DOCS:-}" = true ] || export NO_DOCS=True NO_OPENAPI=True

# 有 TRUST_LOCAL_PROXY 時，本機的 cloudflared 或 caddy 轉送到閘道：此時它就是對端，所以信任它轉送的
# 用戶端位址與協定。
# 刻意不設定 PROXY_BASE_URL：它會把經 SSH 通道進行的登入送到公開位址。
# 單憑轉送的協定，就已讓 TLS 後方的 cookie 標為 Secure。

# 有些設定只能寫在設定檔。調整後的副本寫到 var/，讓受版本控制的檔案
# 保持原狀。
#   KEY_*              新金鑰的上限；沒有時，LiteLLM 就拿不到
#   DISABLE_ENV_LOGIN  個人帳號建立後停用共用的管理帳號
#   TRUST_LOCAL_PROXY  見上文
config=var/gateway.yaml
mkdir -p var
awk -v nologin="${DISABLE_ENV_LOGIN:-}" -v proxied="${TRUST_LOCAL_PROXY:-}" \
  -v parallel="$KEY_MAX_PARALLEL_REQUESTS" -v rpm="$KEY_RPM_LIMIT" '
  proxied == "true" && /^  trusted_proxy_ranges:/ { print "  trusted_proxy_ranges: [\"127.0.0.1/32\"]"; next }
  $2 == "KEY_MAX_PARALLEL_REQUESTS" { if (parallel + 0) print "    max_parallel_requests: " parallel + 0; next }
  $2 == "KEY_RPM_LIMIT" { if (rpm + 0) print "    rpm_limit: " rpm + 0; next }
  { print }
  nologin == "true" && /^general_settings:$/ { print "  disable_env_credential_login: true" }
' gateway/config.yaml >"$config"
[ "${DISABLE_ENV_LOGIN:-}" != true ] || grep -q '^  disable_env_credential_login: true$' "$config" ||
  die "could not add disable_env_credential_login"
[ "${TRUST_LOCAL_PROXY:-}" != true ] || grep -q '^  trusted_proxy_ranges: \["127.0.0.1/32"\]$' "$config" ||
  die "could not set trusted_proxy_ranges"
! grep -q ': KEY_' "$config" || die "could not set the limits of a new key"

exec gateway/.venv/bin/litellm --config "$config" --host "$GATEWAY_HOST" --port "$GATEWAY_PORT" \
  --num_workers "$GATEWAY_WORKERS"
