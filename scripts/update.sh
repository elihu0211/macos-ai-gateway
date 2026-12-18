#!/bin/bash
# 以 git 為唯一來源的部署：拉取、備份、套用、健康檢查，失敗退回原版本。在部署機上由人執行。
source "$(dirname "$0")/env.sh"

healthy() {
  for _ in $(seq "${HEALTH_TRIES:-90}"); do
    curl -sf -m 5 http://127.0.0.1:4000/health/readiness >/dev/null &&
      curl -sf -m 5 http://127.0.0.1:8001/health >/dev/null && return 0
    sleep 2
  done
  return 1
}

apply() {
  "$ROOT/scripts/setup.sh" && "$ROOT/scripts/service.sh" install && healthy
}

# 整段包在函式裡：bash 先讀完才執行，拉取時改到本檔也不受影響
main() {
  cd "$ROOT"
  [ -z "$(git status --porcelain)" ] ||
    die "工作目錄有本機變更。機器專屬設定放 settings.env，其他改動請提交到倉庫"
  local old new
  old="$(git rev-parse HEAD)"
  git fetch --quiet
  new="$(git rev-parse '@{upstream}')"
  if [ "$old" = "$new" ]; then
    echo "已是最新（${old:0:7}）"
    return
  fi
  git merge-base --is-ancestor "$old" "$new" || die "遠端歷史與本機分岔，請人工處理"

  echo "即將套用："
  git --no-pager log --oneline "$old..$new"
  "$ROOT/scripts/backup.sh"
  git merge --ff-only --quiet "$new"
  if apply; then
    echo "已更新到 ${new:0:7}"
    return
  fi
  echo "套用失敗，退回 ${old:0:7}" >&2
  git reset --quiet --keep "$old"
  apply || die "退回後仍不健康，查 $LOG_DIR"
  die "已退回 ${old:0:7}。若新版遷移過資料表，用剛才的備份還原"
}

main "$@"
exit
