# API reference

**English** · [繁體中文](../zh-TW/api.md)

For client developers. The interface is OpenAI-compatible Chat Completions: point any OpenAI SDK at `http://<host>:4000/v1`. See [Choosing a model](models.md) for which model to use.

## Endpoints

| Address | Path | Key | Description |
| :--- | :--- | :--- | :--- |
| Gateway `:4000` | `POST /v1/chat/completions` | Yes | OCR |
| | `GET /v1/models` | Yes | Models this key may use |
| | `/ui` | Password | Admin UI |
| | `GET /health/readiness` | No | Includes database status |
| | `GET /health/liveliness` | No | Whether the process is alive |
| Worker `127.0.0.1:8001` | `GET /health` | No | `{"workers", "queue", "pending"}` |
| | `POST /v1/chat/completions` | No | For the gateway and local debugging only |

Send the key as `Authorization: Bearer <virtual key>`. Virtual keys are created under **Virtual Keys** in the Admin UI and can be limited by model, budget and expiry.

## Request

Exactly one image per request, as a base64 data URI in `image_url`. URLs are not fetched.

| Field | Values | Effect |
| :--- | :--- | :--- |
| `model` | `apple-vision`, `sikadeer-ocr`, `hybrid-ocr` | Picks the engine |
| `task` (in `extra_body` with the OpenAI SDK) | `text` (default), `markdown`, `json`, `kv` | Used by `sikadeer-ocr` only |
| `response_format` | `{"type": "json_object"}` | `content` becomes a JSON string, see below |
| `stream` | Not supported | `true` returns 400 |

Any format Pillow reads, such as PNG or JPEG; HEIC is not supported. EXIF orientation is applied first.

## Response

A standard `chat.completion`; the recognition result is in `choices[0].message.content`.

- `finish_reason` `length` means the model output repeated or ran too long; review that page.
- Token counts in `usage` are always 0.

### With `response_format` `json_object`

`content` is a JSON string that parses to:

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

| Field | Content | Models |
| :--- | :--- | :--- |
| `text`, `engine`, `width`, `height`, `seconds` | Full text, engine, image size, time taken | All |
| `lines[].text`, `confidence`, `bbox` | Line text, Vision confidence, pixel box `[x0, y0, x1, y1]` from the top left | `apple-vision`, `hybrid-ocr` |
| `lines[].vision_text`, `marked`, `agreement` | Vision's original reading, disagreement marks, agreement between the two decoders | `hybrid-ocr` |
| `lines[].stop`, `stop` | `eos` is normal; `cap` and `loop` mean decoding was cut off | `hybrid-ocr` (both), `sikadeer-ocr` (`stop` only) |
| `status` | Check of structured output; `invalid` means it does not match the schema | `sikadeer-ocr`, tasks other than `text` |
| `fallback` | `whole-image`: Vision found no lines, so the whole image was read | `hybrid-ocr` |

In the example the second line is correct yet its `confidence` is 0.3: do not use it as a pass mark.

`⟦…⟧` marks what a person should check: `⟦decoder|CTC⟧` in `hybrid-ocr`, and `⟦value|?⟧` for unmatched field values in `kv`. The `bbox` of `kv` uses relative coordinates from 0 to 999. The `text` task of `sikadeer-ocr` adds no marks.

## Errors

```json
{"error": {"message": "...", "type": "...", "code": "400"}}
```

Messages from the worker are in Traditional Chinese, and the gateway wraps them, for example `litellm.BadRequestError: OpenAIException - 不支援 stream，請設 stream=false`. Branch on the status code, not on the message.

| Status | Meaning | What to do |
| :--- | :--- | :--- |
| 400 | Bad request or image | Fix it; do not retry |
| 401 | Invalid key | Use a valid key |
| 403 | The key may not use the model, or the name does not exist | Fix the name or the key |
| 429 | Queue full | Back off and retry |
| 503 | Missing weights, model processes restarting, or database down | Retry later; contact the operator if it persists |

Causes and fixes are in [Troubleshooting](troubleshooting.md#status-codes).

## Examples

### curl

```bash
{ printf '{"model":"apple-vision","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,'; base64 -i samples/hello.png | tr -d '\n'; printf '"}}]}]}'; } | curl -s http://127.0.0.1:4000/v1/chat/completions -H "Authorization: Bearer $OCR_API_KEY" -H "Content-Type: application/json" -d @-
```

### Python

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="virtual-key", max_retries=8, timeout=600)
url = "data:image/png;base64," + base64.b64encode(open("samples/hello.png", "rb").read()).decode()
reply = client.chat.completions.create(
    model="apple-vision",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}],
    response_format={"type": "json_object"},
)
for line in json.loads(reply.choices[0].message.content)["lines"]:
    print(line["bbox"], line["confidence"], line["text"])
```

`max_retries` lets the SDK back off and retry on 429. A page can take minutes including queueing, so allow a long `timeout`.

### PDF

`client.py` renders a PDF page by page and sends each image:

```bash
uv run --group client python client.py hybrid-ocr document.pdf
```

Pages that have a text layer do not need OCR.
