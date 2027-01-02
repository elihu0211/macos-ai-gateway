#!/bin/bash
# 啟動 Bifrost（Go）＋Caddy 邊緣分流閘道。由 launchd 或前景終端執行。
exec "$(dirname "$0")/bifrost/run.sh" "$@"
