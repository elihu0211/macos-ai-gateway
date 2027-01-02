#!/bin/bash
# 安裝相依套件、下載模型與 Bifrost 執行檔，並建立 Keychain 密鑰。可安全重複執行：既有金鑰與資料保留。
source "$(dirname "$0")/env.sh"
cd "$ROOT"

for tool in uv caddy security openssl sqlite3; do
  command -v "$tool" >/dev/null || die "$tool not found (brew install uv caddy)"
done

# 放第一步，且不像下面其他項目只是警告：沒有它 OCR 服務無法讀取，而且更新期間，執行中服務自此之後被汰換的程序已經會載入
# 新程式碼
scripts/build-native.sh
echo "== installing dependencies from the lockfiles"
for name in $(services); do uv sync --locked --project "services/$name"; done
if command -v swiftc >/dev/null && [ -f lib/aigw/pdfchild.swift ]; then
  echo "== building native PDF sandbox helper (lib/aigw/pdfchild-native)"
  swiftc -O lib/aigw/pdfchild.swift -o lib/aigw/pdfchild-native ||
    echo "warning: could not compile lib/aigw/pdfchild-native; falling back to pdfchild.py" >&2
fi
if command -v swiftc >/dev/null && [ -f services/ocr/src/pipeline/vision_docs.swift ]; then
  echo "== building native Vision documents helper (services/ocr/vision-docs-native)"
  swiftc -O -parse-as-library services/ocr/src/pipeline/vision_docs.swift -o services/ocr/vision-docs-native ||
    echo "warning: could not compile services/ocr/vision-docs-native; RecognizeDocumentsRequest disabled" >&2
fi
if command -v swiftc >/dev/null && [ -f services/redact/src/redaction/find_names.swift ]; then
  echo "== building native name finder (var/find-names-native)"
  mkdir -p var
  swiftc -O -parse-as-library services/redact/src/redaction/find_names.swift -o var/find-names-native ||
    echo "warning: could not compile var/find-names-native; names are found by their labels only" >&2
fi
for name in $(services); do
  [ ! -x "services/$name/fetch.sh" ] || "services/$name/fetch.sh"
done
gateway/bifrost/fetch.sh

echo "== secrets (kept in the Keychain; existing ones are not replaced)"
kc_has LITELLM_MASTER_KEY || kc_set LITELLM_MASTER_KEY "sk-bf-$(openssl rand -hex 24)"
# 遺失只影響未到期的文件（最多一天），不用另外備份
kc_has DOCUMENTS_KEY || kc_set DOCUMENTS_KEY "$(openssl rand -hex 32)"

mkdir -p "$LOG_DIR"
cat <<MSG

Done.
  Run in the foreground, one terminal each: services/ocr/run.sh, services/redact/run.sh and gateway/run.sh
  Run as background services:               scripts/service.sh install
  Master key:     security find-generic-password -a "\$USER" -s $(kc_name LITELLM_MASTER_KEY) -w
MSG
