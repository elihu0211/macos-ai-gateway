# macos-ocr-gateway

OpenAI-compatible local OCR gateway for Apple Silicon Macs: Apple Vision and [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr) behind [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy).

在 Apple Silicon Mac 上自建繁體中文 OCR 服務。影像留在本機，呼叫端用 OpenAI SDK，以 `model` 參數選引擎。

```mermaid
flowchart LR
  C["呼叫端<br/>OpenAI SDK"] -->|"4000 埠"| L["LiteLLM Proxy"]
  L -->|"8001 埠"| W["FastAPI worker"]
  W -->|"apple-vision"| V["Apple Vision"]
  W -->|"sikadeer-ocr"| S["SikaDeer-OCR 整張辨識"]
  W -->|"hybrid-ocr"| B["Apple Vision 找行框"]
  B --> R["SikaDeer-OCR 逐行辨識"]
```

| 模型 | 做法 | 適用 | 代價 |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision 直接輸出各行文字 | 印刷頁、螢幕截圖、清晰公文 | 不必下載模型；手寫容易讀錯 |
| `sikadeer-ocr` | 整張影像交給 SikaDeer-OCR | 臺灣手寫單據、表單欄位抽取 | 權重約 2.5 GB、記憶體預留 8 GB 以上；長邊縮到 1280 px |
| `hybrid-ocr` | Vision 找行框，SikaDeer-OCR 逐行重讀 | 大尺寸整頁、手寫與印刷混排 | 同樣要載入 SikaDeer 權重；Vision 沒框到的字不會出現 |

> [!IMPORTANT]
> 長邊超過 1280 px 的整頁文件請用 `hybrid-ocr`。`sikadeer-ocr` 整張辨識會把影像縮小、也不做逐行複查，實測在密排頁讀錯多處數字且沒有任何標記；同一頁逐行讀則沒有讀錯。

實測範圍是 SikaDeer-OCR 倉庫的範例圖（含手寫與表單）加一頁合成密排文件（查證於 2026-12）。用在自己的單據前，請拿實際樣本驗收。

## 需求

- Apple Silicon Mac
- [uv](https://docs.astral.sh/uv/)（Python 3.13 由它取得）
- Hugging Face 帳號（SikaDeer-OCR 權重要申請；只用 `apple-vision` 不需要）

## 安裝

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git
cd macos-ocr-gateway
uv sync
uv tool install --python 3.13 "litellm[proxy]==1.114.1"
```

產生 LiteLLM 主金鑰，存進 Keychain：

```bash
printf 'add-generic-password -a "%s" -s LITELLM_MASTER_KEY -U -w "sk-%s"\n' "$USER" "$(openssl rand -hex 32)" | security -i
```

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

## 啟動

第一個終端機跑 worker：

```bash
uv run uvicorn worker:app --host 127.0.0.1 --port 8001
```

第二個終端機跑 LiteLLM：

```bash
LITELLM_MASTER_KEY="$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)" litellm --config litellm_config.yaml --host 127.0.0.1 --port 4000
```

## 呼叫

```bash
export OCR_API_KEY="$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)"
uv run --group client python client.py apple-vision receipt.jpg
uv run --group client python client.py sikadeer-ocr form.jpg kv
uv run --group client python client.py hybrid-ocr slip.jpg
```

走 `/v1/chat/completions`，每個請求放一張 base64 data URI 影像。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` | 選引擎 |
| `task`（放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | 只有 `sikadeer-ocr` 使用 |
| `response_format` | `{"type": "json_object"}` | 回傳每行座標與信心 |
| `stream` | 不支援 | 回 400 |

輸出中的 `⟦解碼器|CTC⟧` 與 `⟦值|?⟧` 是要人工覆核的地方。沒被標記不代表一定正確。`kv` 的 `bbox` 是 0–999 的相對座標。

## 安全

- LiteLLM 預設聽所有網路介面，`--host 127.0.0.1` 要寫。要開給區網時只改 LiteLLM；worker 沒有驗證，維持 `127.0.0.1`。
- LiteLLM 版本固定寫死。1.82.7、1.82.8、1.107.0 是[惡意版本](https://github.com/advisories/GHSA-92x9-889m-jgmw)；升級前先看[安全公告](https://github.com/BerriAI/litellm/security/advisories)（查證於 2026-12）。
- worker 只接受內嵌的 data URI，不代抓遠端網址。

## 限制

- 不支援 HEIC，先用 `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` 轉檔。
- Apple Vision 的信心只有 0.3、0.5、1.0 三檔，不能拿固定門檻判斷對錯。
- Apple Vision 在 `zh-Hant` 設定下仍可能輸出簡體或異體字形。
- SikaDeer-OCR 常把全形標點輸出成半形，比對前做 NFKC 正規化。
- SikaDeer-OCR 不支援注音，直排文字錯字較多。

## 授權

本倉庫的程式以 [MIT License](LICENSE) 釋出。相依套件依各自授權；SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。
