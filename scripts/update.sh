#!/bin/bash
# Deploy with git as the source of truth: pull a commit whose CI passed, back up, apply, check, and
# roll back on failure.
# Usage: scripts/update.sh             the newest commit of the branch; run by a person on the server
#        scripts/update.sh --release   the newest version tag (v1.2.3), only if someone trusted signed it;
#                                      what the `update` launchd job runs (AUTO_UPDATE in settings.env)
source "$(dirname "$0")/env.sh"

# Who may sign a release, in ssh-keygen's allowed signers format. The list stays out of the repository:
# in it, whoever can push could add themselves.
SIGNERS="$(dirname "$SETTINGS_FILE")/allowed_signers"
RESULT="$ROOT/var/release-result"   # what the last --release run came to; service.sh status shows it
# The release that was started and has not succeeded: "applying <tag> <id of the tag> <commit before it>" until the
# server is known to work again, then "failed <tag> <id of the tag>"
ATTEMPT="$ROOT/var/release-attempt"

tag=""
# failed until the run says otherwise: when a signal ends it, $? in the EXIT trap can still be 0
verdict=failed
outcome="stopped, see $LOG_DIR/update.log"
say() { # how a run that went well ends
  verdict=ok
  outcome="$*"
  echo "$*"
}
die() {
  outcome="$*"
  echo "error: $*" >&2
  exit 1
}
report() { echo "$1 $(date '+%F %T') ${tag:+$tag: }$outcome" >"$RESULT"; }

remote_name() { git config "branch.$(git symbolic-ref --short HEAD).remote"; }

# Only a commit whose `ci` job passed on GitHub Actions is deployed (.github/workflows/ci.yml).
# The repository is public, so asking needs no token. REQUIRE_CI=false skips the question.
verified() { # <commit>
  [ "$REQUIRE_CI" = true ] || return 0
  local remote url slug runs
  remote="$(remote_name)"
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

# Sets `tag` and `new` to the newest release, or ends the run when there is nothing to deploy.
pick_release() { # <deployed commit>
  local ref state="" attempted="" id="" before=""
  if [ -f "$ATTEMPT" ]; then
    read -r state attempted id before <"$ATTEMPT" || true
    # What runs now was never checked, so it is no version to go back to: no other release is tried either.
    [ "$state" = failed ] ||
      die "the update to ${attempted:-a release} was cut off, or going back failed, and nothing has checked the server since${before:+ (the version before it: ${before:0:7})}. Finish by hand: scripts/setup.sh && scripts/service.sh install && scripts/healthcheck.sh && rm var/release-attempt"
  fi
  # A mirror of the remote's version tags, apart from this checkout's own: a tag moved or deleted there is
  # moved or deleted here, and one made here does not count.
  git fetch --quiet --no-tags --prune "$(remote_name)" '+refs/tags/v*:refs/releases/v*'
  git fetch --quiet --no-tags
  tag="$(git for-each-ref --sort=version:refname --format='%(refname:lstrip=2)' refs/releases |
    { grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' || true; } | tail -n 1)"
  if [ -z "$tag" ]; then
    say "no release yet"
    exit 0
  fi
  ref="refs/releases/$tag"

  # The signature comes first, so that an unsigned tag is reported even when it would change nothing.
  [ -s "$SIGNERS" ] || die "nobody is trusted to sign releases: $SIGNERS is missing or empty"
  # Only SSH signatures: git would also accept a PGP one from any key in this user's keyring.
  git -c gpg.program=false -c gpg.x509.program=false -c gpg.ssh.allowedSignersFile="$SIGNERS" verify-tag "$ref" ||
    die "not signed by anyone in $SIGNERS"
  # A signed tag can be pushed again under another name; the name inside is the one that was signed.
  [ "$(git for-each-ref --format='%(tag)' "$ref")" = "$tag" ] || die "the signature belongs to a tag of another name"
  new="$(git rev-parse --verify "$ref^{commit}")"

  [ "$(git rev-parse "$ref")" != "$id" ] ||
    die "it failed before and is not tried again, see $LOG_DIR/update.log. Release a newer version, or remove var/release-attempt to retry"
  if git merge-base --is-ancestor "$new" "$1"; then
    say "already up to date (${1:0:7})"
    exit 0
  fi
  git merge-base --is-ancestor "$1" "$new" || die "${new:0:7} does not descend from the deployed ${1:0:7}"
  # On a pull request `ci` only lints. All of it runs for what lands on the branch itself: its first parents.
  [ -n "$(git rev-list --first-parent '@{upstream}' | grep -x "$new")" ] ||
    die "${new:0:7} did not land on $(git rev-parse --abbrev-ref '@{upstream}') itself, so CI has not run all its jobs for it"
  echo "newest release: $tag (${new:0:7})"
}

# 9>&-: a process that one of them leaves in the background must not keep the lock
apply() {
  "$ROOT/scripts/setup.sh" 9>&- &&
    UPDATE_RUNNING=yes "$ROOT/scripts/service.sh" install 9>&- &&
    "$ROOT/scripts/healthcheck.sh" 9>&-
}

# wrapped in a function: bash reads it whole before running, so pulling a new version of this file is safe
main() {
  local release=""
  case "$*" in
  "") ;;
  --release) release=yes ;;
  *) die "usage: scripts/update.sh [--release]" ;;
  esac
  cd "$ROOT"
  take_lock
  if [ -n "$release" ]; then
    trap 'report "$verdict"' EXIT
    echo "== $(date '+%F %T')"
  fi
  [ -z "$(git status --porcelain)" ] ||
    die "the checkout has local changes. Put machine settings in settings.env and commit everything else"
  # first of all: REQUIRE_CI is read below, and install would refuse a bad setting only after the update was applied
  check_settings
  # false is for a person who looked; nobody looks at a scheduled run
  [ -z "$release" ] || REQUIRE_CI=true
  local old new
  old="$(git rev-parse HEAD)"
  if [ -n "$release" ]; then
    pick_release "$old"
  else
    git fetch --quiet
    new="$(git rev-parse '@{upstream}')"
  fi
  if [ "$old" = "$new" ]; then
    echo "already up to date (${old:0:7})"
    return
  fi
  git merge-base --is-ancestor "$old" "$new" || die "local and remote histories diverged; resolve by hand"
  verified "$new"

  echo "applying:"
  git --no-pager log --oneline "$old..$new"
  "$ROOT/scripts/backup.sh" || die "no backup, so nothing was changed"
  if [ -n "$release" ]; then
    # written before anything changes, so that a power cut leaves a trace too
    echo "applying $tag $(git rev-parse "refs/releases/$tag") $old" >"$ATTEMPT"
    outcome="being applied"
    report unfinished
  fi
  if ! git merge --ff-only --quiet "$new"; then
    [ -z "$release" ] || rm -f "$ATTEMPT"
    die "git could not switch to ${new:0:7}, so it was not applied"
  fi
  if apply; then
    rm -f "$ATTEMPT" "$RESULT"
    say "updated to ${new:0:7}"
    return
  fi
  echo "apply failed, rolling back to ${old:0:7}" >&2
  git reset --quiet --keep "$old"
  apply || die "still unhealthy after rolling back, see $LOG_DIR"
  [ -z "$release" ] || echo "failed $tag $(git rev-parse "refs/releases/$tag")" >"$ATTEMPT"
  die "rolled back to ${old:0:7}. If the new version migrated tables, restore the backup made above"
}

main "$@"
exit
