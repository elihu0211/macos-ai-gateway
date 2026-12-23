#!/bin/bash
# Packs what the test host needs into one file: a git bundle of main (origin's, when there is one) and this branch, and
# the test pages.
# The pages stay out of git. Commit first: the bundle holds commits only.
# Usage: services/ocr/comparison/make_kit.sh PAGES_DIR OUT.tar      PAGES_DIR holds pages/ and pages80/
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/../../.." && pwd)"
[ $# = 2 ] || { echo "usage: make_kit.sh PAGES_DIR OUT.tar" >&2; exit 2; }
pages="$1" out="$2"
for file in pages/gt.json pages80/truth.json; do
  [ -f "$pages/$file" ] || { echo "error: no $pages/$file" >&2; exit 1; }
done
[ -z "$(git -C "$root" status --porcelain)" ] || { echo "error: commit your changes first" >&2; exit 1; }
branch="$(git -C "$root" symbolic-ref --short HEAD)"

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
main=refs/remotes/origin/main
git -C "$root" rev-parse -q --verify "$main" >/dev/null || main=refs/heads/main
# through a repository of its own, where origin's main can have the name a clone looks for
git init -q --bare "$stage/repo"
git -C "$stage/repo" fetch -q "$root" "$main:refs/heads/main" "refs/heads/$branch:refs/heads/$branch"
git -C "$stage/repo" bundle create -q "$stage/repo.bundle" refs/heads/main "refs/heads/$branch"
# no AppleDouble files or extended attributes: the archive holds the pages and nothing about this Mac
COPYFILE_DISABLE=1 tar --no-xattrs --uid 0 --gid 0 --uname "" --gname "" -czf "$stage/pages.tar.gz" \
  -C "$pages" --exclude .DS_Store pages pages80
cp "$here/start.sh" "$stage/start.sh"
echo "$branch" >"$stage/branch"
COPYFILE_DISABLE=1 tar --no-xattrs --uid 0 --gid 0 --uname "" --gname "" -cf "$out" \
  -C "$stage" repo.bundle pages.tar.gz start.sh branch
shasum -a 256 "$out"
