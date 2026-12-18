# macos-ocr-gateway

OpenAI-compatible local OCR gateway for Apple Silicon Macs: Apple Vision and [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr) behind [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy), with its Admin UI backed by PostgreSQL. Native macOS services (Homebrew, launchd, Keychain), no containers.

在 Apple Silicon Mac 上自建繁體中文 OCR 服務。影像留在本機，呼叫端用 OpenAI SDK，以 `model` 參數選引擎；金鑰、模型與用量在 LiteLLM 的管理介面維護。全部原生執行，不用容器。

```mermaid
flowchart LR
  C["呼叫端<br/>OpenAI SDK"] -->|"4000 埠"| L["LiteLLM Proxy<br/>Admin UI"]
  A["管理者瀏覽器"] -->|"/ui"| L
  L <--> D[("PostgreSQL<br/>金鑰、模型、用量")]
  L -->|"8001 埠"| W["FastAPI worker"]
  W -->|"apple-vision"| V["Apple Vision"]
  W -->|"hybrid-ocr"| B["Apple Vision 找行框<br/>同列相鄰框併起來"]
  W -->|"sikadeer-ocr"| Q["共用佇列<br/>滿了回 429"]
  B --> Q
  Q --> M["模型程序 × N<br/>各載一份 SikaDeer-OCR"]
```

| 模型 | 做法 | 適用 | 代價 |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision 直接輸出各行文字 | 印刷頁、螢幕截圖、清晰公文 | 不必下載模型；手寫容易讀錯 |
| `sikadeer-ocr` | 整張影像交給 SikaDeer-OCR | 手寫便條、單行、直書、字距很開的字 | 權重約 2.5 GB、記憶體預留 8 GB 以上；長邊縮到 1280 px |
| `hybrid-ocr` | Vision 找行框，SikaDeer-OCR 逐行重讀 | 填寫表單、整頁密排、手寫與印刷混排 | 同樣要載入 SikaDeer 權重；Vision 沒框到的字不會出現 |

## 手寫繁體中文用哪個模型

> [!IMPORTANT]
> 只有手寫文字的影像（便條、單行、直書）用 `sikadeer-ocr`；表單與整頁密排用 `hybrid-ocr`。沒有一個模型在所有版面都最好。

下表是字元錯誤率（CER，越低越好），括號是整張一字不差的張數（查證於 2026-12）。

| 影像 | `apple-vision` | `sikadeer-ocr` | `hybrid-ocr` |
| :--- | :--- | :--- | :--- |
| 手寫單行與短文 | 8.3%（69/126） | **0.0%（126/126）** | **0.0%（126/126）** |
| 手寫直書兩欄 | 43.7%（1/8） | **0.0%（8/8）** | **0.0%（8/8）** |
| 字距極寬的翻拍 | 24.6%（4/20） | **0.0%（20/20）** | 15.7%（8/20） |
| 手寫密排整頁 | 8.0%（0/4） | 1.8%（2/4） | **0.2%（2/4）** |
| 手寫填寫表單 | 5.6%（0/12） | 15.7%（0/12） | **0.0%（12/12）** |
| 印刷密排 A4 | 0.6%（0/1） | 17.1%（0/1） | **0.0%（1/1）** |

測試影像由公開的[繁體中文手寫單字集](https://github.com/AI-FREE-Team/Traditional-Chinese-Handwriting-Dataset)（CC BY-NC-SA 4.0，本倉庫不收錄）拼成有標準答案的行、直欄、表單與整頁，翻拍是模擬的傾斜、光照不均、模糊、雜訊與 JPEG 壓縮。

**這些數字不代表你的單據**：單字拼接沒有連筆，版面與詞句是合成的，分流規則與程式修正也是在同一類樣本上訂出來的。用在正式資料前，請拿實際樣本驗收。

## 需求

- Apple Silicon Mac，[Homebrew](https://brew.sh/)
- `uv`（Python 3.13 由它取得）、`postgresql@18`、`node`（Prisma CLI 要用）
- Hugging Face 帳號（SikaDeer-OCR 權重要申請；只用 `apple-vision` 不需要）

## 安裝

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

不要放在 `~/Documents`、`~/Desktop`、`~/Downloads`：macOS 的隱私保護讓 launchd 服務讀不到。

`setup.sh` 可以重複執行，既有的金鑰與資料不會被換掉。它做四件事：

1. 依兩份鎖檔安裝相依：worker 在 `.venv`，LiteLLM 在 `gateway/.venv`，間接相依也固定。
2. 產生 Prisma client。
3. 在 Keychain 產生 `LITELLM_MASTER_KEY`、`LITELLM_SALT_KEY`、`LITELLM_UI_PASSWORD`、`LITELLM_DATABASE_URL`。
4. 建立沒有超級使用者權限的角色 `litellm` 與它擁有的資料庫，密碼只以 SCRAM 雜湊送進 SQL。

> [!IMPORTANT]
> 把 `LITELLM_SALT_KEY` 另存一份到密碼管理器。資料庫裡的模型憑證用它加密，遺失後無法解密。

### 下載 SikaDeer-OCR 權重

先到[模型頁](https://huggingface.co/OpenFormosa/sikadeer-ocr)按「同意並申請」，建一把 Fine-grained token（權限只勾「Read contents of gated repos you can access」），存進 Keychain：

```bash
read -rs "KEY?HF_TOKEN: " && echo
printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i
unset KEY
```

下載到 `models/`（已列入 `.gitignore`）：

```bash
HF_TOKEN="$(security find-generic-password -a "$USER" -s HF_TOKEN -w)" uv run hf download OpenFormosa/sikadeer-ocr --revision e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012 --local-dir models/sikadeer-ocr
(cd models/sikadeer-ocr && shasum -a 256 -c SHA256SUMS)
```

`--revision` 要固定：權重 repo 的 `barbet/` 內含載入時會執行的 Python 程式。下載後執行期不需要 token；部署到另一台 Mac 時直接複製 `models/sikadeer-ocr` 即可。透過 SSH 操作時，先執行 `security unlock-keychain` 才讀得到 Keychain。

## 併發與記憶體

做法是「多個模型程序共用一個佇列，滿了就退回」：

| 環節 | 行為 |
| :--- | :--- |
| 模型程序 | N 個，各載一份模型、一次處理一件；啟動時依序預載 |
| 排隊 | 全在忙時最多排 `OCR_QUEUE` 件（預設 32） |
| 過載 | 回 429 與 `Retry-After`；`client.py` 由 OpenAI SDK 退避重送 |
| 程序被系統結束 | 那一批回 503，pool 自動重建並重新預載 |
| `apple-vision` | 不進模型佇列；實測併發 2 就飽和，再加只拉長延遲（查證於 2026-12） |

跨請求合批沒有採用：函式庫只把縮放後格點完全相同的影像併成一批，不同尺寸的整頁併不起來。單一 `hybrid-ocr` 請求內的各行本來就合批。

N 預設依實體記憶體決定：`(GB − 16) ÷ 10`，介於 1 到 4。48 GB 的機器是 3 個：

| 用途 | 約略記憶體 |
| :--- | :--- |
| 模型程序 3 個（單一程序尖峰約 9 GB） | 27 GB |
| LiteLLM 閘道 | 1.5 GB |
| worker 前端（HTTP、Vision） | 0.6 GB |
| 系統、PostgreSQL 與餘裕 | 其餘約 19 GB |

記憶體不是吞吐的瓶頸，所有模型程序共用同一顆 GPU，塞滿記憶體不會比較快。**多開程序能提高多少吞吐還沒有用真實權重量過**，請在部署機上壓測決定：改 `OCR_WORKERS`、重啟，各跑一次，挑吞吐最高且 p95 可接受的值。

```bash
read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY
uv run --group client python bench.py hybrid-ocr sample1.jpg sample2.jpg -c 8 -n 40
```

機器專屬設定放 `~/Library/Application Support/macos-ocr-gateway/settings.env`（不進版控），改完執行 `scripts/service.sh restart`：

```bash
OCR_WORKERS=2
OCR_QUEUE=32
GATEWAY_HOST=127.0.0.1
```

## 啟動

常駐服務（開機登入後自動啟動、當掉自動重啟、每天 03:30 備份資料庫）：

```bash
scripts/service.sh install
```

```bash
scripts/service.sh status
```

除錯時改用前景執行，兩個終端機各一支：

```bash
scripts/run-worker.sh
```

```bash
scripts/run-gateway.sh
```

LaunchAgent 在**使用者登入後**才啟動（`brew services` 的 PostgreSQL 也是）。當伺服器用時要讓該帳號維持登入；開啟 FileVault 的 Mac 重開機後需要有人解鎖一次。

## 管理介面

網址 <http://127.0.0.1:4000/ui>，帳號 `admin`，密碼用這行讀出：

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

| 做什麼 | 在哪 |
| :--- | :--- |
| 發虛擬金鑰給呼叫端，限定模型、預算與期限 | Virtual Keys |
| 看每筆請求的狀態與耗時 | Logs |
| 看用量 | Usage |
| 新增模型與憑證（加密存資料庫） | Model Management |
| 使用者與團隊 | Internal Users、Teams |

`litellm_config.yaml` 裡的三個 OCR 模型在介面上唯讀；介面新增的模型存在資料庫，重啟後仍在。

`admin` 是共用的啟動帳號，介面會持續提示。改用個人帳號：

1. Internal Users → Invite User，角色選 `proxy_admin`，開邀請連結設密碼。
2. 登出，確認新帳號能登入。
3. 在 `litellm_config.yaml` 的 `general_settings` 加 `disable_env_credential_login: true`，執行 `scripts/service.sh restart`。

順序不能反：還沒有個人帳號就停用，會登不進介面（拿掉那一行重啟即可復原）。

從別台電腦管理時，用 SSH 通道，不必把服務開給區網：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

## 呼叫

```bash
read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY
uv run --group client python client.py sikadeer-ocr note.jpg
uv run --group client python client.py hybrid-ocr form.jpg
uv run --group client python client.py apple-vision screenshot.png
```

呼叫端用管理介面發的虛擬金鑰；master key 只留給管理。走 `/v1/chat/completions`，每個請求放一張 base64 data URI 影像。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` | 選引擎 |
| `task`（放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | 只有 `sikadeer-ocr` 使用 |
| `response_format` | `{"type": "json_object"}` | 回傳每行座標與信心 |
| `stream` | 不支援 | 回 400 |

`hybrid-ocr` 的 `⟦解碼器|CTC⟧` 與 `kv` 的 `⟦值|?⟧` 是要人工覆核的地方，沒被標記不代表一定正確。

`sikadeer-ocr` 的 `text` 只跑主解碼器、不加標記：函式庫內建的逐行複查會把字距大的白底手寫行拆成單字，讀出不相干的內容。`kv` 在手寫填寫表單上常漏欄位值（回傳 `status` 為 `invalid`），`markdown`、`json` 的錯字也比 `text` 多；`kv` 的 `bbox` 是 0–999 的相對座標。

## 部署與更新

git 是程式、設定、鎖檔與服務定義的唯一來源。金鑰在 Keychain，機器設定在 `settings.env`，資料在 PostgreSQL 與 `models/`。

```bash
scripts/update.sh
```

它依序做：拒絕有本機變更的工作目錄、拉取並列出新提交、備份資料庫、套用（依鎖檔安裝、重裝服務）、健康檢查；失敗就退回原版本。資料表遷移無法倒退，跨版本退回時要用備份還原。

刻意不做的兩件事：

- **不用 Argo CD、Flux 這類 GitOps 控制器**：它們對齊的是 Kubernetes 叢集。這裡是單一台 Mac，而且 macOS 上的 Linux 容器用不到 Metal 與 Apple Vision。
- **不排程自動拉取**：公開倉庫的內容一進來就在伺服器上執行，套用時機由人決定。

OCR 模型定義留在 `litellm_config.yaml`（進版控）；管理介面只用來發金鑰、管使用者與預算。

## 維運

| 要做的事 | 指令 |
| :--- | :--- |
| 看服務與資料庫狀態 | `scripts/service.sh status` |
| 更新到最新版 | `scripts/update.sh` |
| 看佇列 | `curl http://127.0.0.1:8001/health` |
| 重啟（改設定後） | `scripts/service.sh restart` |
| 立即備份 | `scripts/backup.sh` |
| 移除服務（資料與金鑰保留） | `scripts/service.sh uninstall` |

日誌在 `~/Library/Logs/macos-ocr-gateway/`。備份在 `~/Library/Application Support/macos-ocr-gateway/backups/`，保留最近 14 份；要異地保存請讓 Time Machine 或同步工具涵蓋它。

還原。換機器時，先把原本的 `LITELLM_SALT_KEY` 放進 Keychain，否則 `setup.sh` 會產生新的、舊憑證解不開：

```bash
read -rs "KEY?LITELLM_SALT_KEY: " && echo && printf 'add-generic-password -a "%s" -s LITELLM_SALT_KEY -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

接著依序執行（`postgresql@18` 是 keg-only，第一行讓 shell 找得到它的工具）：

```bash
export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"
```

```bash
scripts/service.sh uninstall
```

```bash
dropdb --if-exists litellm && scripts/setup.sh
```

```bash
pg_restore --no-owner --role=litellm -d litellm "備份檔路徑"
```

```bash
scripts/service.sh install
```

升級 LiteLLM：改 `gateway/pyproject.toml` 的版本，然後依序執行。資料表遷移在啟動時自動套用。

```bash
uv lock --project gateway
```

```bash
scripts/backup.sh && scripts/setup.sh && scripts/service.sh restart
```

## 安全

- 兩個服務只聽 `127.0.0.1`。開給區網在 `settings.env` 設 `GATEWAY_HOST=0.0.0.0`，此時金鑰與密碼以明文 HTTP 傳輸；worker 沒有驗證，永遠只聽本機。
- 請求紀錄只存用量與狀態，不存影像與辨識結果，保留 90 天。
- 資料庫中斷時一律拒絕請求（503），不放行。
- Homebrew 的 PostgreSQL 本機連線預設免密碼（`trust`）。多人共用的機器要改成 `scram-sha-256`，改完後超級使用者也要輸入密碼。
- 版本固定寫死。1.82.7、1.82.8、1.107.0 是[惡意版本](https://github.com/advisories/GHSA-92x9-889m-jgmw)；升級前先看[安全公告](https://github.com/BerriAI/litellm/security/advisories)（查證於 2026-12）。
- worker 只接受內嵌的 data URI，不代抓遠端網址。

## 已處理的坑

| 狀況 | 原因 | 本倉庫的做法 |
| :--- | :--- | :--- |
| `/ui` 回 404 | LiteLLM 1.114.x 的 PyPI wheel 沒附 Admin UI（[BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358)，查證於 2026-12） | 釘 1.113.7；`setup.sh` 檢查 UI 檔案是否存在 |
| pip 安裝後接不上資料庫 | Prisma 不在 `proxy` extra 裡 | 另裝 `extra-proxy` 並執行 `prisma generate` |
| 統計用的 view 建不起來 | LiteLLM 比對英文錯誤訊息，繁中環境的 PostgreSQL 回中文 | 只對 `litellm` 資料庫設 `lc_messages = 'C'` |
| 一次 429 或 503 之後整段時間全部被拒 | LiteLLM 會冷卻失敗的後端，而每個模型只有一個 | `disable_cooldowns: true` |

## 限制

- 不支援 HEIC，先用 `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` 轉檔。
- Apple Vision 的信心只有 0.3、0.5、1.0 三檔，不能拿固定門檻判斷對錯。
- Apple Vision 在 `zh-Hant` 設定下仍可能輸出簡體或異體字形。
- SikaDeer-OCR 常把全形標點輸出成半形，比對前做 NFKC 正規化。
- SikaDeer-OCR 不支援注音；直排的印刷文件錯字較多，上表的直書只驗過手寫短欄。

## 授權

本倉庫的程式以 [MIT License](LICENSE) 釋出。相依套件依各自授權；SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。
