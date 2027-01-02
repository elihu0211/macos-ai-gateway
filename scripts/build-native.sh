#!/bin/bash
# 編譯所有原生元件：OCR 服務的 C++ 影像運算函式庫（var/ocr-native.dylib）與 Go 原生閘道（var/gateway-native）。
# 沒有它們服務無法啟動，因此這裡失敗就等於 setup.sh 失敗。可安全重複執行：由旁邊原始碼建出的檔案會保留。
# 用法：scripts/build-native.sh [--check]    --check 會把 tests/native_check.cpp 連同運算與 sanitizer 建到 var/，並印出
# 其路徑
source "$(dirname "$0")/env.sh"
cd "$ROOT/services/ocr/native"

library="$ROOT/var/ocr-native.dylib"
# 與 src/pipeline/native.py 中 source_id() 相同的雜湊和。旗標也算在內：例如 -ffp-contract 就會改變某些結果的最後一個位元
build_id="$(cat ./*.cpp ./*.h ./*.hpp ./compile_flags.txt | shasum -a 256 | cut -d' ' -f1)"

build_gateway() {
  local bin="$ROOT/var/gateway-native"
  command -v go >/dev/null 2>&1 || die "no Go compiler: run brew install go, then this again"
  mkdir -p "$ROOT/var"
  echo "== building native gateway (${bin#"$ROOT/"})"
  (cd "$ROOT/gateway" && go build -o "$bin.new" .)
  mv "$bin.new" "$bin"
}

case "${1:-}" in
  "")
    if ! { [ -f "$library" ] && grep -q "$build_id" "$library"; }; then
      # Command Line Tools 會留下一個只會要求安裝它們的 clang++
      xcrun --find clang++ >/dev/null 2>&1 || die "no C++ compiler: run xcode-select --install, then this again"
      mkdir -p "$ROOT/var"
      flags=(@compile_flags.txt "-DOCR_BUILD_ID=\"$build_id\"")
      echo "== building the image operations (${library#"$ROOT/"})"
      # 一步就位：此時啟動的程序看到的是舊函式庫或新函式庫，絕不會是半個
      clang++ -O3 -shared -fPIC "${flags[@]}" ./*.cpp -o "$library.new"
      mv "$library.new" "$library"
    fi
    build_gateway
    ;;
  --check)
    xcrun --find clang++ >/dev/null 2>&1 || die "no C++ compiler: run xcode-select --install, then this again"
    mkdir -p "$ROOT/var"
    flags=(@compile_flags.txt "-DOCR_BUILD_ID=\"$build_id\"")
    clang++ -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all "${flags[@]}" ./*.cpp "$ROOT/tests/native_check.cpp" -o "$ROOT/var/ocr-native-check"
    echo "$ROOT/var/ocr-native-check"
    ;;
  *) die "usage: scripts/build-native.sh [--check]" ;;
esac
