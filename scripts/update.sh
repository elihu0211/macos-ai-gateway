#!/bin/bash
# Deploy with git as the source of truth: pull a commit whose CI passed, back up, apply, check, and
# roll back on failure. Run by a person on the server.
source "$(dirname "$0")/env.sh"

# Only a commit whose `ci` job passed on GitHub Actions is deployed (.github/workflows/ci.yml).
# The repository is public, so asking needs no token. REQUIRE_CI=false skips the question.
verified() { # <commit>
  [ "$REQUIRE_CI" = true ] || return 0
  local remote url slug runs
  remote="$(git config "branch.$(git symbolic-ref --short HEAD).remote")"
  url="$(git config "remote.$remote.url")"
  case "$url" in
  https://github.com/* | git@github.com:* | ssh://git@github.com/*) ;;
  *) die "$remote is not on GitHub, so its CI result cannot be checked; REQUIRE_CI=false in settings.env skips the check" ;;
  esac
  slug="${url#*github.com[:/]}"
  slug="${slug%.git}"
  # app 15368 is GitHub Actions: a check of the same name from another app does not count
  runs="$(curl -sf -m 20 -H 'Accept: application/vnd.github+json' \
    "https://api.github.com/repos/$slug/commits/$1/check-runs?check_name=ci&app_id=15368&filter=latest")" ||
    die "cannot read the CI result of ${1:0:7} from GitHub; try again later"
  printf '%s' "$runs" | python3 -c '
import json, sys
results = [run["conclusion"] for run in json.load(sys.stdin)["check_runs"]]
sys.exit(0 if results and all(result == "success" for result in results) else 1)' ||
    die "CI has not passed for ${1:0:7} (still running, failed or never ran): https://github.com/$slug/commits"
}

apply() {
  "$ROOT/scripts/setup.sh" && "$ROOT/scripts/service.sh" install && "$ROOT/scripts/healthcheck.sh"
}

# wrapped in a function: bash reads it whole before running, so pulling a new version of this file is safe
main() {
  cd "$ROOT"
  [ -z "$(git status --porcelain)" ] ||
    die "the checkout has local changes. Put machine settings in settings.env and commit everything else"
  # first of all: REQUIRE_CI is read below, and install would refuse a bad setting only after the update was applied
  check_settings
  local old new
  old="$(git rev-parse HEAD)"
  git fetch --quiet
  new="$(git rev-parse '@{upstream}')"
  if [ "$old" = "$new" ]; then
    echo "already up to date (${old:0:7})"
    return
  fi
  git merge-base --is-ancestor "$old" "$new" || die "local and remote histories diverged; resolve by hand"
  verified "$new"

  echo "applying:"
  git --no-pager log --oneline "$old..$new"
  "$ROOT/scripts/backup.sh"
  git merge --ff-only --quiet "$new"
  if apply; then
    echo "updated to ${new:0:7}"
    return
  fi
  echo "apply failed, rolling back to ${old:0:7}" >&2
  git reset --quiet --keep "$old"
  apply || die "still unhealthy after rolling back, see $LOG_DIR"
  die "rolled back to ${old:0:7}. If the new version migrated tables, restore the backup made above"
}

main "$@"
exit
