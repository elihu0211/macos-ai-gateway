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
