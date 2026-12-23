# 比較 OCR 服務把運算放在哪裡

[English](README.md) · **繁體中文**

在一台 Mac 上、與已安裝的服務並排跑四種配置，寫出一個結果檔：整個服務的記憶體峰值（`footprint`）、每分鐘頁數與 p95（`bench.py`），以及在已知原文的頁面上的正確率。

| 配置 | 程式 | CoreML |
| :-- | :-- | :-- |
| `cpu` | main | 關 |
| `main-gpu` | main | 開，每個 `fast` 行程各有一套 session，行程數減半 |
| `port-gpu-det` | 本分支 | 單一推論行程，偵測與辨識都在 GPU |
| `port-cpu-det` | 本分支 | 單一推論行程，辨識在 GPU，偵測在各 worker 的 CPU |

另外三種要用 `--setups` 指名才跑：`cpu-x2`（`fast` 行程加倍，給核心有餘的 Mac），以及 `port-gpu-det-threads`、`port-cpu-det-threads`（推論行程裡每個 session 一個執行緒，`coreml.parallel`）。

## 在測試主機執行

1. 在開發機 commit 後，把程式與測試頁打包。`PAGES_DIR` 內有 `pages/`（含 `gt.json`）與 `pages80/`（含 `truth.json`），都是程式產生的虛構文件，不進 git。

   ```bash
   services/ocr/comparison/make_kit.sh PAGES_DIR ocr-compare-kit.tar
   ```

2. 把 `ocr-compare-kit.tar` 複製到主機。
3. 在主機執行：

   ```bash
   mkdir -p ~/ocr-compare && tar -xf ocr-compare-kit.tar -C ~/ocr-compare && bash ~/ocr-compare/start.sh
   ```

   模型從 `~/macos-ai-gateway/models` 讀取；放在別處用 `--models` 指定。
4. 把 `~/ocr-compare/results.md` 帶回來。裡面是數字、這台 Mac 的硬體、忙碌程式的名稱與測試服務的 log 行，沒有任何從頁面讀出的文字。

需要 `uv`、`git`、15 GB 可用磁碟，以及第一次執行時 `services/ocr/uv.lock` 列出的套件（從網路或 uv 快取）。

## 它會碰到什麼

- 自己另開一個測試服務，port 8911，只聽 loopback。port、文件資料夾、CoreML 快取與 log 都和已安裝的服務分開。`settings.env` 只讀，用來知道正式 OCR 服務的 port，並觀察它的 `/health`。
- 已安裝的模型只讀不寫。完整版 SikaDeer-OCR 不載入。
- 寫入的內容都在 `~/ocr-compare`，例外是 uv 的快取、暫存檔，以及 macOS 自己為 Core ML 做的快取。
- **護欄：**記憶體壓力到 critical、可用記憶體低於 10%，或測試行程用掉超過 60% 記憶體時，只殺測試服務的行程群組。可用記憶體低於 30% 時不啟動服務。

正式服務照常運作，所以測試加重負載時它們可能變慢，它們的工作也會讓時間數字失效。

## 何時跑、怎麼重跑

時間數字只有閒置的 Mac 才算數。每個計時步驟前最多等 10 分鐘，等到 load average 低於 4、沒有其他忙碌行程、正式 OCR 服務沒有請求；等不到仍會跑，並標記該步驟。避開每日排程（備份 03:30、更新 04:30）。

同一道指令再跑一次，只重做失敗或忙碌的步驟。`--fresh` 全部重來。`--phases memory` 或 `--setups cpu,port-gpu-det` 只跑一部分。`Ctrl-C` 會停下它和它的服務。透過 SSH 時用 `nohup` 啟動，斷線才不會中止：

```bash
nohup bash ~/ocr-compare/start.sh > ~/ocr-compare/run.log 2>&1 &
```

`models/sikadeer-flash-ocr` 存在時，`flash` 階段讓 `dual` 行程載入 Flash，用 `hybrid-ocr` 讀完所有頁面。

接著 `soak` 階段在每種開啟 CoreML 的配置上反覆讀所有頁面 `--soak-minutes` 分鐘（預設 20），看記憶體會不會停止成長。

用完執行 `rm -rf ~/ocr-compare` 就全部移除。
