# AGENTS.md

Apple Silicon Mac 上自架的 AI 閘道：單一零相依原生 Go 閘道（`gateway/main.go` → `var/gateway-native`，`:4000`）提供標準 OpenAI 相容端點、虛擬金鑰與模型 ACL，後面是 OCR（`:8001`）、去識別化（`:8002`）與 MLX OCR（`:8004`）服務。macOS 原生：Homebrew、launchd、Keychain、uv，不用容器、不用資料庫。

## 指令

```bash
scripts/test.sh                      # 四組單元測試與型別檢查，推送前跑
scripts/test.sh --live               # 服務已啟動時，另跑冒煙測試
gh workflow run ci.yml --ref <分支>  # 完整 CI（test、install）
```

- PR 上的 `ci` 只跑 `lint`（含 `go test`），綠燈不代表全部 macOS 測試過了。改到安裝腳本、launchd 或 `gateway/`，合併前手動觸發完整 CI。
- 各 `run.sh` 不吃參數，`--help` 也會啟動真的服務：要知道行為就讀檔。
- 伺服器更新時，是舊版 `scripts/update.sh` 執行新腳本，CI 兩邊都是新版：改 `update.sh`、`setup.sh`、`service.sh` 或 `healthcheck.sh`，合併前拿改動前的 `update.sh` 跑新腳本。
- 各改動範圍要手動驗什麼：[改完要驗什麼](docs/zh-TW/development.md#改完要驗什麼)。

## 一起改

| 改了什麼 | 同一個提交也改 |
| :--- | :--- |
| 行為或操作步驟 | `docs/zh-TW/`；步驟只寫在本 repo |
| 對外 API 的欄位或路徑 | 重產 OpenAPI（`uv run --project services/ocr python services/ocr/export_openapi.py`；閘道與 MLX OCR 的部分手寫在 `services/ocr/openapi_gateway.py`）、`docs/postman/`、`docs/zh-TW/integration-spec.md` |
| 路由、行程或模組 | 每一份架構圖：`docs/assets/*.yml`（重畫 PNG，指令在檔頭）、`docs/` 裡的 Mermaid、`services/ocr/docs/ARCHITECTURE.md` |

## 設計原則

- 文件、程式註解與 OpenAPI 說明只寫繁體中文，一份；不加英文版。
- 量測有效的改進直接啟用，用判斷條件把關，不做成選項。
- 收緊限制只針對一般金鑰與第三方，主金鑰、Admin UI 與本機開發照常；能遮掉欄位就不擋整條路徑。

## 界線

- 服務只聽 `127.0.0.1`，本身沒有完整的認證；對外一律經閘道，入口是 Cloudflare Tunnel、WireGuard 或內部 HTTPS（Caddy）。
- **閘道架構紅線**：`gateway/main.go` 永遠維持 < 600 行的薄型原生反向代理（只做驗證、模型 ACL、標準契約、串流直通、零停機 `SIGHUP` 重載金鑰與零內文存取日誌）。若未來需要接多雲 LLM、token 計費與配額、多團隊自助發金鑰 UI 或多機分散式路由，直接整層換成 CNCF Envoy AI Gateway，不在 `gateway/main.go` 內自製平台。
- 密鑰放 Keychain，不進 repo 或 CI。
- 範例與測試用虛構資料；輸入與辨識結果不寫進日誌；`testset/` 只讀。
- 下載模型固定 revision 並核對雜湊，照現有的 `fetch.sh`。

## 先讀再動

| 要做什麼 | 先讀 |
| :--- | :--- |
| 建環境、前景執行 | [快速上手](docs/zh-TW/getting-started.md)、[前景執行](docs/zh-TW/development.md#前景執行) |
| 找元件對應的程式 | [架構](docs/zh-TW/architecture.md#元件) |
| 動金鑰、對外入口、接受的格式與上限 | [安全](docs/zh-TW/security.md)、[管理員手冊](docs/zh-TW/admin-manual.md) |
| 選模型，或改 `auto-ocr` 何時交給 VLM | [OCR 模型怎麼選](docs/zh-TW/ocr-models.md) |
| 升級 OCR 模型 | [升級 OCR 模型](docs/zh-TW/development.md#升級-ocr-模型) |
| 新增引擎或服務（`paddleocr-vl`、`uzhi-ocr` 在 `services/mlx-ocr/`，不在 OCR 服務的 `MODELS`） | [加一個 OCR 引擎](docs/zh-TW/development.md#加一個-ocr-引擎)、[新增服務](docs/zh-TW/development.md#新增服務) |

## 提交與發布

- `main` 不能直接推送：開分支與 PR，`ci` 通過、且 CodeQL 沒有錯誤與高風險以上的安全警告後合併。
- 伺服器自己拉取部署，只執行 `scripts/update.sh`；不裝 self-hosted runner。
- `v*` 標籤推上去後不能改也不能刪，見[發布版本](docs/zh-TW/operations.md#發布版本)。
