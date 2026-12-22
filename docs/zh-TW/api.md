# API

[English](../en/api.md) · **繁體中文**

給寫呼叫端程式的人。介面是 OpenAI 相容的 Chat Completions：任何 OpenAI SDK 指向 `<base>/v1` 即可，在伺服器本機是 `http://127.0.0.1:4000`，其他機器用[對外公開](deploy-server.md#10-讓其他機器連入)的 `https://` 位址。OCR 用哪個模型見[模型怎麼選](ocr-models.md)；把影像上的個資塗掉見[去識別化 API](redact-api.md)。

## 端點

| 位址 | 路徑 | 金鑰 | 說明 |
| :--- | :--- | :--- | :--- |
| 閘道 `:4000` | `POST /v1/chat/completions` | 要 | 推論 |
| | `GET /v1/models` | 要 | 這把金鑰可用的模型 |
| | `/v1/documents` | 要 | 整份 PDF 的非同步辨識，見[文件 API](documents-api.md) |
| | `/ui` | 帳密 | 管理介面 |
| | `GET /health/readiness` | 否 | 含資料庫狀態 |
| | `GET /health/liveliness` | 否 | 行程是否活著 |
| OCR 服務 `127.0.0.1:8001` | `GET /health` | 否 | 工作程序與佇列；有一組啟動失敗回 503 |
| | `POST /v1/chat/completions` | 否 | 只給閘道與本機除錯 |
| 去識別化服務 `127.0.0.1:8002` | `GET /health` | 否 | 工作程序與佇列；工作程序啟動失敗回 503 |
| | `POST /v1/chat/completions` | 否 | `redact` 模型，見[去識別化 API](redact-api.md)；只給閘道與本機除錯 |

金鑰放 `Authorization: Bearer <虛擬金鑰>`。虛擬金鑰在管理介面的 **Virtual Keys** 建立，可限定模型、預算、速率與到期日。

### 服務健康狀態

```json
{"status": "ok", "fast": "ready", "dual": "ready", "full": "ready",
 "lanes": {"fast": {"slots": 4, "queue": 64, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "dual": {"slots": 2, "queue": 32, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "full": {"slots": 1, "queue": 16, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0}},
 "bodies": {"budget_mb": 2048, "used_mb": 0, "requests": 0, "rejected": 0},
 "merged_jobs": 0}
```

| 欄位 | 意義 |
| :--- | :--- |
| `fast`、`dual`、`full` | 三個行程池：`ready`、`loading`、`absent`（沒有權重）或 `failed` |
| `slots`、`queue` | 工作程序數與可等待的位置 |
| `pending`、`done`、`rejected` | 目前在服務內的數量；啟動以來完成與退回的數量 |
| `seconds` | 單一工作的移動平均耗時 |
| `bodies` | 為請求內文預留的記憶體、占用它的請求數，以及啟動以來退回的數量 |
| `merged_jobs` | 爭議行併進同一次解碼的請求數 |

## 請求

每個請求恰好一張影像，以 base64 data URI 放在 `image_url`。不抓網址。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`pp-ocr`、`hybrid-ocr`、`sikadeer-ocr` | 挑引擎（[怎麼選](ocr-models.md)） |
| `task`（OpenAI SDK 放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | `markdown`、`json`：`pp-ocr` 與 `hybrid-ocr` 用版面與表格模型組合辨識出的行，不經語言模型；`sikadeer-ocr` 由完整版整頁處理。`kv` 只限 `hybrid-ocr` 與 `sikadeer-ocr` |
| `banned_chars`（放 `extra_body`） | 字串，最長 20,000 字 | `pp-ocr`、`hybrid-ocr`（`text`、`markdown`、`json`）：所有讀取器都不寫這些字，疊加在 `OCR_LANGUAGES` 已排除的簡體字之上。用於模型會混淆的地區用字，例如臺灣的「凈」。字表由呼叫端持有，閘道不內建任何地區字表。給爭議行第三讀的解碼器是逐字生成，無法限定字表：讀法含禁字時視同沒有讀到，該行維持標記 |
| `char_boxes`（放 `extra_body`） | `true` 或 `false`（預設） | `pp-ocr`、`hybrid-ocr`（`text`、`markdown`、`json`）：加上 `lines[].chars`，見下 |
| `response_format` | `{"type": "json_object"}` | `content` 改為 JSON 字串，見下 |
| `stream` | 不支援 | `true` 回 400 |

影像格式為 PNG、JPEG、TIFF、WebP、BMP，其他格式（含 HEIC）回 400；會先依 EXIF 轉正。請求上限 32 MB，影像上限 5000 萬像素（[可調](configuration.md#settingsenv)）。

## 回應

標準的 `chat.completion`，辨識結果在 `choices[0].message.content`。

- `finish_reason` 為 `length` 代表模型輸出重複或超長，該頁要人工看。
- `usage` 的 token 數固定是 0。

### `response_format` 為 `json_object` 時

`content` 是 JSON 字串，解開後：

```json
{
  "text": "Delivery note No.2026-1219\nWeight 230 kg, checked\n覆核完成",
  "lines": [
    {"text": "Delivery note No.2026-1219", "confidence": 0.5, "bbox": [37, 44, 649, 98]},
    {"text": "Weight 230 kg, checked", "confidence": 0.5, "bbox": [37, 142, 544, 199]},
    {"text": "覆核完成", "confidence": 0.5, "bbox": [641, 143, 819, 191]}
  ],
  "model_versions": {"apple_vision": "macOS 27.3, revision 3"},
  "engine": "apple-vision",
  "width": 900,
  "height": 240,
  "seconds": 0.054
}
```

| 欄位 | 內容 | 出現在 |
| :--- | :--- | :--- |
| `text`、`engine`、`width`、`height`、`seconds` | 全文、引擎、影像尺寸、耗時 | 全部 |
| `model_versions` | 讀這一頁的模型與版本，見[模型版本](#模型版本) | 全部 |
| `lines[].text`、`confidence`、`bbox` | 單行文字、信心值、像素框 `[x0, y0, x1, y1]`（左上原點） | `apple-vision`、`pp-ocr`、`hybrid-ocr` |
| `lines[].polygon`、`vertical` | 四點多邊形、是否直書 | `pp-ocr`、`hybrid-ocr` |
| `lines[].chars` | 有 `char_boxes` 時：該行每個字一筆 `{text, confidence, polygon}`，依閱讀順序，座標是原圖的。`chars` 與該行最終的 `text` 逐字對應，不論文字來自哪個讀取器。位置由 PP-OCRv6 讀法中各字的位置沿行的多邊形切出：仲裁或解碼器換掉的字取被換掉那個字的位置，PP-OCRv6 漏掉的字與相鄰的字平分那一段（其 `confidence` 是該行的） | `pp-ocr`、`hybrid-ocr` |
| `lines[].marked`、`status`、`agreement` | 覆核標記、`agreed`／`resolved`／`review`、兩讀一致度 | `hybrid-ocr` |
| `lines[].readings` | 各讀取器的原始讀法：`pp_ocrv6`、`sikadeer_flash`（含不確定字的位置），送第三讀的行另有 `sikadeer_decoder` | `hybrid-ocr` |
| `lines[].differences` | 不一致的片段與兩邊信心 | `hybrid-ocr` |
| `review`、`escalated` | 仍需覆核的行數、送解碼器的行數 | `hybrid-ocr` |
| `decoder` | 爭議行怎麼處理：`used`、`not-needed`（沒有要送第三讀的行）、`off`、`absent`、`busy`（完整版佇列滿，爭議行保留標記）、`failed` | `hybrid-ocr` |
| `skew_degrees`、`rotation` | 前處理校正的傾斜角度；整頁轉正時逆時針轉了幾度（0、90、180、270）；`kv` 的 `bbox` 相對於轉正後的頁面 | `rotation`：`apple-vision` 以外全部 |
| `regions` | 版面區塊，依閱讀順序：`type`（`doc_title`、`paragraph_title`、`text`、`table`、`seal`、`image` 等）、`bbox`、`text`，表格另有 `html` | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `stop`、`status` | `eos` 正常，`cap`、`loop` 代表被中止；`invalid` 代表結構化輸出不符 schema | `sikadeer-ocr` 與 `kv` |

上面三行都正確，分數全是 0.5。Vision 只回報 0.3、0.5、1.0 三檔，不能拿 `confidence` 當及格線。

`⟦…⟧` 是要人工核對的位置。`hybrid-ocr`：雙讀爭議為 `⟦PP-OCRv6|Flash⟧`，解碼器與雙讀都不同時為 `⟦雙讀結果|解碼器⟧`。`kv` 的欄位值對不上時為 `⟦值|?⟧`，其 `bbox` 用 0 到 999 的相對座標。`pp-ocr` 與 `sikadeer-ocr` 的 `text` 任務不帶標記。

### 模型版本

`model_versions` 記下讀這一頁的模型，事後查得出是哪一版權重讀的：

```json
"model_versions": {"pp_ocrv6_det": "sha256:eb13b44b25bb", "pp_ocrv6_rec": "sha256:9c09abf0957f",
                   "orientation": "sha256:af9a0a4f317f", "sikadeer_flash": "sha256:145af5f643f9"}
```

| 鍵 | 模型 | 出現在 |
| :--- | :--- | :--- |
| `pp_ocrv6_det`、`pp_ocrv6_rec` | PP-OCRv6 行偵測、行辨識 | `pp-ocr`、`hybrid-ocr` |
| `sikadeer_flash` | SikaDeer-Flash-OCR | `hybrid-ocr` |
| `sikadeer_full` | 完整版 SikaDeer-OCR | 整頁由完整版讀的請求，以及 `decoder` 為 `used` 的 `hybrid-ocr` |
| `orientation` | 頁面方向 | `apple-vision` 以外，方向模型有裝且啟用時 |
| `layout`、`table` | 版面、表格 | `pp-ocr`、`hybrid-ocr` 的 `markdown`、`json` |
| `apple_vision` | Apple Vision | `apple-vision` |

整頁由完整版讀的請求（`sikadeer-ocr`、`kv` 等）只有 `sikadeer_full` 與 `orientation`。

- `sha256:` 之後是權重檔 SHA-256 的前 12 碼，服務載入模型時算的。[`fetch.sh`](../../services/ocr/fetch.sh) 下載的檔案，對得上腳本裡寫的雜湊；更早的版本用 `git log -S 9c09abf0957f -- services/ocr/fetch.sh` 這樣找。完整版是手動下載的，用 `shasum -a 256 models/sikadeer-ocr/model.safetensors` 對照。
- 換成自己微調的權重時，回的是那個檔案自己的雜湊，不會顯示成官方版本。
- `apple_vision` 沒有可下載的權重，值是 macOS 版本與 Vision 的 revision。
- `null` 代表用了這個模型但查不出版本。
- 版本相同只代表權重相同；程式版本或 `ocr_config.yaml` 不同，結果仍可能不同。

### 閱讀順序

`lines` 與 `text` 依列排：由上到下，同一列由左到右。直書為主的頁面由右到左。

分欄的頁面逐欄讀，橫跨欄位的標題與頁尾留在原位。只有每一欄都像連續的內文才會這樣做：至少 3 行、各欄寬度相近、多數行寫滿欄寬且不少於 10 個字、行距不大。表單、表格、單據不符合，仍依列排。

這是依座標做的判斷，有兩種情況會錯：

- **欄距很窄時**，`pp-ocr` 與 `hybrid-ocr` 可能把左右兩欄偵測成同一行，順序就救不回來；實測欄距約 1.4 個字時會發生，`apple-vision` 不會。
- **兩欄都是長句、列距又緊的表格**會被當成分欄，整欄整欄地讀。

## 錯誤

```json
{"error": {"message": "...", "type": "...", "code": "429"}}
```

閘道會包一層服務的訊息，例如 `litellm.RateLimitError: RateLimitError: OpenAIException - queue full (1 jobs), retry later`。程式請用狀態碼判斷，不要比對訊息。

| 狀態 | 意義 | 呼叫端怎麼做 |
| :--- | :--- | :--- |
| 400 | 請求或影像有問題 | 修正後再送，不要重試 |
| 401 | 金鑰無效 | 換金鑰 |
| 403 | 金鑰不准用該模型，或模型名稱不存在 | 改模型名或金鑰權限 |
| 413 | 請求或影像超過上限 | 送小一點的影像 |
| 429 | 佇列已滿、沒有記憶體可放請求內文，或金鑰到了上限 | 退避後重送，並降低併發 |
| 503 | 缺權重、工作程序換新中、`redact` 背後的 OCR 服務不通、或資料庫不通 | 稍後重送；持續就找維運 |
| 503 `Worker at capacity`，或上傳途中斷線 | 閘道手上的請求已達[上限](configuration.md#閘道與存取) | 退避後重送，並降低併發 |

直接呼叫服務時，未知模型回 404，請求格式錯誤回 422。

服務在 429 帶 `Retry-After`，但 Chat Completions 經閘道時會改名為 `llm_provider-retry-after`，SDK 不認得，呼叫端因此用自己的退避節奏（查證於 2026-12）。[文件 API](documents-api.md) 走 pass-through 路由，`Retry-After` 原樣到達。經 Cloudflare Tunnel 時，超過 125 秒的請求以 524 結束。

原因與解法見[故障排除](troubleshooting.md#呼叫時的狀態碼)。

## 範例

### curl

```bash
{ printf '{"model":"apple-vision","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,'; base64 -i samples/hello.png | tr -d '\n'; printf '"}}]}]}'; } | curl -s http://127.0.0.1:4000/v1/chat/completions -H "Authorization: Bearer $OCR_API_KEY" -H "Content-Type: application/json" -d @-
```

### Python

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="虛擬金鑰", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("samples/hello.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="apple-vision",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    response_format={"type": "json_object"},
)
for line in json.loads(reply.choices[0].message.content)["lines"]:
    print(line["bbox"], line["confidence"], line["text"])
```

`max_retries` 讓 SDK 在 429 時自動退避重送；單頁含排隊可能要數分鐘，`timeout` 要放寬。用內附的 Caddy 時，先[核對根憑證的指紋](deploy-server.md#交付根憑證)，再交給程式：`SSL_CERT_FILE=root.crt python your_app.py`。

### PDF

`client.py` 把 PDF 逐頁渲染成影像送出：

```bash
uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr document.pdf
```

已有文字層的頁面不需要 OCR。
