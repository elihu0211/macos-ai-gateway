#!/bin/bash
# 經 WireGuard 呼叫。wireproxy 從本機連到 wireproxy.conf 中的 peer，它們送到 VPN 上閘道連接埠的內容轉給閘道，閘道仍只監
# 聽 loopback。它在 user space 執行：不需網路介面，也不需系統管理員權限。設定方式：docs/zh-TW/deploy-server.md，步驟 10。
# 用法：scripts/wireguard.sh [--check]    --check 只讀取設定
source "$(dirname "$0")/env.sh"

case "${1:-}" in
"" | --check) ;;
*) die "usage: scripts/wireguard.sh [--check]" ;;
esac

config="$(dirname "$SETTINGS_FILE")/wireproxy.conf"
[ -f "$config" ] || die "no $config; copy deploy/wireproxy.example.conf there and fill it in"
command -v wireproxy >/dev/null || die "wireproxy not found, see docs/zh-TW/deploy-server.md, step 10"
grep -qE '^[[:space:]]*PrivateKey[[:space:]]*=[[:space:]]*[$]WIREGUARD_PRIVATE_KEY[[:space:]]*$' "$config" ||
  die "write PrivateKey = \$WIREGUARD_PRIVATE_KEY in $config; the key itself belongs in the Keychain"
WIREGUARD_PRIVATE_KEY="$(kc_get WIREGUARD_PRIVATE_KEY)" ||
  die "cannot read $(kc_name WIREGUARD_PRIVATE_KEY) from the Keychain: it is not there, or the Keychain is locked"
# wireproxy 會把無法使用的金鑰寫進它的日誌
[[ "$WIREGUARD_PRIVATE_KEY" =~ ^[A-Za-z0-9+/]{43}=$ ]] ||
  die "$(kc_name WIREGUARD_PRIVATE_KEY) in the Keychain is not a WireGuard key"
export WIREGUARD_PRIVATE_KEY

[ "${1:-}" != --check ] || exec wireproxy -n -c "$config"

# 閘道連接埠沒有東西監聽時，wireproxy 1.1.3 會讓呼叫一直開著沒有回應。因此它在閘道之後啟動，service.sh 重啟閘道後也一併
# 重啟它。
until curl -s -m 5 -o /dev/null "$GATEWAY_URL/health/liveliness"; do sleep 2; done
# 它執行 wireproxy，tunnel 失效時隨之結束：launchd 會再啟動本腳本。
if [ -x "$ROOT/services/ocr/.venv/bin/python" ]; then
  exec "$ROOT/services/ocr/.venv/bin/python" "$ROOT/scripts/wireguard_watch.py" "$config"
fi
exec python3 "$ROOT/scripts/wireguard_watch.py" "$config"
