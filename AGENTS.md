# AGENTS.md

在 Apple Silicon Mac 上自架的 AI 閘道：LiteLLM 提供 OpenAI 相容端點與金鑰，後面接只聽本機的 OCR、MLX OCR 與去識別化服務。用 Homebrew、launchd、Keychain，不用容器。

文件索引是 [`README.md`](README.md) 與 [`README.zh-TW.md`](README.zh-TW.md)。元件與程式檔的對應見[架構](docs/zh-TW/architecture.md#元件)；模型怎麼選見 [OCR 模型怎麼選](docs/zh-TW/ocr-models.md)。

## 目錄

| 路徑 | 內容 |
| :--- | :--- |
| `gateway/` | LiteLLM 的設定與啟動腳本 |
| `services/ocr/` | OCR 服務（`:8001`）：`apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr`、`auto-ocr` |
| `services/mlx-ocr/` | MLX OCR 服務（`:8004`）：`paddleocr-vl`、`uzhi-ocr` |
| `services/redact/` | 去識別化服務（`:8002`）：`redact` |
| `lib/aigw/` | 服務共用的排隊、程序池與設定 |
| `clients/python/` | Python 客戶端 |
| `config/defaults.env` | 所有設定的名稱與預設值 |
| `scripts/` | 安裝、服務管理、更新、備份、測試 |
| `deploy/` | 對外入口的設定範本（Cloudflare Tunnel、WireGuard） |
| `docs/en/`、`docs/zh-TW/` | 文件；兩份一起改 |

## 指令

建環境照[快速上手](docs/zh-TW/getting-started.md)。前景執行時每支各開一個終端機：

```bash
services/ocr/run.sh
services/redact/run.sh
services/mlx-ocr/run.sh
gateway/run.sh
```

推送前跑測試與型別檢查：

```bash
scripts/test.sh
```

它跑四組 `unittest`（`tests/`、`services/ocr/tests`、`services/redact/tests`、`services/mlx-ocr/tests`）再跑 `scripts/typecheck.sh`。服務已啟動時，`scripts/test.sh --live` 另外跑每個服務的冒煙測試。各改動範圍還要手動驗什麼，見[改完要驗什麼](docs/zh-TW/development.md#改完要驗什麼)。

## 改動時要守的事

- **PR 的 CI 只跑 `lint`**。綠燈不代表測試過了，推送前在本機跑 `scripts/test.sh`。改到安裝腳本、launchd 或 `gateway/config.yaml` 時，合併前另外執行 `gh workflow run ci.yml --ref <分支>`。
- **文件與程式同一個提交**，`docs/en/` 與 `docs/zh-TW/` 一起改；索引是兩份 README。操作步驟只寫在本 repo 的文件。
- **改了 `/v1/documents` 或 OCR 服務 `/v1/ocr` 的欄位或路徑**，重產 OpenAPI（`uv run --project services/ocr python services/ocr/export_openapi.py`），並更新 `docs/postman/` 的集合。MLX OCR 的端點不在這份匯出裡。
- **服務只聽 `127.0.0.1`**，本身沒有完整的認證；對外一律經閘道，入口是 Cloudflare Tunnel 或 WireGuard。
- **不把密鑰放進 repo 或 CI**。密鑰在 Keychain。
- **範例與測試只用虛構資料**。輸入與辨識結果不寫進日誌。`testset/` 不進版控，只讀。
- **架構圖改 `docs/assets/` 的 `.yml` 再重畫**，不直接改 PNG。
- **升級 LiteLLM 前先看[升級說明](docs/zh-TW/development.md#升級-litellm)**，有已知的惡意版本與漏洞版本。
- **新增服務或 OCR 引擎**照[開發](docs/zh-TW/development.md#新增服務)的步驟。`paddleocr-vl` 與 `uzhi-ocr` 在 `services/mlx-ocr/`，不是 `services/ocr/worker.py` 的 `MODELS`。
- **`auto-ocr` 會呼叫 `:8004` 的 `paddleocr-vl`**；該服務沒起來時退回 `pp-ocr`。升級後整頁文字由 VLM 改寫。
- **HEIC**：OCR 服務的 Chat Completions 與單張影像的 `/v1/ocr` 用 macOS ImageIO 解碼。文件 API、去識別化與 MLX OCR 用 Pillow 白名單，不解 HEIC。
- **`services/ocr/fetch.sh` 固定 revision 並核對雜湊**；`services/mlx-ocr/fetch.sh` 沒有固定版本，也不核對雜湊。
- **shellcheck 涵蓋** `scripts/*.sh`、`services/ocr/*.sh`、`services/ocr/examples/*.sh`、`services/redact/*.sh`、`services/mlx-ocr/*.sh`、`gateway/run.sh`。

## 提交與發布

- `main` 不能直接推送：開分支與 PR，`ci` 通過後合併。
- 伺服器自己拉取部署，只執行 `scripts/update.sh`；不裝 self-hosted runner。
- `v*` 標籤推上去後不能改也不能刪，見[發布版本](docs/zh-TW/operations.md#發布版本)。
