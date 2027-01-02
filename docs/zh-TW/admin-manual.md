# 管理員手冊：租戶與金鑰

給負責管理伺服器、發放與輪替金鑰的管理員。前提是伺服器已照[伺服器部署](deploy-server.md)架好。拿到金鑰的人看[租戶手冊](tenant-guide.md)；服務檢查、更新與備份見[維運](operations.md)。

本閘道採用 **Caddy（`:4000`）＋Bifrost Go（`:4001`）** 宣告式組態，**沒有網頁管理介面（Admin UI），也不需要 PostgreSQL**：所有 `/api/*` 管理端點由 Caddy 與 Bifrost 雙重封鎖（`404`＋`403`），所有金鑰與模型權限（ACL）皆由本機受保護檔案與 macOS Keychain 宣告產生。

## 金鑰架構與驗證流程

```mermaid
flowchart TB
  KC["macOS Keychain<br/>LITELLM_MASTER_KEY（主金鑰，全模型）"] --> REN["gateway/bifrost/render.py"]
  KF["BIFROST_KEYS_FILE（0600 JSON）<br/>租戶／應用虛擬金鑰＋models 白名單"] --> REN
  REN -->|"產生 0600 設定"| CFG["var/bifrost/config.json<br/>virtual_keys · routing_rules<br/>disable_content_logging: true"]
  REN --> CAD["var/bifrost/Caddyfile<br/>封鎖 /api/* · 透傳擴充參數與租戶標頭"]
  CFG --> BF["Bifrost (Go) :4001"]
  CAD --> C4000["Caddy :4000"]
  C4000 --> BF
```

### 金鑰種類與規則

| 類型 | 存放位置 | 權限範圍 | 建議用途 |
| :--- | :--- | :--- | :--- |
| **主金鑰** | macOS Keychain（`LITELLM_MASTER_KEY`） | 全部模型（`*`） | 維運驗證、健康檢查、本機除錯；**不可交給外部應用** |
| **租戶／應用金鑰** | `BIFROST_KEYS_FILE` 指定之 `0600` JSON 檔 | 依每筆 `models` 白名單限制（如 `["pp-ocr", "hybrid-ocr"]` 或 `["*"]`） | 每個應用程式／環境各發一把，方便單獨輪替或撤銷 |

- **金鑰格式**：建議使用 `sk-bf-$(openssl rand -hex 24)`（48 位隨機十六進位字元）。若既有呼叫端使用舊版 `sk-...` 金鑰，`render.py` 與 Caddy 會自動透明補上 `sk-bf-` 對應，呼叫端無需修改。
- **文件 API 隔離**：`/v1/documents/*` 會透過 `services/ocr/documents/identity.py` 以呼叫端金鑰向閘道反查 `/v1/models`，確認金鑰有效與模型權限，並以 `key:<sha256>` 區分各把金鑰建立的文件擁有權，彼此不可互讀。
- **零內文落盤**：`render.py` 對全域與每一把虛擬金鑰強制寫入 `disable_content_logging: true`，影像、PDF 與辨識文字絕不寫進 `var/bifrost/logs.db` 或日誌檔。

---

## 1. 讀取主金鑰

在伺服器本機（或 SSH）執行：

```bash
security unlock-keychain
security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w
```

> [!CAUTION]
> 主金鑰能呼叫所有模型。不要交給租戶、不要寫進程式碼，也不要貼到聊天室。

---

## 2. 啟用並發放租戶／應用金鑰

### 步驟 A：建立 `0600` 金鑰檔

建議放於 `~/Library/Application Support/macos-ai-gateway/bifrost-keys.json`（不進版控）：

```bash
umask 077
KEYS_FILE="$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
K_APP="sk-bf-$(openssl rand -hex 24)"
cat > "$KEYS_FILE" <<JSON
[
  {
    "id": "vk-app-staging",
    "name": "app-staging",
    "value": "$K_APP",
    "models": ["pp-ocr", "hybrid-ocr"]
  }
]
JSON
chmod 600 "$KEYS_FILE"
```

欄位說明：
- `id`（選填）：穩定識別碼（省略時自動編號）。
- `name`（選填）：可讀名稱，方便維運辨識。
- `value`（必填）：明文金鑰字串。
- `models`（選填，預設 `["*"]`）：允許呼叫的模型清單（可用未加前綴的名稱，如 `pp-ocr`、`hybrid-ocr`、`auto-ocr`、`apple-vision`、`sikadeer-ocr`、`redact`、`paddleocr-vl`、`uzhi-ocr`）。

### 步驟 B：在 `settings.env` 指定檔案路徑並套用

```bash
SETTINGS="$HOME/Library/Application Support/macos-ai-gateway/settings.env"
grep -q '^BIFROST_KEYS_FILE=' "$SETTINGS" 2>/dev/null || \
  echo "BIFROST_KEYS_FILE=\"$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json\"" >> "$SETTINGS"
cd ~/macos-ai-gateway && scripts/service.sh restart && scripts/healthcheck.sh
```

---

## 3. 驗收金鑰與模型權限（ACL）

發放後務必同時驗證「允許的模型回 `200`」與「未授權的模型回 `403`」：

```bash
# 允許的模型（預期 200）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4000/v1/models \
  -H "Authorization: Bearer $K_APP"

# 越權模型（例如只授權 pp-ocr 卻呼叫 redact，預期 403）
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:4000/v1/chat/completions \
  -H "Authorization: Bearer $K_APP" -H 'Content-Type: application/json' \
  -d '{"model":"redact","messages":[{"role":"user","content":"test"}]}'
```

確認通過後，透過安全管道（如密碼管理器）將金鑰交付給呼叫端；詳見[租戶手冊](tenant-guide.md)。

---

## 4. 金鑰輪替、撤銷與外洩緊急處置

- **輪替**：在 `bifrost-keys.json` 新增一筆新金鑰並 `scripts/service.sh restart`，待呼叫端換用新金鑰後，再刪除舊項目並重啟（即可達到零停機輪替）。
- **撤銷或外洩**：
  1. 立即從 `bifrost-keys.json` 移除外洩的金鑰項目（若是主金鑰外洩，改以 `security add-generic-password -a "$USER" -s LITELLM_MASTER_KEY -U -w "sk-bf-$(openssl rand -hex 24)"` 覆寫 Keychain）。
  2. 立即執行 `cd ~/macos-ai-gateway && scripts/service.sh restart`。
  3. 確認舊金鑰呼叫 `/v1/chat/completions` 回傳 `401`。

---

## 5. 隔離做到哪裡

- **模型隔離**：每把金鑰僅能呼叫其 `models` 白名單內的模型；跨模型呼叫由 Bifrost 回 `403`。
- **文件隔離**：`/v1/documents` 每個任務綁定建立金鑰的 `key:<sha256>`，其他金鑰查詢或下載一律回 `404`。
- **租戶公平排隊**：呼叫端可帶 `X-Tenant-Id`（或 `X-Project-Id`）與 `X-Priority`（`high`／`normal`／`low`），經 Caddy 映射為 `x-bf-eh-*` 傳給後端 `FairQueue` DRR 排程器；未帶標頭時由後端依 `Authorization` 雜湊推導租戶識別，避免單一呼叫端獨佔 GPU 或 worker。
