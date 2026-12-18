# macos-ocr-gateway

OpenAI-compatible local OCR gateway for Apple Silicon Macs: Apple Vision and [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr) behind [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy).

在 Apple Silicon Mac 上自建繁體中文 OCR 服務。影像留在本機，呼叫端用 OpenAI SDK，以 `model` 參數選引擎。

```mermaid
flowchart LR
  C["呼叫端<br/>OpenAI SDK"] -->|"4000 埠"| L["LiteLLM Proxy"]
  L -->|"8001 埠"| W["FastAPI worker"]
  W -->|"apple-vision"| V["Apple Vision"]
  W -->|"sikadeer-ocr"| S["SikaDeer-OCR 整張辨識"]
  W -->|"hybrid-ocr"| B["Apple Vision 找行框<br/>同列相鄰框併起來"]
  B --> R["SikaDeer-OCR 逐行辨識"]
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
uv run --group client python client.py sikadeer-ocr note.jpg
uv run --group client python client.py hybrid-ocr form.jpg
uv run --group client python client.py apple-vision screenshot.png
```

走 `/v1/chat/completions`，每個請求放一張 base64 data URI 影像。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` | 選引擎 |
| `task`（放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | 只有 `sikadeer-ocr` 使用 |
| `response_format` | `{"type": "json_object"}` | 回傳每行座標與信心 |
| `stream` | 不支援 | 回 400 |

`hybrid-ocr` 的 `⟦解碼器|CTC⟧` 與 `kv` 的 `⟦值|?⟧` 是要人工覆核的地方，沒被標記不代表一定正確。

`sikadeer-ocr` 的 `text` 只跑主解碼器、不加標記：函式庫內建的逐行複查會把字距大的白底手寫行拆成單字，讀出不相干的內容。`kv` 在手寫填寫表單上常漏欄位值（回傳 `status` 為 `invalid`），`markdown`、`json` 的錯字也比 `text` 多；`kv` 的 `bbox` 是 0–999 的相對座標。

## 安全

- LiteLLM 預設聽所有網路介面，`--host 127.0.0.1` 要寫。要開給區網時只改 LiteLLM；worker 沒有驗證，維持 `127.0.0.1`。
- LiteLLM 版本固定寫死。1.82.7、1.82.8、1.107.0 是[惡意版本](https://github.com/advisories/GHSA-92x9-889m-jgmw)；升級前先看[安全公告](https://github.com/BerriAI/litellm/security/advisories)（查證於 2026-12）。
- worker 只接受內嵌的 data URI，不代抓遠端網址。

## 限制

- 不支援 HEIC，先用 `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` 轉檔。
- Apple Vision 的信心只有 0.3、0.5、1.0 三檔，不能拿固定門檻判斷對錯。
- Apple Vision 在 `zh-Hant` 設定下仍可能輸出簡體或異體字形。
- SikaDeer-OCR 常把全形標點輸出成半形，比對前做 NFKC 正規化。
- SikaDeer-OCR 不支援注音；直排的印刷文件錯字較多，上表的直書只驗過手寫短欄。

## 授權

本倉庫的程式以 [MIT License](LICENSE) 釋出。相依套件依各自授權；SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。
