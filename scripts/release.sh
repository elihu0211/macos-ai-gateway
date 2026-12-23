#!/bin/bash
# Release the newest commit of main: sign a version tag, push it and, with a server given, have it deployed now.
# Run by a person on the development machine that holds the signing key. Signing is the approval: the server
# deploys nothing on its own that this key has not signed (docs/en/operations.md).
# Usage: scripts/release.sh v1.2.3 [user@server]   without a server, its `update` job takes the release at 04:30
source "$(dirname "$0")/env.sh"

usage="usage: scripts/release.sh v1.2.3 [user@server]"

# Read by bash on the server, which may run an older version of this repository: only what that has is used.
# launchd starts the job in the login session, where the keychain is open, so nothing asks for its password.
DEPLOY='
job="gui/$(id -u)/local.macos-ai-gateway.update"
script="$(launchctl print "$job" 2>/dev/null | grep -o "/.*/scripts/update\.sh")" || {
  echo "error: the update job is not installed on this server; set AUTO_UPDATE=true first" >&2
  exit 1
}
result="${script%/scripts/update.sh}/var/release-result"
before="$(cat "$result" 2>/dev/null)"
launchctl kickstart -p "$job" >/dev/null || exit 1 # -p: returns once it has a pid
while launchctl print "$job" | grep -q "^	pid = "; do sleep "${POLL:-3}"; done
now="$(cat "$result" 2>/dev/null)"
[ "$now" != "$before" ] || now="failed: the job ended without a result, see update.log on the server"
echo "$now"
case "$now" in "ok "*) ;; *) exit 1 ;; esac
'

main() {
  local version="${1:-}" server="${2:-}" remote=origin new newest passed
  [[ $# -le 2 && "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$usage"
  cd "$ROOT"
  # git would sign with a PGP key, or not at all, and the server would refuse the tag; a pushed one stays for good
  [ "$(git config gpg.format)" = ssh ] && [ -n "$(git config user.signingKey)" ] ||
    die "no key to sign with: git config gpg.format ssh && git config user.signingKey ~/.ssh/aigw_release"

  # the remote decides what main and the releases are, whatever is checked out here
  git fetch --quiet --no-tags --prune "$remote" "+refs/heads/main:refs/remotes/$remote/main" '+refs/tags/v*:refs/releases/v*'
  new="$(git rev-parse "refs/remotes/$remote/main")"
  newest="$(git for-each-ref --sort=version:refname --format='%(refname:lstrip=2)' refs/releases |
    { grep -xE 'v[0-9]+\.[0-9]+\.[0-9]+' || true; } | tail -n 1)"
  if [ -n "$newest" ]; then
    [ "$(printf '%s\n' "$newest" "$version" | sort -V | tail -n 1)" = "$version" ] && [ "$newest" != "$version" ] ||
      die "$version is not above $newest, the newest release"
    [ "$(git rev-parse "refs/releases/$newest^{commit}")" != "$new" ] || die "main has nothing new since $newest"
  fi

  # The server asks again; asked here too, because a tag cannot be taken back. 15368 is GitHub Actions.
  passed="$(gh api "repos/{owner}/{repo}/commits/$new/check-runs?check_name=ci&app_id=15368&filter=latest" \
    --jq '[.check_runs[].conclusion] | length > 0 and all(. == "success")')" || die "cannot read the CI result from GitHub"
  [ "$passed" = true ] || die "CI has not passed for ${new:0:7}, the newest commit of main (still running, failed or never ran)"

  echo "$version, commit ${new:0:7}. New since ${newest:-the first commit}:"
  git --no-pager log -n 30 --oneline --first-parent "${newest:+refs/releases/$newest..}$new"
  git tag -s -m "$version" "$version" "$new"
  git push --quiet "$remote" "refs/tags/$version" || {
    git tag -d "$version" >/dev/null
    die "the tag was not pushed"
  }
  echo "released $version"
  if [ -z "$server" ]; then
    echo "The server's update job deploys it at 04:30."
    return
  fi
  echo "deploying on $server; the services stop for a few minutes ..."
  ssh "$server" bash -s <<<"$DEPLOY"
}

main "$@"
exit
