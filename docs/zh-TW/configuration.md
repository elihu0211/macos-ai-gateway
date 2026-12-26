# 設定

[English](../en/configuration.md) · **繁體中文**

設定值、腳本、密鑰與檔案位置。呼叫端看得到的部分見 [API](api.md)。

## settings.env

本機專屬設定，不進版控，位置 `~/Library/Application Support/macos-ai-gateway/settings.env`，一行一個 `名稱=值`。它以 shell 檔案讀入，含空格的值要加引號。改完執行 `scripts/service.sh restart`；新設 `LOG_DIR`，或改 `AUTO_UPDATE`、`WIREGUARD`，則執行 `install`。

所有設定與預設值都在 [`config/defaults.env`](../../config/defaults.env)，它也是範例檔，要改哪一行就複製哪一行。腳本與 Python 服務讀的是同一份，預設值不寫在別處。每個設定依序取第一個有值的來源：

1. `settings.env`
2. 同名環境變數
3. `config/defaults.env`

型別與範圍在 [`lib/aigw/settings.py`](../../lib/aigw/settings.py)。`service.sh install`、`restart` 與 `update.sh` 會先檢查全部設定才動到執行中的服務，每個服務啟動時也會檢查自己的設定。不能用的值會指名回報，例如 `GATEWAY_PORT must be 1 to 65535, not '99999'`；開關只收 `true` 或 `false`。密鑰不是設定，放在 [Keychain](#keychain-項目)。

### 閘道與存取

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `GATEWAY_HOST` | `127.0.0.1` | 閘道監聽位址；`0.0.0.0` 以明文 HTTP 開給區網 |
| `GATEWAY_PORT` | 4000 | 閘道的埠。本手冊的指令與範例客戶端都寫 4000 |
| `GATEWAY_LOCAL_HOST` | `127.0.0.1`；`GATEWAY_HOST` 是單一位址時跟著它 | 這台 Mac 自己連閘道用的位址 |
| `GATEWAY_URL` | `http://GATEWAY_LOCAL_HOST:GATEWAY_PORT` | 腳本向哪個閘道查健康狀態與金鑰 |
| `GATEWAY_WORKERS` | 1 | 閘道程序數；第二個沒有增加 OCR 吞吐（查證於 2026-12） |
| `GATEWAY_MAX_REQUESTS` | 128 | 一個閘道程序同時處理的請求數，每件都整份放在記憶體；另有同樣多件最多等 1 秒，其餘回 503。開著的 `/events` 連線與管理介面的請求也算。調高 `OCR_QUEUE_*` 時一起調 |
| `KEY_MAX_PARALLEL_REQUESTS` | 16 | 新金鑰沒有自訂上限時，同時能有幾件請求，超過回 429。0 為不限。既有金鑰不變 |
| `KEY_RPM_LIMIT` | 600 | 同上，每分鐘的請求數 |
| `REQUIRE_CI` | `true` | `update.sh` 只部署 CI 通過的提交；`false` 不檢查，但 `--release` 一律檢查 |
| `AUTO_UPDATE` | 未設 | `true` 時每天 04:30 部署最新的已簽署版本標籤，見[自動更新](operations.md#自動更新) |
| `WIREGUARD` | 未設 | `true` 時多一個 `wireguard` 工作，讓其他機器經 WireGuard 連入，見[改用 WireGuard](deploy-server.md#改用-wireguard) |
| `TRUST_LOCAL_PROXY` | 未設 | 用 Cloudflare Tunnel（`cloudflared`）轉進閘道時設 `true`，閘道才採用轉送來的來源位址 |
| `API_DOCS` | 未設 | `true` 時不需登入即可讀 API 參考與 `/openapi.json` |
| `DISABLE_ENV_LOGIN` | 未設 | `true` 停用共用的初始帳號 |
| `UI_USERNAME` | `admin` | 初始帳號名稱 |
| `LITELLM_LOG` | `WARNING` | 閘道紀錄層級：`INFO`、`WARNING`、`ERROR` 或 `CRITICAL`。設成 `DEBUG` 時閘道不啟動，因為它會寫出提示、影像與結果 |
| `PGPORT` | 5432 | PostgreSQL 埠；改了要刪掉 Keychain 的 `LITELLM_DATABASE_URL` 再跑 `setup.sh` |
| `LOG_DIR` | `~/Library/Logs/macos-ai-gateway` | 每個工作一份紀錄 |
| `LOG_MAX_MB` | 20 | 紀錄超過這個大小就由備份工作輪替 |
| `BACKUP_DIR` | `~/Library/Application Support/macos-ai-gateway/backups` | 資料庫備份 |
| `BACKUP_KEEP` | 14 | 保留最近幾份資料庫備份 |

### OCR 服務

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `OCR_PORT` | 8001 | 服務的本機埠；閘道與去識別化服務會跟著改 |
| `OCR_FAST_WORKERS` | 依核心與記憶體自動計算（M5 Max 48 GB + GPU 預設 8） | Apple Vision 與 PP-OCRv6 程序數；和雙讀程序[共用核心](architecture.md#兩個行程池共用核心) |
| `OCR_DUAL_WORKERS` | 依核心與記憶體自動計算（GPU 模式每 3 核心 1 個，M5 Max 48 GB 預設 6；CPU 模式每 4 核心 1 個） | 雙讀程序數 |
| `OCR_FULL_WORKERS` | ≥ 48 GB 自動為 2，其餘為 1 | SikaDeer-OCR 完整版程序數（第三讀、`kv` 與 `sikadeer-ocr`） |
| `OCR_QUEUE_FAST`、`OCR_QUEUE_DUAL`、`OCR_QUEUE_FULL` | 128、64、32 | 各行程池可等待的工作數 |
| `OCR_BATCH_LINES` | 64 | 併成一次解碼呼叫的爭議行上限；0 關閉併批 |
| `OCR_JOB_TIMEOUT` | 300 | 卡住的程序幾秒後換掉 |
| `OCR_QUEUE_MAX_WAIT` | 100 | 呼叫端正在等回應的請求，在佇列裡最多等幾秒，超過回 429。預設值低於 Cloudflare 的 125 秒。文件的頁面不受此限。0 為不限 |
| `OCR_MAX_BODY_MB` | 32 | 請求上限 |
| `OCR_SYNC_MAX_PAGES` | 5 | `POST /v1/ocr` 當場讀的 PDF 或 TIFF 頁數上限；更長的用文件 API |
| `OCR_BODY_BUDGET_MB` | 4096 | 服務同時握著的請求內文總量，再來的回 429。等待中的請求約占內文兩倍的記憶體。0 為不限 |
| `OCR_FAST_MAX_MEMORY_MB`、`OCR_DUAL_MAX_MEMORY_MB` | 4096、5120 | 該池每個程序工作時可用的記憶體，含模型；超過就換掉程序，該請求回 503。0 為不限 |
| `OCR_FULL_MAX_MEMORY_MB` | 14336 | 同上，用於完整版，在 CPU 或 GPU 上執行都適用 |
| `OCR_MAX_MEGAPIXELS` | 50 | 影像上限 |
| `OCR_COREML` | `coreml.enabled`，開 | 預設開啟，讓 PP-OCRv6（Core ML）與 SikaDeer-Flash（PyTorch MPS BF16）都在 GPU 上執行，由[一個推論行程](architecture.md#推論完整版用-gpu其餘用-cpu)提供給所有工作行程（設 `OCR_COREML=false` 強制走 CPU）。Core ML 部分約占 9 GB，預設的程序數已經留了這份記憶體 |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision 語言優先順序；含繁中且不含簡中、日文時，`pp-ocr` 與 `hybrid-ocr`（`text`、`markdown`、`json`）不輸出簡體字 |
| `SIKADEER_MODEL_DIR`、`SIKADEER_FULL_MODEL_DIR`、`PPOCR_MODEL_DIR`、`ORIENTATION_MODEL_DIR`、`STRUCTURE_MODEL_DIR` | `models/` 下 | 權重位置 |
| `OCR_CONFIG` | `services/ocr/config/ocr_config.yaml` | 管線設定檔：執行緒、門檻、前處理（含 `border_trim: auto` 掃描黑邊裁切、`illumination: auto` 光照撫平、`contrast_boost: auto` 低對比 CLAHE、`perspective: none` 四角透視校正）、是否用解碼器。自備的檔案只需寫不同的鍵 |

### 去識別化服務

見[去識別化 API](redact-api.md)。它透過 OCR 服務讀頁面，所以 OCR 服務也要在跑。

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `REDACT_PORT` | 8002 | 服務的本機埠；閘道會跟著改 |
| `REDACT_WORKERS` | 每 2 個核心一個，節能核心不算，1 到 4 | 工作程序數；OCR 服務讀頁面時，每個程序都握著那一頁 |
| `REDACT_QUEUE` | 32 | 可等待的工作數 |
| `REDACT_JOB_TIMEOUT` | 900 | 卡住的程序幾秒後換掉 |
| `REDACT_QUEUE_MAX_WAIT` | 100 | 同 `OCR_QUEUE_MAX_WAIT`，用於去識別化 |
| `REDACT_OCR_URL` | `http://127.0.0.1:OCR_PORT` | 讀頁面的 OCR 服務 |
| `REDACT_OCR_TIMEOUT` | 300 | 等一次辨識的秒數 |
| `REDACT_MAX_BODY_MB` | 32 | 請求上限 |
| `REDACT_BODY_BUDGET_MB` | 2048 | 服務同時握著的請求內文總量，再來的回 429。0 為不限 |
| `REDACT_MAX_MEMORY_MB` | 4096 | 每個程序工作時可用的記憶體；超過就換掉程序，該請求回 503。0 為不限 |
| `REDACT_MAX_MEGAPIXELS` | 50 | 影像上限，也是 PDF 單頁在所用解析度下的上限 |
| `REDACT_MAX_PAGES` | 20 | 一份 PDF 的頁數上限 |
| `REDACT_PDF_DPI` | 200 | 請求沒指定時，PDF 頁面轉圖的解析度 |
| `REDACT_RULES_FILE` | 無 | 一個 TOML 檔，裡面的規則加在內建規則之後（格式看 `services/redact/src/redaction/rules.toml`）。服務啟動時讀取；用不了的規則會讓服務停下來，並說出是哪個檔案的哪一條 |
| `REDACT_NAME_MODEL` | `true` | 另外請 Apple 的裝置端模型找沒有標籤的姓名。`false`：只用規則 |

### PDF 解析

OCR 服務與去識別化的每一份 PDF，都在[自己的沙箱行程](security.md)裡解析。

| 名稱 | 預設值 | 作用 |
| :--- | :--- | :--- |
| `PDF_TIMEOUT` | 30 | 解析行程處理一頁最多幾秒；超過就結束它，該頁回 503 |
| `PDF_MAX_MEMORY_MB` | 1536 | 解析行程可用的記憶體，另計於工作行程之外；超過的處理同上。0 表示不限 |

### MLX OCR 服務

Apple Silicon 原生 MLX BF16 VLM 服務（`services/mlx-ocr/`，`paddleocr-vl` 與 `uzhi-ocr`）。

| 名稱 | 預設值 | 作用 |
| :--- | :--- | :--- |
| `MLX_OCR_PORT` | 8004 | 服務的本機埠 |
| `MLX_OCR_QUEUE` | 16 | 可等待的請求數 |
| `MLX_OCR_JOB_TIMEOUT` | 300 | 卡住的推論幾秒後結束。閘道等待時間是這個值與 600 的較大者 |
| `MLX_OCR_QUEUE_MAX_WAIT` | 100 | 同 `OCR_QUEUE_MAX_WAIT`，用於 MLX 模型 |
| `MLX_OCR_MAX_BODY_MB` | 32 | 單一請求內文上限 |
| `MLX_OCR_BODY_BUDGET_MB` | 1024 | 服務同時握著的請求內文總量；0 為不限 |
| `MLX_OCR_MAX_MEGAPIXELS` | 50 | 影像像素上限 |
| `MLX_OCR_MAX_TOKENS` | 2048 | 單頁輸出 token 上限 |
| `MLX_OCR_MODEL_DIR` | `models/paddleocr-vl-1.8-bf16` | 模型權重目錄 |
| `MLX_OCR_UZHI_MODEL_DIR` | `models/uzhi-ocr-luma-3.1` | `uzhi-ocr` 模型權重目錄 |

### 文件 API

見[文件 API](documents-api.md)。

| 名稱 | 預設 | 作用 |
| :--- | :--- | :--- |
| `DOCUMENTS_MAX_MB` | 50 | 單一檔案上限 |
| `DOCUMENTS_MAX_PAGES` | 200 | 單一工作頁數上限 |
| `DOCUMENTS_MAX_ACTIVE_JOBS` | 20 | 每個呼叫者未完成的工作數 |
| `DOCUMENTS_MAX_QUEUED_JOBS` | 100 | 全部未完成的工作數 |
| `DOCUMENTS_TTL_HOURS` | 24 | 完成後保存幾小時 |
| `DOCUMENTS_RECORD_DAYS` | 1825 | [刪除紀錄](documents-api.md#刪除紀錄)保存幾天 |
| `DOCUMENTS_DIR` | `~/Library/Application Support/macos-ai-gateway/documents` | 工作資料庫與上傳檔；服務啟動時排除在 Time Machine 備份之外 |
| `DOCUMENTS_GATEWAY_URL` | `GATEWAY_URL` | 服務向哪個閘道查金鑰 |

## 各機器共用的檔案

| 檔案 | 內容 |
| :--- | :--- |
| `config/defaults.env` | `settings.env` 的所有設定與預設值 |
| `gateway/config.yaml` | 模型清單與閘道行為：不重試、不冷卻、不記訊息內容、錯誤文字不入庫、用量留 90 天 |
| `services/<name>/service.env` | 服務的本機埠取自哪個設定 |
| `deploy/cloudflared.example.yml` | Cloudflare Tunnel 的 ingress 規則範本 |
| `deploy/wireproxy.example.conf` | WireGuard 的設定檔範本 |

## 腳本

| 指令 | 做什麼 |
| :--- | :--- |
| `scripts/setup.sh` | 依 lockfile 安裝閘道與服務、建密鑰與資料庫；可重跑 |
| `scripts/service.sh install` | 寫入並啟動各 LaunchAgent |
| `scripts/service.sh status` | 工作狀態、服務健康與閘道 readiness |
| `scripts/service.sh restart` | 重啟運行中的工作 |
| `scripts/service.sh uninstall` | 移除 LaunchAgent；加 `--documents` 連同文件 API 的上傳檔與結果一起刪除 |
| `scripts/update.sh` | 拉 CI 通過的新版、備份、套用、冒煙測試，失敗退回 |
| `scripts/healthcheck.sh` | 等服務就緒，每個引擎實際辨識一次；FileVault 沒開、文件會進 Time Machine、機器會睡眠或 PostgreSQL 不驗密碼時提出警告（不算失敗） |
| `scripts/backup.sh` | 備份資料庫，輪替舊備份與過大紀錄 |
| `scripts/update.sh --release` | 只部署最新且有可信簽章的版本標籤，其餘同 `update.sh`；供 `update` 工作使用 |
| `scripts/release.sh v1.2.3 [帳號@伺服器]` | 在開發機簽章並[發布 `main` 最新的提交](operations.md#發布版本)；指定伺服器就立刻部署並回報結果 |
| `services/<name>/run.sh`、`gateway/run.sh` | 前景執行，除錯用 |
| `scripts/wireguard.sh` | 前景執行 WireGuard；加 `--check` 只檢查設定檔 |
| `scripts/documents-key.sh` | 發一把或授權一把能用文件 API 的金鑰 |
| `services/<name>/smoke.py <埠>` | 每個引擎實際推論一次 |
| `services/redact/evaluate.py` | 量去識別化的[召回率](redact-spec.md#召回率)：`generate` 產生虛構個資的頁面，`score` 逐類計分 |
| `services/ocr/fetch.sh` | 下載固定版本的 PP-OCRv6、方向、版面、表格、SikaDeer-Flash 與 SikaDeer-OCR 模型並核對雜湊，少一個就失敗；`setup.sh` 會呼叫 |
| `services/mlx-ocr/fetch.sh` | 下載 PaddleOCR-VL 與 Uzhi-OCR 模型（未固定版本，也不核對雜湊）；`setup.sh` 會呼叫 |
| `services/ocr/bench.py` | 壓測：`bench.py <模型> <影像>... -c 併發 -n 請求數` |
| `services/ocr/client.py` | 呼叫範例：`client.py <模型> <影像或 PDF> [task]` |

`bench.py`、`client.py` 需要 `client` 相依群組（`uv run --project services/ocr --group client python …`），讀 `OCR_API_KEY`（必填）與 `OCR_BASE_URL`（預設 `http://127.0.0.1:4000/v1`）。

## 埠

| 預設埠 | 服務 | 監聽 |
| :--- | :--- | :--- |
| 4000 | LiteLLM Proxy 與管理介面 | `GATEWAY_HOST` |
| 8001 | OCR 服務 | 固定 `127.0.0.1` |
| 8002 | 去識別化服務 | 固定 `127.0.0.1` |
| 8004 | MLX OCR 服務（`paddleocr-vl`、`uzhi-ocr`） | 固定 `127.0.0.1` |
| 5432 | PostgreSQL | 依 PostgreSQL 設定 |
| 每次啟動挑一個沒人用的 | WireGuard 通道的狀態，給 `scripts/wireguard_watch.py` 讀 | 固定 `127.0.0.1` |

## Keychain 項目

| 名稱 | 誰建立 | 用途 |
| :--- | :--- | :--- |
| `LITELLM_MASTER_KEY` | `setup.sh` | 管理 API |
| `LITELLM_SALT_KEY` | `setup.sh` | 加密資料庫裡的憑證；另外備份 |
| `LITELLM_UI_PASSWORD` | `setup.sh` | 初始帳號密碼 |
| `LITELLM_DATABASE_URL` | `setup.sh` | 資料庫連線字串 |
| `HF_TOKEN` | 你自己 | 只有下載權重時用 |
| `WIREGUARD_PRIVATE_KEY` | 你自己 | 這台 Mac 的 WireGuard 私鑰，只有用 WireGuard 時才有 |

## 檔案位置

| 路徑 | 內容 |
| :--- | :--- |
| `~/macos-ai-gateway/` | 程式與設定（git） |
| `~/macos-ai-gateway/models/` | 權重，不進版控 |
| `~/macos-ai-gateway/var/` | 執行時產生的檔案，不進版控；開啟 GPU 時 `coreml/` 放編譯好的模型（約 1.5 GB，可以刪除） |
| `~/Library/Application Support/macos-ai-gateway/` | `settings.env`、`backups/`、`documents/`（文件工作，不備份） |
| `~/Library/Logs/macos-ai-gateway/` | 每個工作一份紀錄；超過 20 MB 由備份工作輪替 |
| `~/Library/Application Support/macos-ai-gateway/allowed_signers` | 誰能簽[自動更新](operations.md#自動更新)的版本；你自己建立 |
| `~/Library/Application Support/macos-ai-gateway/wireproxy.conf` | WireGuard 的對端與位址，不含私鑰；你自己建立 |
| `~/Library/LaunchAgents/local.macos-ai-gateway.*.plist` | `service.sh` 產生的工作定義 |
| `~/.cloudflared/` | Tunnel 的 `config.yml` 與執行憑證 `<UUID>.json`；服務定義是 `~/Library/LaunchAgents/com.cloudflare.cloudflared.plist` |
