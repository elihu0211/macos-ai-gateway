#!/bin/bash
# launchd 服務：每個模型服務一個、閘道、每日備份與賣方登記名更新，以及在要求時的 WireGuard 與內部 HTTPS 入口。
# 用法：scripts/service.sh install | uninstall [--documents] | restart | status
#   --documents 同時刪除 documents API 的上傳檔與結果，之後不再有東西讓它們到期
source "$(dirname "$0")/env.sh"
source "$ROOT/config/jobs.env" # 定時工作的時間

AGENT_DIR="${AGENT_DIR:-$HOME/Library/LaunchAgents}"
PREFIX=local.macos-ai-gateway
DOMAIN="gui/$(id -u)"

long_running="$(services) gateway"
[ -z "${LAN_ADDRESS:-}" ] || long_running="$long_running lan"
# 放最後，因為它要等閘道：見 scripts/wireguard.sh
[ "$WIREGUARD" != true ] || long_running="$long_running wireguard"
# 每日 job；只有 settings.env 要求時才更新到最新的已簽章版本
scheduled="backup registry"
[ "$AUTO_UPDATE" != true ] || scheduled="$scheduled update"

plist() { echo "$AGENT_DIR/$PREFIX.$1.plist"; }
installed() {
  local file
  for file in "$AGENT_DIR/$PREFIX".*.plist; do
    [ -f "$file" ] && basename "$file" .plist | sed "s/^$PREFIX\.//"
  done
}

write_plist() {
  local name="$1" script extra arguments="" at=""
  case "$name" in
  backup) script=scripts/backup.sh at=$BACKUP_AT ;;
  registry) script=scripts/registry.sh at=$REGISTRY_AT ;;
  update) script=scripts/update.sh at=$UPDATE_AT arguments="<string>--release</string>" ;;
  gateway) script=gateway/run.sh ;;
  wireguard) script=scripts/wireguard.sh ;;
  lan) script=scripts/lan.sh ;;
  *) script="services/$name/run.sh" ;;
  esac
  if [ -n "$at" ]; then
    [[ "$at" =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || die "config/jobs.env: $name needs a time as HH:MM, not $at"
    extra="<key>StartCalendarInterval</key><dict><key>Hour</key><integer>$((10#${at%:*}))</integer><key>Minute</key><integer>$((10#${at#*:}))</integer></dict>"
    # 關機時錯過的那次，登入載入時補跑；來源沒變就不下載
    [ "$name" != registry ] || extra="<key>RunAtLoad</key><true/>$extra"
  else
    # Interactive：沒有它，launchd 會限制 job 的 CPU 與 I/O。預設 256 個開啟檔案的上限對伺服器太低。
    extra="<key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>SoftResourceLimits</key><dict><key>NumberOfFiles</key><integer>8192</integer></dict>"
  fi
  cat >"$(plist "$name")" <<XML
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$PREFIX.$name</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$ROOT/$script</string>$arguments</array>
  <key>EnvironmentVariables</key><dict>
    <key>LOG_DIR</key><string>$LOG_DIR</string>
    <key>BACKUP_DIR</key><string>$BACKUP_DIR</string>
    <key>KEYCHAIN_PREFIX</key><string>${KEYCHAIN_PREFIX:-}</string>
    <key>SETTINGS_FILE</key><string>$SETTINGS_FILE</string>
  </dict>
  $extra
  <key>StandardOutPath</key><string>$LOG_DIR/$name.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/$name.log</string>
</dict>
</plist>
XML
  plutil -lint -s "$(plist "$name")"
}

unload() {
  launchctl bootout "$DOMAIN/$PREFIX.$1" 2>/dev/null || return 0
  # bootout 是非同步的；等它消失後才能再次 bootstrap
  while launchctl print "$DOMAIN/$PREFIX.$1" >/dev/null 2>&1; do sleep 1; done
}

running() { [[ "$(launchctl print "$DOMAIN/$PREFIX.$1" 2>/dev/null)" == *$'\n\tpid = '* ]]; }

remove_all() { # [job to leave alone]
  local name
  for name in $(installed); do
    [ "$name" != "${1:-}" ] || continue
    unload "$name"
    rm -f "$(plist "$name")"
  done
}

# 依名稱刪，不刪整個資料夾：DOCUMENTS_DIR 是設定值，可能指向放有其他東西的資料夾
remove_documents() {
  eject_uploads
  rm -rf -- "$DOCUMENTS_DIR/uploads"
  rm -rf -- "$DOCUMENTS_DIR/files" "$DOCUMENTS_DIR/incoming" "$DOCUMENTS_DIR"/documents.db{,-wal,-shm} \
    "$DOCUMENTS_DIR"/record-key{,.pub} "$DOCUMENTS_DIR"/webhooks.json
  rmdir -- "$DOCUMENTS_DIR" 2>/dev/null || true
}

case "${1:-}" in
install)
  case "$ROOT/" in
  "$HOME/Documents/"* | "$HOME/Desktop/"* | "$HOME/Downloads/"*)
    die "launchd cannot read Documents, Desktop or Downloads (macOS privacy protection); move the project, for example to ~/macos-ai-gateway"
    ;;
  esac
  [ -x "$ROOT/var/gateway-native" ] || die "gateway-native not built, run scripts/setup.sh first"
  check_settings
  keep=""
  # 持有鎖的 update.sh 會表明身分；前一版的不會，只能依名稱辨認
  case "$(ps -o command= -p "$PPID")" in
  *update.sh | *"update.sh --release") UPDATE_RUNNING=yes ;;
  esac
  if [ -z "${UPDATE_RUNNING:-}" ]; then
    take_lock
  elif running update; then
    # 更新 job 自己走到了這裡，卸載它會在中途殺掉更新。它保持原樣載入；改動過的定義從下次安裝或登入起生效。
    keep=update
  fi
  mkdir -p "$AGENT_DIR" "$LOG_DIR"
  # 從零開始，讓被移除的服務不留下任何 job
  remove_all "$keep"
  for name in $long_running $scheduled; do
    write_plist "$name"
    [ "$name" = "$keep" ] || launchctl bootstrap "$DOMAIN" "$(plist "$name")"
  done
  echo "Installed. Check with scripts/service.sh status; logs are in $LOG_DIR"
  ;;
uninstall)
  case "${2:-}" in
  "" | --documents) ;;
  *) die "usage: scripts/service.sh uninstall [--documents]" ;;
  esac
  # 更新 job 先處理：正在進行中的更新會把其他 job 又裝回去
  [ ! -f "$(plist update)" ] || unload update
  remove_all
  eject_uploads || echo "warning: the memory disk of unfinished uploads is still mounted; a restart removes it" >&2
  echo "Services removed; the database, secrets and backups stay."
  if [ "${2:-}" = --documents ]; then
    remove_documents
    echo "Uploads, results, deletion records and their signing key in $DOCUMENTS_DIR deleted."
  elif [ -e "$DOCUMENTS_DIR/documents.db" ]; then
    echo "Uploads and results in $DOCUMENTS_DIR stay too, and nothing expires them while the service is off."
    echo "To delete them: scripts/service.sh uninstall --documents"
  fi
  ;;
restart)
  # launchd 會一再啟動一個拒絕自身設定的服務
  check_settings
  take_lock
  for name in $long_running; do launchctl kickstart -k "$DOMAIN/$PREFIX.$name"; done
  ;;
reload)
  pid="$(launchctl print "$DOMAIN/$PREFIX.gateway" 2>/dev/null | awk -F'= ' '/^\tpid =/{print $2}')"
  [ -n "$pid" ] || die "gateway is not running"
  kill -HUP "$pid"
  echo "sent SIGHUP to gateway (pid $pid); check $LOG_DIR/gateway.log"
  ;;
status)
  for name in $long_running $scheduled; do
    printf '%-9s ' "$name"
    if ! info="$(launchctl print "$DOMAIN/$PREFIX.$name" 2>/dev/null)"; then
      echo "not installed"
      continue
    fi
    awk -F'= ' '/^\tstate =/{s=$2} /^\tpid =/{p=$2} /^\tlast exit code =/{e=$2} END{print s, (p ? "pid " p : ""), (e ? "last exit " e : "")}' <<<"$info"
  done
  if [ "$AUTO_UPDATE" = true ]; then
    printf 'last automatic update: '
    cat "$ROOT/var/release-result" 2>/dev/null || echo "none yet"
  fi
  for name in $(services); do
    printf '%s health: ' "$name"
    curl -s -m 5 "http://127.0.0.1:$(port_of "$name")/health" || printf 'no answer'
    echo
  done
  printf 'gateway readiness: '
  curl -s -m 5 "$GATEWAY_URL/health/readiness" || printf 'no answer'
  echo
  ;;
*)
  die "usage: scripts/service.sh install | uninstall [--documents] | restart | reload | status"
  ;;
esac
