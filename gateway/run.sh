#!/bin/bash
# LiteLLM Proxy and Admin UI. Listens on loopback; publish it with Caddy or Cloudflare Tunnel.
source "$(dirname "$0")/../scripts/env.sh"
cd "$ROOT"
[ -x gateway/.venv/bin/litellm ] || die "not installed, run scripts/setup.sh first"

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
LITELLM_SALT_KEY="$(kc_get LITELLM_SALT_KEY)"
DATABASE_URL="$(kc_get LITELLM_DATABASE_URL)"
UI_PASSWORD="$(kc_get LITELLM_UI_PASSWORD)"
export LITELLM_MASTER_KEY LITELLM_SALT_KEY DATABASE_URL UI_PASSWORD
export UI_USERNAME="${UI_USERNAME:-admin}"

# PRODUCTION stops load_dotenv from reading a stray .env
export LITELLM_MODE=PRODUCTION
export LITELLM_LOG="${LITELLM_LOG:-WARNING}"
# no outbound fetches of price lists, announcements or templates, and no telemetry
export LITELLM_LOCAL_MODEL_COST_MAP=True
export LITELLM_LOCAL_BLOG_POSTS=True
export LITELLM_LOCAL_WHATS_NEW=True
export LITELLM_LOCAL_POLICY_TEMPLATES=true
export LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS=True
export LITELLM_LOCAL_AUTOROUTER_PRESETS=True
export LITELLM_TELEMETRY_DISABLED=true
# the API reference and OpenAPI schema need no login, so they stay off unless asked for
[ "${API_DOCS:-}" = true ] || export NO_DOCS=True NO_OPENAPI=True

# PUBLIC_URL is the https:// address callers use when something on this machine publishes the gateway
# (Cloudflare Tunnel, or the bundled Caddy, which fills it in from PROXY_HOSTNAME).
if [ -z "${PUBLIC_URL:-}" ] && [ -n "${PROXY_HOSTNAME:-}" ]; then
  port="${PROXY_PORT:-443}"
  [ "$port" = 443 ] && port="" || port=":$port"
  PUBLIC_URL="https://$PROXY_HOSTNAME$port"
fi
# tells LiteLLM the public origin is HTTPS, so its session cookies are marked Secure
[ -z "${PUBLIC_URL:-}" ] || export PROXY_BASE_URL="$PUBLIC_URL"

# Two settings can only be given in the config file. Write an adjusted copy to var/ so that the
# version controlled file stays untouched.
#   DISABLE_ENV_LOGIN  retires the shared admin account once personal ones exist
#   PUBLIC_URL         a local proxy is now the peer, so trust the client address it forwards
config=gateway/config.yaml
if [ "${DISABLE_ENV_LOGIN:-}" = true ] || [ -n "${PUBLIC_URL:-}" ]; then
  mkdir -p var
  awk -v nologin="${DISABLE_ENV_LOGIN:-}" -v proxied="${PUBLIC_URL:-}" '
    proxied != "" && /^  trusted_proxy_ranges:/ { print "  trusted_proxy_ranges: [\"127.0.0.1/32\"]"; next }
    { print }
    nologin == "true" && /^general_settings:$/ { print "  disable_env_credential_login: true" }
  ' "$config" >var/gateway.yaml
  config=var/gateway.yaml
  [ "${DISABLE_ENV_LOGIN:-}" != true ] || grep -q '^  disable_env_credential_login: true$' "$config" ||
    die "could not add disable_env_credential_login"
  [ -z "${PUBLIC_URL:-}" ] || grep -q '^  trusted_proxy_ranges: \["127.0.0.1/32"\]$' "$config" ||
    die "could not set trusted_proxy_ranges"
fi

exec gateway/.venv/bin/litellm --config "$config" --host "${GATEWAY_HOST:-127.0.0.1}" --port 4000 \
  --num_workers "${GATEWAY_WORKERS:-1}"
