#!/bin/bash
# launchd 常駐服務：worker、gateway、每日備份。
# 用法：scripts/service.sh install | uninstall | restart | status
source "$(dirname "$0")/env.sh"

AGENT_DIR="${AGENT_DIR:-$HOME/Library/LaunchAgents}"
PREFIX=local.macos-ocr-gateway
NAMES=(worker gateway backup)
DOMAIN="gui/$(id -u)"

plist() { echo "$AGENT_DIR/$PREFIX.$1.plist"; }

write_plist() {
  local name="$1" script schedule
  if [ "$name" = backup ]; then
    script=backup.sh
    schedule="<key>StartCalendarInterval</key><dict><key>Hour</key><integer>3</integer><key>Minute</key><integer>30</integer></dict>"
  else
    script="run-$name.sh"
    schedule="<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>"
  fi
  cat >"$(plist "$name")" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$ROOT/scripts/$script</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PGPORT</key><string>$PGPORT</string>
    <key>LOG_DIR</key><string>$LOG_DIR</string>
    <key>BACKUP_DIR</key><string>$BACKUP_DIR</string>
    <key>KEYCHAIN_PREFIX</key><string>${KEYCHAIN_PREFIX:-}</string>
    <key>GATEWAY_HOST</key><string>${GATEWAY_HOST:-127.0.0.1}</string>
  </dict>
  $schedule
  <key>StandardOutPath</key><string>$LOG_DIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/$name.log</string>
</dict>
</plist>
XML
  plutil -lint -s "$(plist "$name")"
}

unload() {
  launchctl bootout "$DOMAIN/$PREFIX.$1" 2>/dev/null || return 0
  # bootout 是非同步的，等它真的卸載才能再 bootstrap
  while launchctl print "$DOMAIN/$PREFIX.$1" >/dev/null 2>&1; do sleep 1; done
}

case "${1:-}" in
install)
  case "$ROOT/" in
  "$HOME/Documents/"* | "$HOME/Desktop/"* | "$HOME/Downloads/"*)
    die "launchd 服務讀不到 Documents、Desktop、Downloads（macOS 隱私保護），請把專案移到別處，例如 ~/macos-ocr-gateway"
    ;;
  esac
  [ -x "$ROOT/gateway/.venv/bin/litellm" ] || die "尚未安裝，先執行 scripts/setup.sh"
  mkdir -p "$AGENT_DIR" "$LOG_DIR"
  for name in "${NAMES[@]}"; do
    unload "$name"
    write_plist "$name"
    launchctl bootstrap "$DOMAIN" "$(plist "$name")"
  done
  echo "已安裝。用 scripts/service.sh status 確認，日誌在 $LOG_DIR"
  ;;
uninstall)
  for name in "${NAMES[@]}"; do
    unload "$name"
    rm -f "$(plist "$name")"
  done
  echo "已移除服務；資料庫、金鑰與備份保留"
  ;;
restart)
  for name in worker gateway; do launchctl kickstart -k "$DOMAIN/$PREFIX.$name"; done
  ;;
status)
  for name in "${NAMES[@]}"; do
    printf '%-8s ' "$name"
    if ! info="$(launchctl print "$DOMAIN/$PREFIX.$name" 2>/dev/null)"; then
      echo "未安裝"
      continue
    fi
    awk -F'= ' '/^\tstate =/{s=$2} /^\tpid =/{p=$2} /^\tlast exit code =/{e=$2} END{print s, (p ? "pid " p : ""), (e ? "last exit " e : "")}' <<<"$info"
  done
  printf 'readiness: '
  curl -s -m 5 http://127.0.0.1:4000/health/readiness || printf '沒有回應'
  echo
  ;;
*)
  die "用法：scripts/service.sh install | uninstall | restart | status"
  ;;
esac
