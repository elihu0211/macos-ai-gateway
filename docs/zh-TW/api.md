# API

[English](../en/api.md) · **繁體中文**

給呼叫端開發者。介面相容 OpenAI 的 Chat Completions，任何 OpenAI SDK 指到 `http://<主機>:4000/v1` 即可。模型怎麼選見[模型選擇](models.md)。

## 端點

| 位址 | 路徑 | 金鑰 | 說明 |
| :--- | :--- | :--- | :--- |
| 閘道 `:4000` | `POST /v1/chat/completions` | 要 | OCR |
| | `GET /v1/models` | 要 | 這把金鑰可用的模型 |
| | `/ui` | 帳號密碼 | 管理介面 |
| | `GET /health/readiness` | 免 | 含資料庫連線狀態 |
| | `GET /health/liveliness` | 免 | 程序是否活著 |
| worker `127.0.0.1:8001` | `GET /health` | 免 | `{"workers", "queue", "pending"}` |
| | `POST /v1/chat/completions` | 免 | 只供閘道與本機除錯 |

金鑰放在 `Authorization: Bearer <虛擬金鑰>`。虛擬金鑰在管理介面的 Virtual Keys 發，可限定模型、預算與期限。

## 請求

每個請求剛好一張影像，以 base64 data URI 放在 `image_url`；不代抓網址。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` | 選引擎 |
| `task`（OpenAI SDK 放 `extra_body`） | `text`（預設）、`markdown`、`json`、`kv` | 只有 `sikadeer-ocr` 使用 |
| `response_format` | `{"type": "json_object"}` | `content` 改回 JSON 字串，見下 |
| `stream` | 不支援 | `true` 回 400 |

PNG、JPEG 這類 Pillow 能讀的格式都可以，HEIC 不行。EXIF 方向會先轉正。

## 回應

標準的 `chat.completion`：辨識結果在 `choices[0].message.content`。

- `finish_reason` 是 `length` 代表模型輸出重複或超長，該頁要覆核。
- `usage` 的 token 數一律是 0。

### `response_format` 為 `json_object`

`content` 是一個 JSON 字串，解析後：

```json
{
  "text": "台北市信義區清運紀錄\n重量230公斤 覆核完成",
  "lines": [
    {"text": "台北市信義區清運紀錄", "confidence": 1.0, "bbox": [41, 47, 560, 100]},
    {"text": "重量230公斤 覆核完成", "confidence": 0.3, "bbox": [39, 141, 620, 196]}
  ],
  "engine": "apple-vision",
  "width": 900,
  "height": 240,
  "seconds": 0.047
}
```

| 欄位 | 內容 | 哪些模型有 |
| :--- | :--- | :--- |
| `text`、`engine`、`width`、`height`、`seconds` | 全文、引擎、影像尺寸、耗時 | 全部 |
| `lines[].text`、`confidence`、`bbox` | 行文字、Vision 信心、像素座標 `[x0, y0, x1, y1]`（左上原點） | `apple-vision`、`hybrid-ocr` |
| `lines[].vision_text`、`marked`、`agreement` | Vision 原讀值、分歧標記、兩個辨識器的一致度 | `hybrid-ocr` |
| `lines[].stop`、`stop` | `eos` 正常；`cap`、`loop` 是解碼被截斷 | `hybrid-ocr`（兩者）、`sikadeer-ocr`（只有 `stop`） |
| `status` | 結構化輸出的檢查結果，`invalid` 代表不合 schema | `sikadeer-ocr` 的非 `text` 任務 |
| `fallback` | `whole-image`：Vision 沒找到任何行，改整圖辨識 | `hybrid-ocr` |

上例第二行讀對了，`confidence` 卻是 0.3：信心值不能當正確與否的門檻。

`⟦…⟧` 是要人工覆核的地方：`hybrid-ocr` 是 `⟦解碼器|CTC⟧`，`kv` 是對不上的欄位值 `⟦值|?⟧`，`kv` 的 `bbox` 是 0–999 的相對座標。`sikadeer-ocr` 的 `text` 不加標記。

## 錯誤

```json
{"error": {"message": "...", "type": "...", "code": "400"}}
```

worker 的中文訊息經閘道轉出時，前後會加上 LiteLLM 的說明，例如 `litellm.BadRequestError: OpenAIException - 不支援 stream，請設 stream=false`。比對錯誤時看狀態碼，不要比對整串訊息。

| 狀態碼 | 意義 | 呼叫端怎麼做 |
| :--- | :--- | :--- |
| 400 | 請求或影像有問題 | 修正請求，不要重送 |
| 401 | 金鑰無效 | 換金鑰 |
| 403 | 金鑰沒有該模型權限，或模型名稱不存在 | 改名稱或金鑰設定 |
| 429 | 佇列已滿 | 退避後重送 |
| 503 | 缺權重、模型程序重建中或資料庫中斷 | 稍後重送；持續發生找管理者 |

各狀況的原因與解法見[故障排除](troubleshooting.md#呼叫時的狀態碼)。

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

`max_retries` 讓 SDK 在 429 時自動退避重送；單頁含排隊可能要數分鐘，`timeout` 要放寬。

### PDF

倉庫的 `client.py` 把 PDF 逐頁渲染成影像再送出：

```bash
uv run --group client python client.py hybrid-ocr document.pdf
```

有文字層的頁面直接取字就好，不必送 OCR。
