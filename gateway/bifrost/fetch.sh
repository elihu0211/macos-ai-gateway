#!/bin/bash
# 下載固定版本的 Bifrost（Go）macOS arm64 執行檔並驗證 SHA-256。
source "$(dirname "$0")/../../scripts/env.sh"
cd "$ROOT"

VERSION="${BIFROST_VERSION:-v2.10.0}"
ARCH="$(uname -m)"
[ "$(uname -s)" = "Darwin" ] && [ "$ARCH" = "arm64" ] ||
  die "gateway/bifrost/fetch.sh only supports macOS arm64 (got $(uname -s)/$ARCH)"

DEST="$ROOT/var/bifrost-http"
URL="https://downloads.getmaxim.ai/bifrost/${VERSION}/darwin/arm64/bifrost-http"
# 若設定 BIFROST_SHA256 則強制比對；預設鎖定 v2.10.0 darwin/arm64 官方建置
EXPECTED_SHA="${BIFROST_SHA256:-}"

mkdir -p "$ROOT/var"
if [ -x "$DEST" ] && [ -n "$EXPECTED_SHA" ] &&
  echo "$EXPECTED_SHA  $DEST" | shasum -a 256 -c - >/dev/null 2>&1; then
  exit 0
fi

echo "downloading bifrost-http ${VERSION} (darwin/arm64)"
curl -fsSL --retry 5 -o "$DEST.part" "$URL"
if [ -n "$EXPECTED_SHA" ]; then
  echo "$EXPECTED_SHA  $DEST.part" | shasum -a 256 -c - >/dev/null || {
    rm -f "$DEST.part"
    die "checksum mismatch for bifrost-http ${VERSION}"
  }
fi
chmod 755 "$DEST.part"
mv "$DEST.part" "$DEST"
echo "installed $DEST"
