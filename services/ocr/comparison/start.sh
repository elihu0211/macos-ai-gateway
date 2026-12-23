#!/bin/bash
# On the test host, from the folder the kit was unpacked into: clone the code, unpack the pages, install, compare.
# Safe to run again, finished steps are kept. It writes only inside this folder (and uv's own cache).
# Usage: bash start.sh [compare.py options, e.g. --models ~/macos-ai-gateway/models]
set -euo pipefail
kit="$(cd "$(dirname "$0")" && pwd)"
export PATH="$PATH:/opt/homebrew/bin:$HOME/.local/bin"
command -v uv >/dev/null || { echo "error: uv is not installed" >&2; exit 1; }

branch="$(cat "$kit/branch")"
if [ -d "$kit/repo/.git" ]; then
  git -C "$kit/repo" pull -q --ff-only # a newer kit unpacked over the old one
else
  git clone -q -b "$branch" "$kit/repo.bundle" "$kit/repo"
fi
if [ ! -f "$kit/data/pages80/truth.json" ]; then
  mkdir -p "$kit/data"
  tar -xzf "$kit/pages.tar.gz" -C "$kit/data"
fi
uv sync --locked --project "$kit/repo/services/ocr" --group client

# caffeinate: the Mac must not sleep halfway through
exec caffeinate -i "$kit/repo/services/ocr/.venv/bin/python" -B "$kit/repo/services/ocr/comparison/compare.py" \
  --pages "$kit/data" --work "$kit/work" --out "$kit/results.md" "$@"
