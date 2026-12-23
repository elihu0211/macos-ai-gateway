#!/bin/bash
# launchd services: one per model service, the gateway, the daily backup and, when asked for, WireGuard.
# Usage: scripts/service.sh install | uninstall [--documents] | restart | status
#   --documents also deletes the uploads and results of the documents API, which nothing expires any more
source "$(dirname "$0")/env.sh"

AGENT_DIR="${AGENT_DIR:-$HOME/Library/LaunchAgents}"
PREFIX=local.macos-ai-gateway
DOMAIN="gui/$(id -u)"

long_running="$(services) gateway"
# last, because it waits for the gateway: see scripts/wireguard.sh
[ "$WIREGUARD" != true ] || long_running="$long_running wireguard"
# the daily jobs; the update to the newest signed release only when settings.env asks for it
scheduled=backup
[ "$AUTO_UPDATE" != true ] || scheduled="backup update"

plist() { echo "$AGENT_DIR/$PREFIX.$1.plist"; }
installed() {
  local file
  for file in "$AGENT_DIR/$PREFIX".*.plist; do
    [ -f "$file" ] && basename "$file" .plist | sed "s/^$PREFIX\.//"
  done
}

write_plist() {
  local name="$1" script extra arguments="" hour=""
  case "$name" in
  backup) script=scripts/backup.sh hour=3 ;;
  update) script=scripts/update.sh hour=4 arguments="<string>--release</string>" ;;
  gateway) script=gateway/run.sh ;;
  wireguard) script=scripts/wireguard.sh ;;
  *) script="services/$name/run.sh" ;;
  esac
  if [ -n "$hour" ]; then
    extra="<key>StartCalendarInterval</key><dict><key>Hour</key><integer>$hour</integer><key>Minute</key><integer>30</integer></dict>"
  else
    # Interactive: without it launchd throttles the CPU and I/O of a job. The default limit of
    # 256 open files is too low for a server.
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
    <key>PGPORT</key><string>$PGPORT</string>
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
  # bootout is asynchronous; wait until it is gone before bootstrapping again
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

# by name, not the whole folder: DOCUMENTS_DIR is a setting and may point at a folder with other things in it
remove_documents() {
  rm -rf -- "$DOCUMENTS_DIR/files" "$DOCUMENTS_DIR/incoming" "$DOCUMENTS_DIR"/documents.db{,-wal,-shm} \
    "$DOCUMENTS_DIR"/record-key{,.pub}
  rmdir -- "$DOCUMENTS_DIR" 2>/dev/null || true
}

case "${1:-}" in
install)
  case "$ROOT/" in
  "$HOME/Documents/"* | "$HOME/Desktop/"* | "$HOME/Downloads/"*)
    die "launchd cannot read Documents, Desktop or Downloads (macOS privacy protection); move the project, for example to ~/macos-ai-gateway"
    ;;
  esac
  [ -x "$ROOT/gateway/.venv/bin/litellm" ] || die "not installed, run scripts/setup.sh first"
  check_settings
  keep=""
  # update.sh holds the lock and says so; the one of the version before does not, and is known by its name
  case "$(ps -o command= -p "$PPID")" in
  *update.sh | *"update.sh --release") UPDATE_RUNNING=yes ;;
  esac
  if [ -z "${UPDATE_RUNNING:-}" ]; then
    take_lock
  elif running update; then
    # The update job came through here itself, and unloading it would kill the update halfway. It stays loaded
    # as it is; a changed definition counts from the next install or login.
    keep=update
  fi
  mkdir -p "$AGENT_DIR" "$LOG_DIR"
  # start from nothing, so that a removed service leaves no job behind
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
  # the update job first: one that is under way would install the others again
  [ ! -f "$(plist update)" ] || unload update
  remove_all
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
  # launchd would start a service that refuses its settings again and again
  check_settings
  take_lock
  for name in $long_running; do launchctl kickstart -k "$DOMAIN/$PREFIX.$name"; done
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
  die "usage: scripts/service.sh install | uninstall [--documents] | restart | status"
  ;;
esac
