#!/bin/bash
# LiteLLM Proxy 與 Admin UI。settings.env 設 GATEWAY_HOST=0.0.0.0 才會開給區網。
source "$(dirname "$0")/env.sh"
cd "$ROOT"
[ -x gateway/.venv/bin/litellm ] || die "尚未安裝，先執行 scripts/setup.sh"

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
LITELLM_SALT_KEY="$(kc_get LITELLM_SALT_KEY)"
DATABASE_URL="$(kc_get LITELLM_DATABASE_URL)"
UI_PASSWORD="$(kc_get LITELLM_UI_PASSWORD)"
export LITELLM_MASTER_KEY LITELLM_SALT_KEY DATABASE_URL UI_PASSWORD
export UI_USERNAME="${UI_USERNAME:-admin}"

# PRODUCTION 會停用 load_dotenv，不讀目錄裡的 .env
export LITELLM_MODE=PRODUCTION
export LITELLM_LOG="${LITELLM_LOG:-WARNING}"
# 不向外抓價目表、公告與範本，也不送使用統計
export LITELLM_LOCAL_MODEL_COST_MAP=True
export LITELLM_LOCAL_BLOG_POSTS=True
export LITELLM_LOCAL_WHATS_NEW=True
export LITELLM_LOCAL_POLICY_TEMPLATES=true
export LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=True
export LITELLM_LOCAL_AUTOROUTER_PRESETS=True
export LITELLM_TELEMETRY_DISABLED=true

exec litellm --config litellm_config.yaml --host "${GATEWAY_HOST:-127.0.0.1}" --port 4000
