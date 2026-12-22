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
export GATEWAY_MAX_REQUESTS="${GATEWAY_MAX_REQUESTS:-64}"  # read by gateway/config.yaml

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

# A proxy on this machine (the bundled Caddy, or cloudflared) may forward to the gateway: it is then the
# peer, so trust the client address and protocol it forwards. PROXY_HOSTNAME implies it.
[ -z "${PROXY_HOSTNAME:-}" ] || TRUST_LOCAL_PROXY=true
# PROXY_BASE_URL is deliberately not set: it would send a login made over an SSH tunnel to the public
# address. The forwarded protocol alone already marks cookies Secure behind TLS.

# Two settings can only be given in the config file. Write an adjusted copy to var/ so that the
# version controlled file stays untouched.
#   DISABLE_ENV_LOGIN  retires the shared admin account once personal ones exist
#   TRUST_LOCAL_PROXY  see above
config=gateway/config.yaml
if [ "${DISABLE_ENV_LOGIN:-}" = true ] || [ "${TRUST_LOCAL_PROXY:-}" = true ]; then
  mkdir -p var
  awk -v nologin="${DISABLE_ENV_LOGIN:-}" -v proxied="${TRUST_LOCAL_PROXY:-}" '
    proxied == "true" && /^  trusted_proxy_ranges:/ { print "  trusted_proxy_ranges: [\"127.0.0.1/32\"]"; next }
    { print }
    nologin == "true" && /^general_settings:$/ { print "  disable_env_credential_login: true" }
  ' "$config" >var/gateway.yaml
  config=var/gateway.yaml
  [ "${DISABLE_ENV_LOGIN:-}" != true ] || grep -q '^  disable_env_credential_login: true$' "$config" ||
    die "could not add disable_env_credential_login"
  [ "${TRUST_LOCAL_PROXY:-}" != true ] || grep -q '^  trusted_proxy_ranges: \["127.0.0.1/32"\]$' "$config" ||
    die "could not set trusted_proxy_ranges"
fi

exec gateway/.venv/bin/litellm --config "$config" --host "${GATEWAY_HOST:-127.0.0.1}" --port 4000 \
  --num_workers "${GATEWAY_WORKERS:-1}"
