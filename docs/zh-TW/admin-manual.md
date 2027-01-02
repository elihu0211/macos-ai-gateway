# 管理員手冊：金鑰管理指南

給負責建立、調整、輪替與撤銷 API 金鑰的管理員。拿到金鑰的串接端看[租戶手冊](tenant-guide.md)；備份、更新與健康檢查見[維運](operations.md)。

> **核心設計：無網頁 UI、零資料庫、零停機熱重載**
> 原生 Go 閘道（`var/gateway-native`）刻意不提供網頁管理介面或 `/api/*` 管理端點（一律回 `404`），杜絕後台登入漏洞與誤接外部雲端模型。所有應用金鑰存於本機權限 `0600` 的單一 JSON 檔，修改後執行 `scripts/service.sh reload`（送出 `SIGHUP`）即可**零停機生效**。

---

## 30 秒速查表

所有指令皆在伺服器本機（或 SSH 連上伺服器）執行，金鑰檔路徑固定為：

```bash
KEYS="$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
```

| 需求 | 執行動作 | 是否中斷服務 |
| :--- | :--- | :---: |
| **查看現有金鑰（只看名稱與尾碼）** | 見 [2. 查看現有金鑰](#2-查看現有金鑰) | 不中斷 |
| **發一把新金鑰給新系統** | 執行 [3. 一鍵建立新金鑰](#3-一鍵建立新金鑰) → 自動 `reload` | **零停機** |
| **調整某把金鑰可用模型** | 執行 [4. 修改模型權限](#4-修改既有金鑰的模型權限) → 自動 `reload` | **零停機** |
| **換新金鑰（輪替）** | 先加新金鑰 `reload` → 換掉呼叫端 → 再刪舊金鑰 `reload` | **零停機** |
| **作廢外洩或停用金鑰** | 執行 [7. 立即撤銷金鑰](#7-立即撤銷金鑰外洩或停用) → 立刻回 `401` | **零停機** |
| **查看即時呼叫與重載紀錄** | `tail -n 20 ~/Library/Logs/macos-ai-gateway/gateway.log` | 不中斷 |
| **查本機維運主金鑰** | `security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w` | 不中斷 |

---

## 金鑰架構與三層隔離

```mermaid
flowchart LR
  KC["macOS Keychain<br/>主金鑰（僅維運本機用）"] --> GW["原生 Go 閘道 :4000<br/>常數時間比對 · SIGHUP 熱重載"]
  KF["bifrost-keys.json (0600)<br/>應用金鑰＋各自 models 白名單"] -->|"scripts/service.sh reload"| GW
  GW -->|"金鑰有效＋模型在白名單"| OK["200 OK（OCR / Redact / MLX）"]
  GW -->|"金鑰有效＋模型不在白名單"| ACL["403 Forbidden"]
  GW -->|"金鑰無效或已撤銷"| UNAUTH["401 Unauthorized"]
  GW -.->|"僅記 ts/method/path/model/key/status/latency_ms"| LOG["gateway.log（零內文、零密鑰）"]
```

- **兩類金鑰嚴格分工**：
  - **主金鑰（Keychain `LITELLM_MASTER_KEY`）**：僅供伺服器本機維運與 `healthcheck.sh` 使用，**不可發給外部系統**。
  - **應用金鑰（`bifrost-keys.json`）**：每個系統與環境（如 `chepb-staging-backend`、`chepb-prod`）各發一把，只開該系統需要的最小模型白名單。
- **三層保護**：
  1. **模型 ACL**：呼叫白名單以外的模型直接回 `403`。
  2. **文件隔離**：`/v1/documents` 任務依金鑰身分隔離，不同金鑰互查回 `404`。
  3. **零內文落盤**：存取日誌只記 `ts / method / path / model / key / status / latency_ms`，絕不記影像、辨識文字或金鑰明文。

---

## 檔案格式與可用模型清單

`bifrost-keys.json` 是權限 `0600` 的 JSON 陣列：

```json
[
  {
    "id": "vk-staging",
    "name": "chepb-staging-backend",
    "value": "sk-bf-這裡放隨機產生的新金鑰",
    "models": ["pp-ocr", "hybrid-ocr"]
  },
  {
    "id": "vk-prod",
    "name": "chepb-prod",
    "value": "sk-bf-這裡放另一把隨機產生的新金鑰",
    "models": ["*"]
  }
]
```

| 欄位 | 必填 | 說明 |
| :--- | :---: | :--- |
| `id` | 選填 | 穩定識別碼（省略時沿用 `name`） |
| `name` | 建議 | 可讀名稱，會顯示在 `gateway.log` 的 `key` 欄位與 `/key/info` |
| `value` | **必填** | 金鑰明文，建議以 `sk-bf-` 開頭（亦相容舊版 `sk-...`） |
| `models` | 選填 | 允許模型陣列；省略或 `["*"]` 表示全部模型 |

**可用模型名稱**：

| 模型名稱 | 對應服務 | 用途 |
| :--- | :--- | :--- |
| `pp-ocr` | OCR (`:8001`) | 快速單讀印刷／截圖／表格 |
| `hybrid-ocr` | OCR (`:8001`) | 雙讀仲裁＋手寫／重要文件 |
| `auto-ocr` | OCR (`:8001`) | 自動先走 `pp-ocr`，難頁升級 `paddleocr-vl` |
| `apple-vision` | OCR (`:8001`) | macOS 原生 Vision 快速辨識 |
| `sikadeer-ocr` | OCR (`:8001`) | 整頁語言模型辨識 |
| `redact` | 去識別化 (`:8002`) | 個資／人臉／印章／條碼塗黑遮罩 |
| `paddleocr-vl` | MLX OCR (`:8004`) | 整頁視覺語言模型（8-bit） |
| `uzhi-ocr` | MLX OCR (`:8004`) | 繁中強項整頁視覺語言模型 |

---

## 完整操作步驟

> 以下指令皆透過 Python 原子寫回 JSON 並驗證語法，**不需手動編輯 JSON**，避免漏逗號或權限跑掉。

### 1. 首次啟用（每台機器做一次）

確認空金鑰檔存在且 `settings.env` 已指向它：

```bash
umask 077
APP_DIR="$HOME/Library/Application Support/macos-ai-gateway"
KEYS="$APP_DIR/bifrost-keys.json"
SETTINGS="$APP_DIR/settings.env"

mkdir -p "$APP_DIR"
[ -f "$KEYS" ] || printf '[]\n' > "$KEYS"
chmod 600 "$KEYS"

grep -q '^BIFROST_KEYS_FILE=' "$SETTINGS" 2>/dev/null || \
  echo "BIFROST_KEYS_FILE=\"$KEYS\"" >> "$SETTINGS"
```

首次修改 `settings.env` 後需重啟一次讓環境變數生效（之後新增／修改／撤銷金鑰一律用 `reload` 即可）：

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

---

### 2. 查看現有金鑰

**安全檢視（推薦：只印名稱、尾 4 碼與模型權限，不外露明文）：**

```bash
python3 -c '
import json, os
p = os.path.expanduser("~/Library/Application Support/macos-ai-gateway/bifrost-keys.json")
for k in json.load(open(p)):
    print(f"{k.get(\"name\", \"-\"):28s}  ...{k[\"value\"][-4:]}  models={k.get(\"models\", [\"*\"])}")
'
```

**需要查看明文（貼給串接系統時）：**

```bash
cat "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
```

---

### 3. 一鍵建立新金鑰（零停機）

修改開頭的 `KEY_NAME` 與 `KEY_MODELS`（例如 `pp-ocr,hybrid-ocr` 或 `*`），直接整段執行：

```bash
KEY_NAME="my-app-staging"
KEY_MODELS="pp-ocr,hybrid-ocr"   # 全部模型請填 "*"

python3 - "$KEY_NAME" "$KEY_MODELS" <<'PY'
import json, os, secrets, sys

name, raw_models = sys.argv[1], sys.argv[2]
models = [m.strip() for m in raw_models.split(",") if m.strip()]
path = os.path.expanduser("~/Library/Application Support/macos-ai-gateway/bifrost-keys.json")
keys = json.load(open(path)) if os.path.exists(path) else []

if any(k.get("name") == name for k in keys):
    sys.exit(f"錯誤：名稱 {name!r} 已存在，請換名或改用修改模型步驟")

value = "sk-bf-" + secrets.token_hex(24)
keys.append({"id": f"vk-{name}", "name": name, "value": value, "models": models})

tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(keys, f, indent=2, ensure_ascii=False)
    f.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)

print(f"已建立金鑰：{name}")
print(f"允許模型：{models}")
print(f"金鑰明文（請立即安全交付）：\n{value}")
PY

cd ~/macos-ai-gateway && scripts/service.sh reload
```

> 看到日誌出現 `key reload applied (N keys)` 即代表新金鑰已零停機上線。

---

### 4. 修改既有金鑰的模型權限（零停機）

修改 `KEY_NAME` 與新的 `KEY_MODELS`，執行後立即熱重載：

```bash
KEY_NAME="my-app-staging"
KEY_MODELS="pp-ocr,hybrid-ocr,auto-ocr"

python3 - "$KEY_NAME" "$KEY_MODELS" <<'PY'
import json, os, sys

name, raw_models = sys.argv[1], sys.argv[2]
models = [m.strip() for m in raw_models.split(",") if m.strip()]
path = os.path.expanduser("~/Library/Application Support/macos-ai-gateway/bifrost-keys.json")
keys = json.load(open(path))

matched = [k for k in keys if k.get("name") == name]
if not matched:
    sys.exit(f"錯誤：找不到名稱為 {name!r} 的金鑰")
matched[0]["models"] = models

tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(keys, f, indent=2, ensure_ascii=False)
    f.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
print(f"已更新 {name} 模型權限為：{models}")
PY

cd ~/macos-ai-gateway && scripts/service.sh reload
```

---

### 5. 驗收金鑰與查看即時日誌

把剛發的金鑰貼進暫時變數測試（不留指令歷史，測完自動清除）：

```bash
read -rs "TEST_KEY?貼上要驗收的金鑰: " && echo

# 1. 檢查金鑰有效與可見模型清單（應回 200 且僅列白名單模型）
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:4000/v1/models \
  -H "Authorization: Bearer $TEST_KEY"

# 2. 若該金鑰未授權 redact，應回 403（確認 ACL 生效）
curl -sS -w '\nHTTP %{http_code}\n' http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $TEST_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"redact","messages":[]}'

unset TEST_KEY
```

查看最近 10 筆閘道重載與結構化存取日誌：

```bash
tail -n 10 ~/Library/Logs/macos-ai-gateway/gateway.log
```

正常輸出範例（只含中繼資料，絕不含辨識內容或金鑰明文）：

```json
2027/01/02 23:13:15 key reload applied (3 keys)
{"ts":"2027-01-02T15:13:17Z","method":"GET","path":"/v1/models","key":"chepb-staging-backend","status":200,"latency_ms":0}
```

---

### 6. 零停機輪替金鑰

1. 用 [3. 一鍵建立新金鑰](#3-一鍵建立新金鑰) 建一把新金鑰（例如 `my-app-prod-v2`），此時新舊兩把同時有效。
2. 把呼叫端的環境變數換成新金鑰，並觀察 `gateway.log` 確認流量都已切到新 `key` 名稱。
3. 用下方 [7. 立即撤銷金鑰](#7-立即撤銷金鑰外洩或停用) 刪除舊金鑰名稱，完成零停機輪替。

---

### 7. 立即撤銷金鑰（外洩或停用）

**撤銷應用金鑰（零停機，立刻回 `401`）：**

```bash
KEY_NAME="my-app-staging"

python3 - "$KEY_NAME" <<'PY'
import json, os, sys

name = sys.argv[1]
path = os.path.expanduser("~/Library/Application Support/macos-ai-gateway/bifrost-keys.json")
keys = json.load(open(path))
new_keys = [k for k in keys if k.get("name") != name]
if len(new_keys) == len(keys):
    sys.exit(f"錯誤：找不到名稱為 {name!r} 的金鑰")

tmp = path + ".tmp"
with open(tmp, "w") as f:
    json.dump(new_keys, f, indent=2, ensure_ascii=False)
    f.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
print(f"已移除金鑰：{name}（剩餘 {len(new_keys)} 把）")
PY

cd ~/macos-ai-gateway && scripts/service.sh reload
```

**若主金鑰外洩（覆寫 Keychain 並重啟）：**

```bash
printf 'add-generic-password -a "%s" -s LITELLM_MASTER_KEY -U -w "sk-bf-%s"\n' \
  "$USER" "$(openssl rand -hex 24)" | security -i
cd ~/macos-ai-gateway && scripts/service.sh restart
```

---

## 常見問題速查

| 現象 | 原因 | 解法 |
| :--- | :--- | :--- |
| 呼叫回 `401` | 金鑰不在 `bifrost-keys.json`、貼錯，或改檔後忘了重載 | 執行 `cd ~/macos-ai-gateway && scripts/service.sh reload` 並看 `gateway.log` 是否出現 `key reload applied` |
| 呼叫回 `403` | 金鑰有效，但目標模型不在該金鑰的 `models` 白名單 | 照 [4. 修改模型權限](#4-修改既有金鑰的模型權限) 補上模型並 `reload` |
| `reload` 後金鑰沒變 | `bifrost-keys.json` 有語法錯誤，閘道為防斷線已自動保留舊表 | 看 `tail -n 20 ~/Library/Logs/macos-ai-gateway/gateway.log` 的 `key reload rejected` 原因，或跑 `python3 -m json.tool "$KEYS"` |
| 開 `/ui` 或 `/api/*` 回 `404` | **正常行為** | 本閘道刻意不開管理介面，所有金鑰管理都在本頁完成 |
