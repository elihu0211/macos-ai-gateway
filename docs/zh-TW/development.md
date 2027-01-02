# 開發

給要改這個專案或新增服務的人。元件與程式檔的對應見[架構](architecture.md#元件)。在開發機做，伺服器只執行 `scripts/update.sh`。

## 前景執行

照[快速上手](getting-started.md)建好環境後，每支各開一個終端機：

```bash
services/ocr/run.sh
```

```bash
services/redact/run.sh
```

```bash
services/mlx-ocr/run.sh
```

```bash
gateway/run.sh
```

改了 Python 程式要重啟服務。只測辨識邏輯時不必開閘道：

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/client.py apple-vision samples/hello.png
```

去識別化也一樣，只需要 OCR 與去識別化兩個服務：

```bash
OCR_API_KEY=unused OCR_URL=http://127.0.0.1:8002 python3 services/redact/examples/redact.py samples/hello.png /tmp/redacted.png
```

## 不用真權重測併發與排隊

先跑共用元件與文件工作的測試：

```bash
uv run --locked --project services/ocr python -m unittest discover -s tests
```

文件 API 的測試用假的讀取器與假的閘道跑真的 HTTP 服務，不需要權重：

```bash
uv run --project services/ocr python -m unittest discover -s services/ocr/tests
```

改了對外 API（`/v1/documents`、Chat Completions）的欄位或路徑後重產 OpenAPI，否則上面的測試會失敗；整份對外 API 的 [`gateway.yaml`](../openapi/gateway.yaml) 由 `services/ocr/openapi_gateway.py` 組成，閘道與 MLX OCR 的部分在那裡手寫。[Postman 集合](../postman/)也要一起改，`tests/test_postman.py` 會檢查每個操作都有請求：

```bash
uv run --project services/ocr python services/ocr/export_openapi.py
```

SikaDeer-OCR 倉庫的測試工具能產生隨機權重的小模型，結構與正式版相同、輸出是亂碼，足以驗排隊、429 與程序重建。在專案目錄執行：

```bash
git clone https://github.com/OpenFormosa/sikadeer-ocr /tmp/sikadeer-src
```

```bash
git -C /tmp/sikadeer-src checkout efee55f0efcf879573e4a2f77547783ec98de104
```

```bash
uv run --project services/ocr python /tmp/sikadeer-src/tests/make_tiny_release.py /tmp/sikadeer-tiny
```

```bash
SIKADEER_FULL_MODEL_DIR=/tmp/sikadeer-tiny OCR_QUEUE_FULL=2 services/ocr/run.sh
```

同時送超過 3 個 `sikadeer-ocr` 請求應看到 429。`full` 行程的 PID 寫在 `SikaDeer-OCR loaded` 那行紀錄：閒置時用 `kill -9` 結束它，它會被換掉、不影響任何請求；工作中結束，`sikadeer-ocr` 請求回 503，`hybrid-ocr` 仍回雙讀結果。`settings.env` 有同名設定時會蓋過指令列的值。

## CI 做什麼

[`ci.yml`](../../.github/workflows/ci.yml) 由 GitHub 代管的 runner 執行。**PR 只跑 `lint`**，在 Linux 上；Dependabot 的 PR 例外，三項都跑。推送到 `main`、每週排程（抓 Homebrew、runner 映像與模型主機的變動）與手動觸發，才會全部跑：

| 工作 | 內容 |
| :--- | :--- |
| `lint` | 每種觸發都跑：shellcheck、ruff（語法與 pyflakes）、actionlint |
| `test` | 人開的 PR 不跑，在 macOS 上：`scripts/test.sh`，四組 `unittest`：排隊、仲裁、部署腳本；走 HTTP 的文件 API；去識別化；MLX OCR |
| `install` | 人開的 PR 不跑，在 macOS 上：在乾淨的 Mac 上照部署步驟安裝、裝成 launchd 服務、冒煙測試、讓 `update` 工作部署一個測試用的已簽署版本、用虛擬金鑰呼叫聊天與文件 API、呼叫端斷線時閘道停止等待（`tests/test_gateway_disconnect.py`）、備份、移除 |
| `ci` | 該跑的工作都成功才成功：三項都要，PR 上則是只有 `lint`。`update.sh` 只認這一項，而且是看 `main` 上的提交，那裡三項都跑過 |

### 在自己的 Mac 上測

macOS runner 要等很久，每分鐘的費用又是 Linux 的好幾倍，所以 PR 不用它。因此 PR 綠燈只代表 `lint` 過了，不代表測試過了。推送前先跑：

```bash
scripts/test.sh
```

它用鎖定的相依跑那四組測試，接著對整個 repo 的 Python 做型別檢查（`scripts/typecheck.sh`，也可以單獨跑），和 `test` 工作跑的是同一支腳本。服務已啟動時（`scripts/service.sh install`），`scripts/test.sh --live` 還會經 `scripts/healthcheck.sh` 跑每個服務的冒煙測試。

### 編輯器的警告，與提交前的檢查

檢查器是 pyright。它的設定只有一份：repo 根目錄的 [`pyrightconfig.json`](../../pyrightconfig.json)，VS Code（Pylance）與 `scripts/typecheck.sh` 讀的是同一份：去識別化服務、共用的函式庫與客戶端用 strict，OCR 服務、MLX OCR 服務與所有測試用 standard。每個服務各是一個環境，指向自己虛擬環境的 `site-packages`，所以開著整個 repo 的編輯器，不管選了哪個直譯器，看到的都是服務看到的套件。import 被畫底線，就是那個虛擬環境還沒裝：

```bash
uv sync --project services/ocr --group client
uv sync --project services/redact
uv sync --project services/mlx-ocr
```

沒附型別的套件（pypdfium2）所需的型別宣告檔放在 `services/redact/typings/`。PyObjC 沒辦法標型別，所以它的模組是 `Any`，載入它們的 `importlib.import_module` 就是唯一說明這件事的地方。ONNX Runtime 的輸出型別是陣列、串列、字典或稀疏張量的聯集，所以都經 `pipeline/detector.py` 的 `infer()`。

要在每次提交前跑 `lint` 工作的檢查與型別檢查、每次推送前跑測試，裝一次 hook：

```bash
uv tool install pre-commit && pre-commit install
```

[`.pre-commit-config.yaml`](../../.pre-commit-config.yaml) 列出它們。工具與版本就是 `lint` 工作的，有測試保證兩邊一樣。沒通過 hook 的提交不會成立；`git commit --no-verify` 可以略過，而 pull request 的 `lint` 工作會把前三項再跑一次。

`install` 工作需要一台乾淨的機器，所以改到安裝腳本、launchd、`gateway/config.yaml` 或那個工作會動到的檔案時，合併前用手動觸發檢查：

```bash
gh workflow run ci.yml --ref <你的分支>
```

合併到 `main` 時會再全部跑一次，伺服器只部署 `ci` 通過的提交。`main` 只跑最新的提交：再合併一次，前一次還沒跑完的就取消，所以版本也只從最新的提交[發布](operations.md#發布版本)。

GitHub 的 macOS 機器不夠時，工作等 15 分鐘沒分到就會被取消，和程式無關。[`rerun-ci.yml`](../../.github/workflows/rerun-ci.yml) 會自動重跑這些工作，最多 3 次；有工作真的失敗、被人手動取消，或同一分支已有更新的執行時，不重跑。3 次都分不到，就等一段時間再手動重跑：

```bash
gh run rerun <執行編號> --failed
```

Dependabot 的 PR 通過 `ci` 與 CodeQL 後由 [`automerge.yml`](../../.github/workflows/automerge.yml) 自動 squash 合併，並在 `main` 上再跑一次 `ci`。分支上有別人推的提交時不自動合併。更新 GitHub Actions 的 PR 例外：工作流內建的權杖不能合併工作流的改動，要在 repo 的 Actions secrets 放 `AUTOMERGE_TOKEN`（fine-grained，只給這個 repo 的 Contents、Pull requests、Workflows 讀寫），沒放就停在該 PR 上等人合併。合併了服務的 `uv.lock` 之後，下次發版要先量[品質關卡](operations.md#品質關卡)。

CI 本身不需要任何密鑰，因此用 `SKIP_GATED_MODELS=1` 略過需要授權下載的兩個 SikaDeer 模型，以及 MLX OCR 的權重（這個開關只給 CI），`hybrid-ocr`、`sikadeer-ocr`、`paddleocr-vl`、`uzhi-ocr` 與會呼叫它們的 `auto-ocr` 要在自己的機器上驗。另有 CodeQL 掃描程式與工作流，Dependabot 每週為相依與 Actions 開 PR（新版要滿一週才提議）。

不在伺服器上安裝 self-hosted runner：公開倉庫的 PR 能讓它執行任意程式（[GitHub 安全指引](https://docs.github.com/en/actions/reference/security/secure-use)）。部署因此是伺服器自己拉取。

## 改完要驗什麼

自動化測試涵蓋排隊、仲裁、文件 API、去識別化、MLX OCR、部署與服務腳本，其餘依改動範圍手動驗：

| 改了什麼 | 驗什麼 |
| :--- | :--- |
| 任何改動 | `scripts/test.sh`，服務已啟動時再跑 `scripts/test.sh --live` |
| `lib/aigw/`、`pipeline/arbiter.py` | `uv run --project services/ocr python -m unittest discover -s tests` |
| `services/redact/` | `uv run --project services/redact python -m unittest discover -s services/redact/tests`，再在 OCR 服務執行中跑 `services/redact/smoke.py 8002`。改到姓名或地址偵測另跑 `services/redact/evaluate_names.py` 或 `evaluate_addresses.py` |
| `services/mlx-ocr/` | `uv run --project services/mlx-ocr python -m unittest discover -s services/mlx-ocr/tests`，服務已啟動時再跑 `services/mlx-ocr/smoke.py 8004` |
| `documents/` | 上面兩組 `unittest`，再經閘道跑一次 `services/ocr/examples/documents.py` |
| `worker.py`、`jobs.py`、`src/`、`vision.py` | 每個模型各打一張（`smoke.py 8001` 會打有權重的每一個）；併發改動另照上一節 |
| 偵測、裁切、仲裁門檻、前處理 | 用有標準答案的影像跑 `src/evaluate.py`，重量[OCR 實測](ocr-evaluation.md)的數字 |
| `gateway/`、`deploy/` | `gateway/run.sh` 起得來、免前綴模型呼叫打得通、模型白名單 ACL 生效（允許 `200`／越權 `403`）、`/api/providers` 回 `404`、`tests/test_gateway_bifrost.py` 與 `tests/test_lan.py` 通過 |
| `scripts/`、各服務的 `*.sh`、`gateway/run.sh`、`gateway/bifrost/*.sh` | `uvx --from shellcheck-py==0.11.0.1 shellcheck -S warning scripts/*.sh services/ocr/*.sh services/ocr/examples/*.sh services/redact/*.sh services/mlx-ocr/*.sh gateway/run.sh gateway/bifrost/*.sh`，改到 `update.sh` 加跑 `tests/`，再實際跑該腳本 |

## 升級 Bifrost

版本鎖定於 `gateway/bifrost/fetch.sh` 的 `VERSION`（以及可選的 `BIFROST_SHA256`）。升級步驟：

1. 更新 `gateway/bifrost/fetch.sh` 的版本號後執行 `gateway/bifrost/fetch.sh`。
2. 執行 `uv run --project services/ocr python -m unittest tests/test_gateway_bifrost.py` 確認 `config.json` 與 `Caddyfile`（含 `caddy validate`）無誤。
3. 啟動 `gateway/run.sh` 後實測 5 項契約：
   - 免前綴模型（如 `pp-ocr`）回 `200`，擴充欄位（`task: "markdown"`）與 `X-Tenant-Id` 正確送達後端；
   - 越權模型回 `403`、無效金鑰回 `401`、`/api/providers` 回 `404`；
   - `OPTIONS /v1/documents/uploads` 回 `204`（`Tus-Resumable: 1.0.0`）；
   - `var/bifrost/` 全部 SQLite 與日誌檔無任何 base64 或 OCR 輸出殘留。

## 升級 OCR 模型

函式庫版本是 `services/ocr/pyproject.toml` 裡兩個 `rev`；OCR 服務模型的權重版本和雜湊在 `services/ocr/fetch.sh`（完整版的 `full_rev` 與它的 `SHA256SUMS` 的雜湊）。`services/mlx-ocr/fetch.sh` 下載 PaddleOCR-VL 與 Uzhi-OCR，固定 revision 並核對雜湊。完整版權重 repo 的 `barbet/` 含載入時會執行的程式，換版前先看差異。改完重產鎖檔：

```bash
uv lock --project services/ocr
```

`services/ocr/src/recognizers/barbet_speed.py` 在載入時換掉了完整版 `barbet/` 的幾段程式與函式庫的生成迴圈，只讓 GPU 跑得快，輸出逐位元相同。`sikadeer-ocr` 的版本或 `full_rev` 改了之後，在已下載完整版權重的 Apple Silicon Mac 上跑 `scripts/test.sh`：`test_barbet_speed.py` 拿改過的與沒改的比對，缺權重或 GPU 時解碼器那項會跳過。

換版後重量一次[OCR 實測](ocr-evaluation.md)。

## 加一個 OCR 引擎

OCR 服務的引擎：

1. 在 `services/ocr/worker.py` 的 `MODELS` 加名稱，寫執行函式，在 `read_one` 分流。
2. 回傳至少含 `text` 的 dict。工作丟進其中一個程序池，先在對應車道佔一個位置。
3. 在 `gateway/config.yaml` 的 `model_list` 加一筆。
4. 更新 [API](api.md) 與[模型怎麼選](ocr-models.md)。

`paddleocr-vl` 與 `uzhi-ocr` 在 `services/mlx-ocr/`，照[新增服務](#新增服務)改那個資料夾，不要加進 OCR 服務的 `MODELS`。

## 新增服務

一個服務就是 `services/` 下的一個資料夾，腳本靠 `service.env` 找到它。

| 檔案 | 內容 |
| :--- | :--- |
| `service.env` | `PORT="$NAME_PORT"`，它自己的一個設定 |
| `pyproject.toml`、`uv.lock` | 自己的相依，服務之間不互相弄壞 |
| `run.sh` | 啟動在 `127.0.0.1:$PORT`；照抄 `services/ocr/run.sh` |
| `worker.py` | `GET /health`（無法工作時回 503）與它提供的 OpenAI 相容端點 |
| `smoke.py` | 接埠號參數，實際推論一次，失敗以非零結束 |

入場控管與工作程序用 `lib/aigw/queueing.py` 的 `Lane` 與 `WorkerPool`。接著：

1. 把它的設定加進 `config/defaults.env`（`NAME_PORT=8003`，沒人用的本機埠），型別加進 `lib/aigw/settings.py` 的一個群組，兩者都寫進[設定](configuration.md)頁。服務用 `load()` 讀取。
2. 在 `gateway/config.yaml` 加它的模型，`api_base` 用 `gateway/run.sh` 匯出的變數。
3. 執行 `scripts/setup.sh` 與 `scripts/service.sh install`。
4. 提供的路徑不是 chat completions（例如 `/v1/embeddings`）時，在 `deploy/cloudflared.example.yml` 的 `path` 加上該路徑，伺服器上的 `~/.cloudflared/config.yml` 也要改。

## 發佈到伺服器

GitHub 不接受直接推送到 `main`：開 PR，`ci` 通過、且 CodeQL 沒有找到錯誤與高風險以上的安全警告後合併。等 `main` 上的 `ci` 也通過，再到伺服器執行 `scripts/update.sh`；開了自動更新的伺服器則等你[發布版本](operations.md#發布版本)。`v*` 標籤推上去後不能改也不能刪。文件和它描述的程式在同一個提交裡改。

索引是 `README.md`。文件在 `docs/zh-TW/`，只寫繁體中文。架構圖由 `docs/assets/` 的 `.yml` 畫出，改規格再重畫。
