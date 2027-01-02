#!/bin/bash
# 啟動原生 Go 閘道（var/gateway-native）。單一程序、零中間層、零第三方相依。
source "$(dirname "$0")/../scripts/env.sh"
cd "$ROOT"

BIN="$ROOT/var/gateway-native"
[ -x "$BIN" ] || die "var/gateway-native not built, run scripts/build-native.sh first"
check_settings

LITELLM_MASTER_KEY="$(kc_get LITELLM_MASTER_KEY)"
OCR_PORT="$(port_of ocr)"
REDACT_PORT="$(port_of redact)"
MLX_OCR_PORT="$(port_of mlx-ocr)"
OCR_REQUEST_TIMEOUT=$((OCR_JOB_TIMEOUT > 600 ? OCR_JOB_TIMEOUT : 600))
REDACT_REQUEST_TIMEOUT=$((REDACT_JOB_TIMEOUT > 900 ? REDACT_JOB_TIMEOUT : 900))
MLX_OCR_REQUEST_TIMEOUT=$((MLX_OCR_JOB_TIMEOUT > 600 ? MLX_OCR_JOB_TIMEOUT : 600))

export LITELLM_MASTER_KEY GATEWAY_HOST GATEWAY_PORT BIFROST_KEYS_FILE
export OCR_PORT REDACT_PORT MLX_OCR_PORT
export OCR_REQUEST_TIMEOUT REDACT_REQUEST_TIMEOUT MLX_OCR_REQUEST_TIMEOUT

exec "$BIN"
