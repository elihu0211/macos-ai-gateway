#!/bin/bash
# 啟動 Bifrost（Go）閘道＋Caddy 邊緣分流。由 gateway/run.sh 在 GATEWAY_ENGINE=bifrost 時轉交執行。
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

BIN="$ROOT/var/bifrost-http"
[ -x "$BIN" ] || die "bifrost-http not installed, run gateway/bifrost/fetch.sh first"
command -v caddy >/dev/null || die "caddy not found (brew install caddy)"
check_settings

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
export LITELLM_MASTER_KEY

OCR_PORT="$(port_of ocr)"
REDACT_PORT="$(port_of redact)"
MLX_OCR_PORT="$(port_of mlx-ocr)"
OCR_REQUEST_TIMEOUT=$((OCR_JOB_TIMEOUT > 600 ? OCR_JOB_TIMEOUT : 600))
REDACT_REQUEST_TIMEOUT=$((REDACT_JOB_TIMEOUT > 900 ? REDACT_JOB_TIMEOUT : 900))
MLX_OCR_REQUEST_TIMEOUT=$((MLX_OCR_JOB_TIMEOUT > 600 ? MLX_OCR_JOB_TIMEOUT : 600))
export OCR_PORT REDACT_PORT MLX_OCR_PORT
export OCR_REQUEST_TIMEOUT REDACT_REQUEST_TIMEOUT MLX_OCR_REQUEST_TIMEOUT
export GATEWAY_HOST GATEWAY_PORT BIFROST_INTERNAL_PORT BIFROST_KEYS_FILE

APP_DIR="$ROOT/var/bifrost"
mkdir -p "$APP_DIR"
umask 077
python3 "$ROOT/gateway/bifrost/render.py" "$APP_DIR"

bifrost_pid=""
cleanup() {
  if [ -n "$bifrost_pid" ] && kill -0 "$bifrost_pid" 2>/dev/null; then
    kill "$bifrost_pid" 2>/dev/null || true
    wait "$bifrost_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

"$BIN" -app-dir "$APP_DIR" -host 127.0.0.1 -port "$BIFROST_INTERNAL_PORT" -log-level warn &
bifrost_pid=$!

for _ in $(seq 150); do
  kill -0 "$bifrost_pid" 2>/dev/null || die "bifrost-http exited during startup"
  if curl -sf -m 1 "http://127.0.0.1:${BIFROST_INTERNAL_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.2
done
curl -sf -m 2 "http://127.0.0.1:${BIFROST_INTERNAL_PORT}/health" >/dev/null 2>&1 ||
  die "bifrost-http did not become healthy on 127.0.0.1:${BIFROST_INTERNAL_PORT}"

caddy run --config "$APP_DIR/Caddyfile" --adapter caddyfile
