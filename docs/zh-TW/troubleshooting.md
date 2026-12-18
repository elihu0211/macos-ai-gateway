# 故障排除

[English](../en/troubleshooting.md) · **繁體中文**

從看到的症狀找原因。日誌在 `~/Library/Logs/macos-ai-gateway/`：`ocr.log`、`gateway.log`、`proxy.log`、`backup.log`。

## 安裝與啟動

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| `error: PostgreSQL does not answer on port 5432` | 服務沒啟動，或用了別的埠 | `brew services start postgresql@18`；別的埠在 `settings.env` 設 `PGPORT` |
| `error: launchd cannot read Documents, Desktop or Downloads` | macOS 隱私保護 | 把專案移到例如 `~/macos-ai-gateway`，重跑 `scripts/setup.sh` |
| `service.sh install` 出現 `Bootstrap failed` | 該帳號沒有登入圖形介面 | 用螢幕共享登入後再執行 |
| `User interaction is not allowed` | SSH 裡 Keychain 鎖著 | `security unlock-keychain` |
| `error: database litellm exists but the Keychain has no LITELLM_SALT_KEY` | 換了帳號或刪過項目 | 照[換一台機器](operations.md#換一台機器)放回原值 |
| `error: PROXY_HOSTNAME is set but caddy is missing` | 沒裝 Caddy | `brew install caddy` |
| 閘道一直重啟 | 啟動時連不上資料庫 | 啟動 PostgreSQL，launchd 會自己重試 |
| `/ui` 回 404 | 裝到沒附 Admin UI 的 LiteLLM 版本 | 用鎖檔的版本重跑 `scripts/setup.sh` |
| 重開機後服務沒回來 | 沒有人登入 | 見[伺服器部署](deploy-server.md#2-決定重開機後怎麼恢復) |

## 從其他機器呼叫

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 憑證錯誤 | 呼叫端沒有信任 Caddy 的根憑證 | 在該機器信任 `root.crt`；Python 可設 `SSL_CERT_FILE` |
| 經 Caddy 開 `/ui` 得到 403 `Forbidden` | 你的位址不在 `PROXY_ADMIN_RANGES` | 用 SSH tunnel 連 4000 埠，或把位址加進去 |
| 經 Cloudflare 得到 524 | 125 秒內沒有回應 | 送小一點的頁面、降併發，或改走區網 |

## 呼叫時的狀態碼

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 400 `image_url must be an inline data:...;base64, URI` | 給了網址 | 改傳 base64 data URI |
| 400 `cannot decode image` | 格式不支援（例如 HEIC）或檔案損壞 | `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |
| 401 | 金鑰錯或過期 | 在管理介面查虛擬金鑰 |
| 403 `not available for this API key` | 金鑰沒有該模型權限，或 `model` 拼錯 | 改金鑰的模型清單；名稱只有 `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` |
| 400 `Invalid model name passed in` | 用 master key 呼叫且 `model` 拼錯 | 修正名稱 |
| 413 `request body larger than 32 MB` 或 `image larger than 50 megapixels` | 超過上限 | 縮小或切分影像 |
| 429 `queue full` | 超過處理能力 | 呼叫端退避重送或降併發；長期不足見[調整併發](operations.md#調整併發) |
| 503 `model weights not found` | 沒下載權重 | 做[部署第 6 步](deploy-server.md#6-下載-sikadeer-ocr-權重)後重啟 |
| 503 `worker process exited and was restarted` | 多半是記憶體不足 | 重送；一再發生就降低 `OCR_WORKERS` |
| 503 `worker process timed out and was restarted` | 工作超過 `OCR_JOB_TIMEOUT` | 找出呼叫端是哪一頁造成；確屬正常就調高逾時 |
| 所有請求 503，`/health/readiness` 也是 503 | 資料庫中斷 | 啟動 PostgreSQL，幾秒內自己恢復 |

## 辨識結果

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 手寫讀得很差 | 用了 `apple-vision` | 改 `sikadeer-ocr` 或 `hybrid-ocr` |
| `hybrid-ocr` 漏掉某些字 | Vision 沒框到 | 改 `sikadeer-ocr` 對照 |
| `sikadeer-ocr` 整頁小字錯很多 | 長邊縮到 1280 px | 改 `hybrid-ocr`，或先把頁面切塊 |
| 全形標點變半形 | 模型行為 | 比對前做 NFKC 正規化 |
| 出現簡體或異體字 | Apple Vision 的行為 | 改用 SikaDeer 的兩個模型 |
| `finish_reason` 是 `length` | 模型輸出重複或超長 | 該頁人工覆核 |

## 更新

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| `error: the checkout has local changes` | 伺服器上改過版控檔案 | `git status` 查看；機器設定移到 `settings.env`，其他改動回開發端提交 |
| `error: local and remote histories diverged` | 本機有自己的提交或遠端改寫過歷史 | 人工確認後處理 |
| `apply failed, rolling back` | 新版起不來，或冒煙測試沒過 | 看日誌；修好推送後再更新 |
