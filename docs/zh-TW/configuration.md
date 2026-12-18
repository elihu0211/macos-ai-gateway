# 設定

[English](../en/configuration.md) · **繁體中文**

設定項、腳本、金鑰與檔案位置。呼叫端看到的介面在 [API](api.md)。

## settings.env

這台機器專屬的設定，不進版控。位置 `~/Library/Application Support/macos-ocr-gateway/settings.env`，一行一個 `名稱=值`，改完執行 `scripts/service.sh restart`。這裡的值會蓋過同名的環境變數。

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `OCR_WORKERS` | 依記憶體：`(GB − 16) ÷ 10`，1 到 4 | 模型程序數 |
| `OCR_QUEUE` | 32 | 模型程序全在忙時最多排幾件 |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision 的語言順序 |
| `SIKADEER_MODEL_DIR` | `models/sikadeer-ocr` | 權重位置 |
| `GATEWAY_HOST` | `127.0.0.1` | 閘道監聽位址；`0.0.0.0` 開給區網 |
| `DISABLE_ENV_LOGIN` | 未設 | `true` 停用共用的啟動帳號 |
| `UI_USERNAME` | `admin` | 啟動帳號名稱 |
| `LITELLM_LOG` | `WARNING` | 閘道日誌層級 |
| `PGPORT` | 5432 | PostgreSQL 埠；改動後要刪掉 Keychain 的 `LITELLM_DATABASE_URL`，重跑 `setup.sh` |

## litellm_config.yaml

所有機器共用，進版控。

| 鍵 | 值 | 作用 |
| :--- | :--- | :--- |
| `model_list` | 三個模型，都指到 `http://127.0.0.1:8001/v1` | 對外的模型名稱；`api_key` 是佔位值 |
| `model_list[].litellm_params.timeout` | 600（兩個 SikaDeer 模型） | 單次請求上限秒數 |
| `general_settings.store_model_in_db` | `true` | 管理介面可新增模型與憑證 |
| `general_settings.store_prompts_in_spend_logs` | `false` | 紀錄不含影像與辨識結果 |
| `general_settings.maximum_spend_logs_retention_period` | `90d` | 用量紀錄保留期間 |
| `general_settings.trusted_proxy_ranges` | `[]` | 前面沒有反向代理，登入限速依來源位址 |
| `router_settings.num_retries`、`litellm_settings.num_retries` | 0 | 失敗不重送，重送只會重跑同樣的重運算 |
| `router_settings.disable_cooldowns` | `true` | 後端失敗後不暫停使用 |
| `litellm_settings.turn_off_message_logging` | `true` | 日誌不含訊息內容 |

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
| `client.py` | 呼叫範例：`python client.py <模型> <影像或 PDF> [task]` |

`bench.py` 與 `client.py` 讀環境變數 `OCR_API_KEY`（必填）與 `OCR_BASE_URL`（預設 `http://127.0.0.1:4000/v1`）。

## 埠

| 埠 | 服務 | 監聽 |
| :--- | :--- | :--- |
| 4000 | LiteLLM Proxy 與 Admin UI | `GATEWAY_HOST` |
| 8001 | OCR worker | 固定 `127.0.0.1` |
| 5432 | PostgreSQL | 由 PostgreSQL 設定決定 |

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
