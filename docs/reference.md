# 參考

端點、欄位、設定、腳本與檔案位置。

## 端點

| 位址 | 路徑 | 說明 |
| :--- | :--- | :--- |
| 閘道 `:4000` | `POST /v1/chat/completions` | OCR，需要金鑰 |
| | `GET /v1/models` | 這把金鑰可用的模型 |
| | `/ui` | 管理介面 |
| | `GET /health/readiness` | 含資料庫連線狀態 |
| | `GET /health/liveliness` | 程序是否活著 |
| worker `127.0.0.1:8001` | `GET /health` | `{"workers", "queue", "pending"}` |
| | `POST /v1/chat/completions` | 無驗證，只供閘道 |

## 請求欄位

每個請求剛好一張影像，以 base64 data URI 放在 `image_url`。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` | 選引擎 |
| `task`（OpenAI SDK 放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | 只有 `sikadeer-ocr` 使用 |
| `response_format` | `{"type": "json_object"}` | `content` 改回 JSON 字串，含每行座標與信心 |
| `stream` | 不支援 | 回 400 |

`usage` 的 token 數一律是 0。`finish_reason` 為 `length` 代表模型輸出重複或超長。

`hybrid-ocr` 的 `⟦解碼器|CTC⟧` 與 `kv` 的 `⟦值|?⟧` 是要人工覆核的地方，沒被標記不代表一定正確。`sikadeer-ocr` 的 `text` 只跑主解碼器、不加標記。`kv` 在手寫填寫表單上常漏欄位值（`status` 為 `invalid`），`bbox` 是 0–999 的相對座標。

### curl 範例

```bash
{ printf '{"model":"apple-vision","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,'; base64 -i sample.png | tr -d '\n'; printf '"}}]}]}'; } | curl -s http://127.0.0.1:4000/v1/chat/completions -H "Authorization: Bearer $OCR_API_KEY" -H "Content-Type: application/json" -d @-
```

### Python 範例

```python
import base64
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="虛擬金鑰", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("sample.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="hybrid-ocr",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
)
print(reply.choices[0].message.content)
```

倉庫的 `client.py` 另外支援 PDF（逐頁渲染）：`uv run --group client python client.py <模型> <檔案> [task]`。

## 辨識限制

- 不支援 HEIC，先用 `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` 轉檔。
- Apple Vision 的信心只有 0.3、0.5、1.0 三檔，不能拿固定門檻判斷對錯。
- Apple Vision 在 `zh-Hant` 設定下仍可能輸出簡體或異體字形。
- SikaDeer-OCR 常把全形標點輸出成半形，比對前做 NFKC 正規化。
- SikaDeer-OCR 不支援注音；直排的印刷文件錯字較多。
- `markdown`、`json` 任務的錯字比 `text` 多。

## settings.env

位置 `~/Library/Application Support/macos-ocr-gateway/settings.env`，一行一個 `名稱=值`，改完 `scripts/service.sh restart`。

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `OCR_WORKERS` | 依記憶體：`(GB − 16) ÷ 10`，1 到 4 | 模型程序數 |
| `OCR_QUEUE` | 32 | 全在忙時最多排幾件 |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision 的語言順序 |
| `SIKADEER_MODEL_DIR` | `models/sikadeer-ocr` | 權重位置 |
| `GATEWAY_HOST` | `127.0.0.1` | 閘道監聽位址 |
| `PGPORT` | 5432 | PostgreSQL 埠；改動後要刪掉 Keychain 的 `LITELLM_DATABASE_URL`，重跑 `setup.sh` |
| `UI_USERNAME` | `admin` | 啟動帳號名稱 |
| `DISABLE_ENV_LOGIN` | 未設 | `true` 停用啟動帳號 |
| `LITELLM_LOG` | `WARNING` | 閘道日誌層級 |

## 腳本

| 指令 | 作用 |
| :--- | :--- |
| `scripts/setup.sh` | 依鎖檔安裝、產生金鑰、建資料庫；可重複執行 |
| `scripts/service.sh install` | 寫入並啟動三個 LaunchAgent |
| `scripts/service.sh status` | 服務狀態與閘道 readiness |
| `scripts/service.sh restart` | 重啟 worker 與 gateway |
| `scripts/service.sh uninstall` | 移除 LaunchAgent |
| `scripts/update.sh` | 拉取、備份、套用、健康檢查、失敗退回 |
| `scripts/backup.sh` | 備份資料庫、清理舊備份與大日誌 |
| `scripts/run-worker.sh`、`scripts/run-gateway.sh` | 前景執行，除錯用 |
| `bench.py` | 併發壓測：`python bench.py <模型> <影像>... -c 併發 -n 請求數` |

## Keychain 項目

| 名稱 | 由誰產生 | 用途 |
| :--- | :--- | :--- |
| `LITELLM_MASTER_KEY` | `setup.sh` | 管理 API |
| `LITELLM_SALT_KEY` | `setup.sh` | 加密資料庫裡的模型憑證；要另外備份 |
| `LITELLM_UI_PASSWORD` | `setup.sh` | 啟動帳號密碼 |
| `LITELLM_DATABASE_URL` | `setup.sh` | 資料庫連線字串 |
| `HF_TOKEN` | 人 | 只在下載權重時用 |

## 檔案位置

| 路徑 | 內容 |
| :--- | :--- |
| `~/macos-ocr-gateway/` | 程式與設定（git） |
| `~/macos-ocr-gateway/models/` | 權重，不進版控 |
| `~/macos-ocr-gateway/var/` | 執行時產生的檔案，不進版控 |
| `~/Library/Application Support/macos-ocr-gateway/` | `settings.env`、`backups/` |
| `~/Library/Logs/macos-ocr-gateway/` | 服務日誌，超過 20 MB 由備份工作輪替 |
| `~/Library/LaunchAgents/local.macos-ocr-gateway.*.plist` | 服務定義，由 `service.sh` 產生 |
