#!/bin/bash
# 等到閘道與每個服務都回應，然後每個引擎各執行一次真實辨識。
# health 端點只能證明程序有回應；smoke test 才能證明它還能做事。
# 用法：scripts/healthcheck.sh    HEALTH_TRIES 限制等待次數（每次間隔 2 秒，預設 90）
source "$(dirname "$0")/env.sh"
source "$ROOT/config/jobs.env"

services_up() {
  local name
  for name in $(services); do
    curl -sf -m 5 "http://127.0.0.1:$(port_of "$name")/health" >/dev/null || return 1
  done
}

smoke() {
  local name
  for name in $(services); do
    [ -f "$ROOT/services/$name/smoke.py" ] || continue
    "$ROOT/services/$name/.venv/bin/python" "$ROOT/services/$name/smoke.py" "$(port_of "$name")" || return 1
  done
}

# PostgreSQL 是否讓本機程式免密碼進入？Homebrew 的預設是如此，於是本機任何帳號都能讀寫資料庫，Keychain 裡放什麼都一樣。
# 這裡用另一個帳號會走的方式詢問：經 TCP 以超級使用者與閘道身分，經 socket 以閘道身分（該處 `peer` 只放行同名擁有者）。
database_takes_anyone() {
  local target
  for target in "-h 127.0.0.1 -U ${USER:-$(id -un)} -d postgres" "-h 127.0.0.1 -U litellm -d litellm" "-U litellm -d litellm"; do
    # shellcheck disable=SC2086 # the words are separate arguments
    env -u PGPASSWORD PGPASSFILE=/dev/null PGCONNECT_TIMEOUT=3 psql -w $target -Atqc "select 1" >/dev/null 2>&1 && return 0
  done
  return 1
}

# 只有 Mac 擁有者能設定的事。是建議，不算失敗：更新不可因此回復舊版。
advise() {
  fdesetup isactive >/dev/null 2>&1 ||
    echo "warning: FileVault is off, so whoever has this Mac can read the documents and the database" >&2
  [ ! -d "$DOCUMENTS_DIR" ] || no_backup "$DOCUMENTS_DIR" ||
    echo "warning: Time Machine keeps copies of deleted documents; run: tmutil addexclusion \"$DOCUMENTS_DIR\"" >&2
  [ "$(pmset -g | awk '$1 == "sleep" { print $2 }')" = 0 ] ||
    echo "warning: this Mac may sleep, which stops the services and can write memory to the disk (docs/zh-TW/deploy-server.md, step 1)" >&2
  # 賣方登記名過期或一直抓不到：讀單據照常，只是沒有登記名或是舊的
  if [ -n "$(find "$ROOT/var/registry.db" -mtime +"$REGISTRY_STALE_DAYS" 2>/dev/null)" ] ||
    { [ -e "$ROOT/var/registry.failed" ] && [ ! -e "$ROOT/var/registry.db" ]; }; then
    echo "warning: the seller registry is missing or older than $REGISTRY_STALE_DAYS days; see $LOG_DIR/registry.log" >&2
  fi
  [ "${GATEWAY_ENGINE:-litellm}" = "bifrost" ] || ! database_takes_anyone ||
    echo "warning: PostgreSQL takes connections without a password, so any account on this Mac can read and change the database (docs/zh-TW/deploy-server.md, step 4)" >&2
}

for _ in $(seq "${HEALTH_TRIES:-90}"); do
  if curl -sf -m 5 "$GATEWAY_URL/health/readiness" >/dev/null && services_up; then
    smoke || die "a smoke test failed, see $LOG_DIR"
    advise
    echo "healthy"
    exit 0
  fi
  sleep 2
done
die "the gateway or a service did not answer, see $LOG_DIR"
