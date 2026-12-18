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

# 建好個人管理員帳號後，在 settings.env 設 DISABLE_ENV_LOGIN=true 停用共用的 admin。
# LiteLLM 只從設定檔讀這個開關，所以產生一份到 var/，版控裡的設定檔維持不動。
config=litellm_config.yaml
if [ "${DISABLE_ENV_LOGIN:-}" = true ]; then
  mkdir -p var
  awk '{print} /^general_settings:$/ {print "  disable_env_credential_login: true"}' "$config" >var/litellm_config.yaml
  config=var/litellm_config.yaml
  grep -q '^  disable_env_credential_login: true$' "$config" || die "無法加入 disable_env_credential_login"
fi

exec litellm --config "$config" --host "${GATEWAY_HOST:-127.0.0.1}" --port 4000
