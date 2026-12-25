#!/bin/bash
# LiteLLM Proxy and Admin UI. Listens on loopback; other machines come in through Cloudflare Tunnel or WireGuard.
source "$(dirname "$0")/../scripts/env.sh"
cd "$ROOT"
[ -x gateway/.venv/bin/litellm ] || die "not installed, run scripts/setup.sh first"
check_settings

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
LITELLM_SALT_KEY="$(kc_get LITELLM_SALT_KEY)"
DATABASE_URL="$(kc_get LITELLM_DATABASE_URL)"
UI_PASSWORD="$(kc_get LITELLM_UI_PASSWORD)"
export LITELLM_MASTER_KEY LITELLM_SALT_KEY DATABASE_URL UI_PASSWORD
export UI_USERNAME

# what gateway/config.yaml reads
export GATEWAY_MAX_REQUESTS
OCR_API_BASE="http://127.0.0.1:$(port_of ocr)/v1"
REDACT_API_BASE="http://127.0.0.1:$(port_of redact)/v1"
MLX_OCR_API_BASE="http://127.0.0.1:$(port_of mlx-ocr)/v1"
OCR_DOCUMENTS_URL="$OCR_API_BASE/documents"
# a caller is kept waiting at least as long as the service lets a job run
OCR_REQUEST_TIMEOUT=$((OCR_JOB_TIMEOUT > 600 ? OCR_JOB_TIMEOUT : 600))
REDACT_REQUEST_TIMEOUT=$((REDACT_JOB_TIMEOUT > 900 ? REDACT_JOB_TIMEOUT : 900))
MLX_OCR_REQUEST_TIMEOUT=$((MLX_OCR_JOB_TIMEOUT > 600 ? MLX_OCR_JOB_TIMEOUT : 600))
export OCR_API_BASE REDACT_API_BASE MLX_OCR_API_BASE OCR_DOCUMENTS_URL
export OCR_REQUEST_TIMEOUT REDACT_REQUEST_TIMEOUT MLX_OCR_REQUEST_TIMEOUT

# PRODUCTION stops load_dotenv from reading a stray .env
export LITELLM_MODE=PRODUCTION
export LITELLM_LOG
# settings.env exports every name in it, and `true` here would beat store_prompts_in_spend_logs in
# gateway/config.yaml. The other variable that records content is LITELLM_LOG=DEBUG: check_settings refuses it.
export STORE_PROMPTS_IN_SPEND_LOGS=false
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

# With TRUST_LOCAL_PROXY, cloudflared on this machine forwards to the gateway: it is then the peer, so the
# client address and protocol it forwards are trusted.
# PROXY_BASE_URL is deliberately not set: it would send a login made over an SSH tunnel to the public
# address. The forwarded protocol alone already marks cookies Secure behind TLS.

# Some settings can only be given in the config file. Write an adjusted copy to var/ so that the
# version controlled file stays untouched.
#   KEY_*              the limits of a new key; without one, LiteLLM gets none
#   DISABLE_ENV_LOGIN  retires the shared admin account once personal ones exist
#   TRUST_LOCAL_PROXY  see above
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
