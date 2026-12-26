# 故障排除

[English](../en/troubleshooting.md) · **繁體中文**

從看到的症狀找原因。日誌在 `~/Library/Logs/macos-ai-gateway/`：`ocr.log`、`redact.log`、`mlx-ocr.log`、`gateway.log`、`backup.log`。

## 安裝與啟動

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| `error: PostgreSQL does not answer on port 5432` | 服務沒啟動，或用了別的埠 | `brew services start postgresql@18`；別的埠在 `settings.env` 設 `PGPORT` |
| `error: launchd cannot read Documents, Desktop or Downloads` | macOS 隱私保護 | 把專案移到例如 `~/macos-ai-gateway`，重跑 `scripts/setup.sh` |
| `service.sh install` 出現 `Bootstrap failed` | 該帳號沒有登入圖形介面 | 用螢幕共享登入後再執行 |
| `User interaction is not allowed` | SSH 裡 Keychain 鎖著 | `security unlock-keychain` |
| `error: database litellm exists but the Keychain has no LITELLM_SALT_KEY` | 換了帳號或刪過項目 | 照[換一台機器](operations.md#換一台機器)放回原值 |
| 閘道一直重啟 | 啟動時連不上資料庫 | 啟動 PostgreSQL，launchd 會自己重試 |
| `/ui` 回 404 | 裝到沒附 Admin UI 的 LiteLLM 版本 | 用鎖檔的版本重跑 `scripts/setup.sh` |
| 下載權重回 401 或 403，或出現 `… was not downloaded, and the OCR service needs it` | 模型頁還沒同意條款，或 token 不能讀 gated repo | 照[部署第 5 步](deploy-server.md#5-取得模型授權)同意條款、重建 token，再跑一次 `services/ocr/fetch.sh` |
| 手動用 `pg_ctl` 啟動 PostgreSQL 失敗：`postmaster became multithreaded during startup` | 沒有有效的 locale | 用 `brew services start postgresql@18`（它會設 `LC_ALL`），或啟動前自己設 `LC_ALL` |
| 在管理介面加模型出現 `Set 'STORE_MODEL_IN_DB='True'`，或以前加的模型不見了 | 模型只從 `gateway/config.yaml` 載入 | 不要照訊息設環境變數；[在開發端改這個檔案](operations.md#改設定)，再更新伺服器 |
| 重開機後服務沒回來 | 沒有人登入 | 見[伺服器部署](deploy-server.md#2-決定重開機後怎麼恢復) |
| `/health` 回 503、有一組是 `failed`，日誌有 `worker failed to start: …` | 工作程序啟動時載入模型失敗 | 服務會自己換新程序再試兩次（隔 5 秒、30 秒），日誌是 `starting the worker process again`。一直停在 `failed` 就依 `worker failed to start:` 後面的原因處理，再執行 `scripts/service.sh restart` |
| 設了 `OCR_COREML=true` 時，第一次啟動比較久，較舊的 Mac 可能要一兩分鐘，這段時間送出的請求可能逾時 | Core ML 要把偵測的 3 種頁面大小與讀取器 A 的 6 種寬度各編譯一次；這時 `/health` 的該行程池顯示 `loading` | 等 `ocr.log` 出現 `CoreML: det on the GPU for 3 of 3 shapes` 與 `CoreML: rec on the GPU for 6 of 6 shapes` 再重試。一個請求最多等 300 秒，冒煙測試的也一樣，`HEALTH_TRIES` 改變不了：行程池還在載入時 `/health` 就已經回應。編譯好的形狀留在 `var/coreml`，再試一次會比較快，之後的啟動直接讀它 |
| 設了 `OCR_COREML=true` 後機器大量 swap，或工作行程被終止 | 推論行程約占 9 GB，在 `coreml:` 多列形狀或加大批次會更多（用 `footprint` 看；常駐記憶體看不到 GPU 記憶體） | 在 `settings.env` 調低 `OCR_FAST_WORKERS` 與 `OCR_DUAL_WORKERS`（3 個 `fast` 行程每分鐘讀的頁數和 9 個相差不多），或移除 `OCR_COREML`，再執行 `scripts/service.sh restart` |
| `ocr.log` 出現 `CoreML: … stays on the CPU` 或 `no CoreML provider` | 某個形狀編譯失敗，或這版 ONNX Runtime 沒有 Core ML provider | 那部分改由 CPU 做，結果有效只是慢；刪掉 `var/coreml` 重啟可重建，設 `OCR_COREML=false` 則不再嘗試 |

## 從其他機器呼叫

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 憑證錯誤，或 Python 客戶端的 `Untrusted` | 途中有防火牆在做 SSL 檢查，或主機名超過一層子網域、憑證沒有涵蓋 | 在呼叫端[看憑證是誰簽的](security.md#3-怎麼確認拿到的是真的憑證)，是企業的 CA 就請 IT 把這台主機排除在解密之外；主機名改成 `ai.example.com` 這種一層的。不要關掉憑證驗證 |
| 403，內容是 `error code: 1010` | Cloudflare 的 Browser Integrity Check 擋下呼叫端的 User-Agent，例如 Python `urllib` 的預設值 | [對這個主機名關閉它](deploy-server.md#cloudflare-的設定)，或讓程式送自己的 `User-Agent` |
| `cloudflared` 一直重啟，紀錄是 ``use `cloudflared tunnel run` to start tunnel`` | `cloudflared service install` 產生的服務定義少了 `tunnel run` | [補上兩個參數](deploy-server.md#設成常駐服務) |
| 從對外位址開 `/ui` 得到 404 | Tunnel 只公開呼叫路徑 | 用 [SSH tunnel](deploy-server.md#8-發金鑰) 連 4000 埠 |
| `wireguard` 一直重啟 | `wireguard.log` 最後一行會寫原因：缺設定檔、程式或金鑰，或 `Endpoint` 的主機名查不到 | 照訊息修正，用 `scripts/wireguard.sh --check` 確認 |
| `wireguard` 是 `running`，但從對端連不到；`wireguard.log` 一直出現 `Handshake did not complete` | 對端沒有回應：公鑰或 `Endpoint` 不對，或 UDP 被防火牆擋下 | 核對兩端的公鑰與埠，確認對端防火牆放行該 UDP 埠、這台 Mac 的網路放行往外的 UDP |
| `wireguard.log` 每隔幾分鐘出現一行 `starting again` | 沒有任何對端回應，所以重啟再試 | 同上一列。對端是刻意停著時不用處理 |
| 有 `Received handshake response`，但從對端連不到 VPN 位址 | 兩端的 VPN 位址對不上 | 一端的 `Address` 要列在另一端的 `AllowedIPs` |
| 經 WireGuard 的呼叫沒有回應，直到逾時 | 閘道停著 | `scripts/service.sh status` 看 `gateway`；[為什麼不是立刻失敗](deploy-server.md#使用時要知道) |
| 經 Cloudflare 得到 524 | 125 秒內沒有回應 | 改用[文件 API](documents-api.md)、送小一點的頁面，或降併發 |

## 呼叫時的狀態碼

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 400 `image_url must be an inline data:...;base64, URI` | 給了網址 | 改傳 base64 data URI |
| 400 `cannot decode image` | 檔案損壞；或格式不在該路徑接受的清單裡。OCR 服務的 Chat Completions 與單張影像 `/v1/ocr` 接受 PNG、JPEG、TIFF、WebP、BMP、HEIC。去識別化與 MLX OCR 只接受前五種，錯誤文字寫 `PNG, JPEG, TIFF, WebP or BMP` | HEIC 走去識別化或 MLX OCR 時：`sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |
| 401 | 金鑰錯或過期 | 在管理介面查虛擬金鑰 |
| 403 `not available for this API key` | 金鑰沒有該模型權限，或 `model` 拼錯 | 改金鑰的模型清單；名稱是 `apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr`、`auto-ocr`、`paddleocr-vl`、`uzhi-ocr`、`redact` |
| 400 `Invalid model name passed in` | `model` 拼錯，而金鑰沒有限定模型（含 master key） | 修正名稱 |
| `/v1/ocr` 的 `task`、`dpi`、`char_boxes` 沒有作用，也沒有報錯 | 放在請求最外層，被閘道丟掉 | 放進 [`extra_body`](api.md#送什麼) |
| `/v1/ocr` 讀到的是下一頁 | 經閘道的 `pages` 從 0 起算 | 頁碼減 1；[文件 API](documents-api.md) 才從 1 起算 |
| 400 `invalid provider: openai` | 用 `redact` 呼叫 `/v1/ocr` | 去識別化用 [Chat Completions](redact-api.md) |
| 413 `… pages; this endpoint reads up to …` | 超過 `/v1/ocr` 一次的頁數 | 用 `pages` 分批，或改用文件 API |
| 415 `not a PDF, PNG, …` | `/v1/ocr` 或文件 API 收到其他格式或損壞的檔案；文件 API 的 HEIC 也回這個 | 轉成支援的格式 |
| 413 `request body larger than 32 MB` 或 `image larger than 50 megapixels` | 超過上限 | 縮小或切分影像 |
| 429 `request bodies already take …` | 處理中的請求內文加起來到了 `OCR_BODY_BUDGET_MB` 或 `REDACT_BODY_BUDGET_MB` | 退避重送、縮小影像或降併發；記憶體有餘就調高設定 |
| 429 `Rate limit exceeded for api_key …` | 金鑰到了同時請求數或每分鐘請求數的上限，訊息會寫是哪一個 | 呼叫端降併發，或在管理介面調高那把金鑰的上限；新金鑰的預設值是[設定](configuration.md#閘道與存取) |
| 管理介面 **Logs** 頁看不到失敗請求的錯誤文字 | 刻意不存進資料庫 | 用請求的時間在 `gateway.log` 裡找 |
| 429 `queue full` | 超過處理能力 | 呼叫端退避重送或降併發；長期不足見[調整併發](operations.md#調整併發) |
| 503 `Worker at capacity` | 閘道手上已有 `GATEWAY_MAX_REQUESTS` 件請求；還在上傳的呼叫端看到的可能是斷線 | 呼叫端降併發；記憶體夠就調高[這個設定](configuration.md#閘道與存取) |
| 503 `model files missing in …` 或 `model weights missing at …` | 訊息裡那個資料夾沒有權重 | OCR 服務跑 `services/ocr/fetch.sh`，MLX OCR 跑 `services/mlx-ocr/fetch.sh`，再重啟 |
| 503 `worker process exited and was restarted` | 多半是記憶體不足 | 重送；一再發生就降低 `OCR_DUAL_WORKERS`、`OCR_FAST_WORKERS` |
| 503 `worker process timed out and was restarted` | 工作超過 `OCR_JOB_TIMEOUT` | 找出呼叫端是哪一頁造成；確屬正常就調高逾時 |
| 503 `worker process took too much memory and was restarted` | 那一頁需要的記憶體超過[每個程序的上限](configuration.md#ocr-服務)；很小的檔案也能做成展開後有好幾 GB | 找出呼叫端是哪一頁造成。日誌的 `worker process takes … MB` 有用量：確屬正常就調高上限；每一頁都失敗也要調高，因為模型也算在內 |
| 500 `the job failed (…)` | 工作遇到沒預料到的錯誤 | 日誌的 `job failed:` 有錯誤類型與程式位置；訊息可能引用頁面內容，所以不記 |
| 日誌出現 `the file of document … could not be deleted` 或 `half an upload, …, could not be deleted` | 磁碟拒絕刪除上傳檔，服務每分鐘再試 | 檢查 `DOCUMENTS_DIR` 裡 `files` 或 `incoming` 中該檔案或資料夾的擁有者、權限與旗標（`ls -lO`） |
| 所有請求 503，`/health/readiness` 也是 503 | 資料庫中斷 | 啟動 PostgreSQL，幾秒內自己恢復 |

## 辨識結果

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| 手寫讀得很差 | 用了 `apple-vision` | 改 `hybrid-ocr`；連筆仍差時試 `sikadeer-ocr`，或[微調](../../services/ocr/docs/ARCHITECTURE.md#8-微調) |
| `hybrid-ocr` 漏掉某些字 | 偵測沒框到 | 改 `sikadeer-ocr` 對照 |
| `hybrid-ocr` 的 `escalated` 一直是 0、爭議很多 | 沒有完整版權重、`full.escalate` 為 `false`，或 `full` 佇列常滿 | 看 `/health` 的 `full` 與 `rejected` |
| `sikadeer-ocr` 整頁小字錯很多 | 長邊縮到 1280 px | 改 `hybrid-ocr` |
| 全形標點變半形 | 模型行為 | 比對前做 NFKC 正規化 |
| 出現簡體字 | `apple-vision` 與整頁由完整版讀的請求（`sikadeer-ocr`、`kv`）不受限制；或 `OCR_LANGUAGES` 含簡中、日文 | 改用 `pp-ocr` 或 `hybrid-ocr`，並讓 `OCR_LANGUAGES` 只含繁中與英文 |
| `finish_reason` 是 `length` | 模型輸出重複或超長 | 該頁人工覆核 |

## 文件 API

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| `403`：`this key may not use documents` | 金鑰的 `allowed_routes` 沒列文件路徑 | `scripts/documents-key.sh grant` |
| `POST` 成功但查詢回 `401` | 自訂的 `allowed_routes` 缺 `/v1/documents/*` | 同上 |
| `403`：`this key may not use hybrid-ocr` | 金鑰、使用者或團隊限定了模型 | 改 `model`，或放寬模型權限 |
| `500`：`Cannot connect to host 127.0.0.1:8001` | OCR 服務沒在跑 | `scripts/service.sh status` |
| 一直停在 `queued` | 前面還有別的工作，或服務正在載入模型 | 看 `/health` 的 `lanes` 與 `documents` |
| 輪詢回 `429` | 金鑰的 RPM 上限 | 改用 `/events` |

## 更新

| 症狀 | 原因 | 解法 |
| :--- | :--- | :--- |
| `error: the checkout has local changes` | 伺服器上改過版控檔案 | `git status` 查看；機器設定移到 `settings.env`，其他改動回開發端提交 |
| `error: local and remote histories diverged` | 本機有自己的提交或遠端改寫過歷史 | 人工確認後處理 |
| `apply failed, rolling back` | 新版起不來，或冒煙測試沒過 | 看日誌；修好推送後再更新 |
| `error: CI has not passed for …` | 該提交的 CI 還在跑、失敗或沒跑過 | 到 GitHub 的提交列表看結果；失敗就在開發端修好再推 |
| `error: cannot read the CI result …` | GitHub 連不上，或未驗證的 API 次數用完（每小時 60 次） | 稍後再試；急用見[更新](operations.md#更新)的 `REQUIRE_CI` |
