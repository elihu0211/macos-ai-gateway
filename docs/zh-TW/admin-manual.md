# 管理員手冊：金鑰管理（無 UI 宣告式模式）

給負責發放、調整與撤銷金鑰的管理員。拿到金鑰的呼叫端看[租戶手冊](tenant-guide.md)；備份、更新與健康檢查見[維運](operations.md)。

> **為什麼沒有網頁管理介面（Admin UI）？**
> 本閘道刻意關閉所有網頁 UI 與 `/api/*` 管理端點（Caddy 回 `404`、Bifrost 回 `403`），避免網頁登入漏洞或誤加外部雲端模型導致文件外洩。所有金鑰皆由伺服器本機權限 `0600` 的單一 JSON 檔管理，改完重啟立即生效。

---

## 30 秒速查表

所有操作都在伺服器本機（或 SSH 連上伺服器）進行，金鑰檔路徑固定為：

```bash
KEYS="$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
```

| 我想做什麼 | 怎麼做 |
| :--- | :--- |
| **看目前有哪些金鑰（只看名稱與尾碼）** | 見 [1. 查看現有金鑰](#1-查看現有金鑰) |
| **發一把新金鑰給新系統** | 產隨機碼 → 加進 `bifrost-keys.json` → `scripts/service.sh restart` |
| **改某把金鑰能用的模型** | 改該筆的 `"models"` → `scripts/service.sh restart` |
| **零停機換新金鑰（輪替）** | 先加新金鑰並重啟 → 換掉呼叫端環境變數 → 再刪舊金鑰並重啟 |
| **立刻作廢某把金鑰（撤銷／外洩）** | 從 `bifrost-keys.json` 刪掉該筆 → `scripts/service.sh restart`（立刻回 `401`） |
| **查主金鑰（只限維運本機用）** | `security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w` |

---

## 金鑰運作邏輯一目了然

```mermaid
flowchart LR
  KC["macOS Keychain<br/>主金鑰（維運本機用，全模型）"] --> REN["啟動時 render.py<br/>產生 0600 組態"]
  KF["bifrost-keys.json (0600)<br/>應用金鑰＋各自 models 白名單"] --> REN
  REN --> BF["Caddy :4000 → Bifrost :4001<br/>disable_content_logging: true"]
  BF -->|"金鑰有效＋模型在白名單"| OK["200 OK（進入 OCR / Redact / MLX）"]
  BF -->|"金鑰有效＋模型不在白名單"| ACL["403 Forbidden"]
  BF -->|"金鑰無效或已刪除"| UNAUTH["401 Unauthorized"]
```

- **兩種金鑰分工**：
  - **主金鑰**（macOS Keychain `LITELLM_MASTER_KEY`）：只給伺服器本機維運、健康檢查使用，**不要交給外部系統**。
  - **應用／租戶金鑰**（`bifrost-keys.json`）：每個系統或環境（例如 `staging`、`prod`）各發一把，各自設定可呼叫的 `models` 白名單。
- **三層隔離保證**：
  1. **模型隔離**：呼叫白名單以外的模型直接回 `403`。
  2. **文件隔離**：透過 `/v1/documents` 上傳的任務綁定該金鑰雜湊（`key:<sha256>`），不同金鑰互查回 `404`。
  3. **零內文落盤**：全域與每把金鑰強制 `disable_content_logging: true`，影像與辨識文字絕不寫進資料庫或日誌。
- **舊版 `sk-...` 金鑰相容**：新金鑰一律建議以 `sk-bf-` 開頭；若既有系統仍用舊版 `sk-...`，Caddy 與 `render.py` 會自動透明補齊前綴，呼叫端不用改程式碼。

---

## 標準檔案格式（`bifrost-keys.json`）

檔案必須是 JSON 陣列，權限保持 `0600`（僅服務帳號可讀）：

```json
[
  {
    "id": "vk-staging",
    "name": "app-staging",
    "value": "sk-bf-這裡放隨機產生的新金鑰",
    "models": ["pp-ocr", "hybrid-ocr"]
  },
  {
    "id": "vk-prod",
    "name": "app-prod",
    "value": "sk-bf-這裡放另一把隨機產生的新金鑰",
    "models": ["*"]
  }
]
```

| 欄位 | 必填 | 說明 |
| :--- | :--- | :--- |
| `id` | 選填 | 穩定識別碼（省略時自動編號） |
| `name` | 選填 | 可讀名稱，方便維運辨識是哪個系統或環境 |
| `value` | **必填** | 金鑰明文字串，建議用 `echo "sk-bf-$(openssl rand -hex 24)"` 產生 |
| `models` | 選填 | 允許呼叫的模型清單；省略或寫 `["*"]` 代表全部模型。可填：`apple-vision`、`pp-ocr`、`hybrid-ocr`、`auto-ocr`、`sikadeer-ocr`、`redact`、`paddleocr-vl`、`uzhi-ocr` |

首次啟用時，確認 `settings.env` 已指向該檔案（做過一次即可）：

```bash
SETTINGS="$HOME/Library/Application Support/macos-ai-gateway/settings.env"
grep -q '^BIFROST_KEYS_FILE=' "$SETTINGS" 2>/dev/null || \
  echo "BIFROST_KEYS_FILE=\"$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json\"" >> "$SETTINGS"
```

---

## 日常操作步驟

### 1. 查看現有金鑰

**安全檢視（只印名稱、尾 4 碼與權限，不把明文印在螢幕上）：**

```bash
python3 -c '
import json, os
p = os.path.expanduser("~/Library/Application Support/macos-ai-gateway/bifrost-keys.json")
for k in json.load(open(p)):
    print(f"{k.get(\"name\"):24s}  ...{k[\"value\"][-4:]}  models={k.get(\"models\", [\"*\"])}")
'
```

**需要複製明文貼給呼叫端時：**

```bash
cat "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
```

---

### 2. 新增一把金鑰（或修改模型權限）

1. 先產生一把全新隨機金鑰：
   ```bash
   echo "sk-bf-$(openssl rand -hex 24)"
   ```
2. 編輯檔案加入一筆（或修改既有項目的 `"models"`）：
   ```bash
   nano "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
   chmod 600 "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
   ```
3. 重啟閘道使其生效：
   ```bash
   cd ~/macos-ai-gateway && scripts/service.sh restart
   ```

---

### 3. 驗收金鑰與模型權限

把剛發的金鑰放進暫時變數實測（測完即清除）：

```bash
read -rs "TEST_KEY?貼上新金鑰: " && echo

# 應回 200（金鑰有效）
curl -s -o /dev/null -w 'models: %{http_code}\n' http://127.0.0.1:4000/v1/models \
  -H "Authorization: Bearer $TEST_KEY"

# 若該金鑰未授權 redact，應回 403（ACL 生效）
curl -s -o /dev/null -w 'redact: %{http_code}\n' http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $TEST_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"redact","messages":[{"role":"user","content":"test"}]}'

unset TEST_KEY
```

---

### 4. 零停機輪替金鑰

1. 用 `echo "sk-bf-$(openssl rand -hex 24)"` 產一把新金鑰。
2. 在 `bifrost-keys.json` **新增一筆**（先保留舊的那筆），執行 `cd ~/macos-ai-gateway && scripts/service.sh restart`。
3. 把呼叫端環境變數換成新金鑰並確認正常運作。
4. 回到 `bifrost-keys.json` **刪掉舊的那筆**，再執行一次 `scripts/service.sh restart`。

---

### 5. 金鑰外洩或停用（立即撤銷）

1. 從 `bifrost-keys.json` 刪除該筆項目，並立即重啟：
   ```bash
   nano "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
   cd ~/macos-ai-gateway && scripts/service.sh restart
   ```
2. 若是**主金鑰**外洩，覆寫 Keychain 並重啟：
   ```bash
   printf 'add-generic-password -a "%s" -s LITELLM_MASTER_KEY -U -w "sk-bf-%s"\n' \
     "$USER" "$(openssl rand -hex 24)" | security -i
   cd ~/macos-ai-gateway && scripts/service.sh restart
   ```
3. 確認舊金鑰呼叫 `/v1/models` 已回 `401`。

---

## 常見問題速查

| 現象 | 原因與處理 |
| :--- | :--- |
| 呼叫回 `401` | 金鑰不在 `bifrost-keys.json`、拼錯，或改檔後忘了執行 `scripts/service.sh restart`。 |
| 呼叫回 `403` | 金鑰有效，但目標模型不在該筆的 `"models"` 白名單內；補上模型名稱後重啟即可。 |
| 開 `/ui` 或 `/api/*` 回 `404` | **正常行為**。本閘道刻意關閉管理介面以防外洩，請用本頁步驟管理。 |
| 改完檔案後服務起不來 | 通常是 JSON 語法多／少逗號；用 `python3 -m json.tool "$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"` 即可立刻找出錯在哪一行。 |
