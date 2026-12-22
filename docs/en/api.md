# API reference

**English** · [繁體中文](../zh-TW/api.md)

For client developers. The interface is OpenAI-compatible Chat Completions: point any OpenAI SDK at `<base>/v1`, where the base is `http://127.0.0.1:4000` on the server itself, or the `https://` address [published to other machines](deploy-server.md#10-let-other-machines-in). For OCR, see [Choosing a model](ocr-models.md); for removing personal data from images, the [De-identification API](redact-api.md).

## Endpoints

| Address | Path | Key | Description |
| :--- | :--- | :--- | :--- |
| Gateway `:4000` | `POST /v1/chat/completions` | Yes | Inference |
| | `GET /v1/models` | Yes | Models this key may use |
| | `/v1/documents` | Yes | Whole PDFs, asynchronously: the [Documents API](documents-api.md) |
| | `/ui` | Password | Admin UI |
| | `GET /health/readiness` | No | Includes database status |
| | `GET /health/liveliness` | No | Whether the process is alive |
| OCR service `127.0.0.1:8001` | `GET /health` | No | Workers and queues; 503 if a worker pool failed to start |
| | `POST /v1/chat/completions` | No | For the gateway and local debugging only |
| Redact service `127.0.0.1:8002` | `GET /health` | No | Workers and queue; 503 if the workers failed to start |
| | `POST /v1/chat/completions` | No | The `redact` model, see the [De-identification API](redact-api.md); for the gateway and local debugging only |

Send the key as `Authorization: Bearer <virtual key>`. Virtual keys are created under **Virtual Keys** in the Admin UI and can be limited by model, budget, rate and expiry.

### Service health

```json
{"status": "ok", "fast": "ready", "dual": "ready", "full": "ready",
 "lanes": {"fast": {"slots": 4, "queue": 64, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "dual": {"slots": 2, "queue": 32, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "full": {"slots": 1, "queue": 16, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0}},
 "bodies": {"budget_mb": 2048, "used_mb": 0, "requests": 0, "rejected": 0},
 "merged_jobs": 0}
```

| Field | Meaning |
| :--- | :--- |
| `fast`, `dual`, `full` | The three process pools: `ready`, `loading`, `absent` (no weights) or `failed` |
| `slots`, `queue` | Worker processes, and places to wait |
| `pending`, `done`, `rejected` | In the service now; finished and turned away since start |
| `seconds` | Moving average of one job |
| `bodies` | Memory set aside for request bodies, how many requests hold it, and how many were turned away since start |
| `merged_jobs` | Requests whose disputed lines shared a decoder call |

## Request

Exactly one image per request, as a base64 data URI in `image_url`. URLs are not fetched.

| Field | Values | Effect |
| :--- | :--- | :--- |
| `model` | `apple-vision`, `pp-ocr`, `hybrid-ocr`, `sikadeer-ocr` | Picks the engine ([which one](ocr-models.md)) |
| `task` (in `extra_body` with the OpenAI SDK) | `text` (default), `markdown`, `json`, `kv` | `markdown`, `json`: `pp-ocr` and `hybrid-ocr` assemble the recognised lines with the layout and table models, with no language model; `sikadeer-ocr` reads the page with the full model. `kv`: `hybrid-ocr` and `sikadeer-ocr` only |
| `banned_chars` (in `extra_body`) | A string, up to 20,000 characters | `pp-ocr`, `hybrid-ocr` (`text`, `markdown`, `json`): no reader writes any of these characters, on top of the Simplified forms `OCR_LANGUAGES` already keeps out. Use it for forms of a locale the model confuses, such as `凈` in Taiwan. The caller owns the list; the gateway has no locale tables. The decoder that gives a disputed line its third reading generates text and cannot be held to a list: a reading that holds a banned character counts for nothing and the line stays marked |
| `char_boxes` (in `extra_body`) | `true` or `false` (default) | `pp-ocr`, `hybrid-ocr` (`text`, `markdown`, `json`): adds `lines[].chars`, see below |
| `response_format` | `{"type": "json_object"}` | `content` becomes a JSON string, see below |
| `stream` | Not supported | `true` returns 400 |

PNG, JPEG, TIFF, WebP or BMP; any other format, HEIC included, gets a 400. EXIF orientation is applied first. A request may be up to 32 MB and an image up to 50 megapixels ([settings](configuration.md#settingsenv)).

## Response

A standard `chat.completion`; the recognition result is in `choices[0].message.content`.

- `finish_reason` `length` means the model output repeated or ran too long; review that page.
- Token counts in `usage` are always 0.

### With `response_format` `json_object`

`content` is a JSON string that parses to:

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

| Field | Content | Models |
| :--- | :--- | :--- |
| `text`, `engine`, `width`, `height`, `seconds` | Full text, engine, image size, time taken | All |
| `model_versions` | The models that read this page and their versions, see [Model versions](#model-versions) | All |
| `lines[].text`, `confidence`, `bbox` | Line text, confidence, pixel box `[x0, y0, x1, y1]` from the top left | `apple-vision`, `pp-ocr`, `hybrid-ocr` |
| `lines[].polygon`, `vertical` | Four-point polygon; whether the line is a column | `pp-ocr`, `hybrid-ocr` |
| `lines[].chars` | With `char_boxes`: one `{text, confidence, polygon}` per character of the line, in reading order, in the coordinates of the original image. `chars` joins to the line's final `text`, one entry per character, whichever reader the text came from. The places come from PP-OCRv6's reading, cut across the line's polygon: a character another reader put in place of one of PP-OCRv6's takes its place, and a character PP-OCRv6 missed shares the stretch of its neighbours (its `confidence` is the line's) | `pp-ocr`, `hybrid-ocr` |
| `lines[].marked`, `status`, `agreement` | Review marks, `agreed` / `resolved` / `review`, agreement of the two readers | `hybrid-ocr` |
| `lines[].readings` | Each reader's own reading: `pp_ocrv6`, `sikadeer_flash` (with unsure positions), plus `sikadeer_decoder` on lines sent to the decoder | `hybrid-ocr` |
| `lines[].differences` | The stretches that differ, with both confidences | `hybrid-ocr` |
| `review`, `escalated` | Lines still to review; lines sent to the decoder | `hybrid-ocr` |
| `decoder` | What happened to the disputed lines: `used`, `not-needed` (no line to send), `off`, `absent`, `busy` (full queue full, the lines stay marked), `failed` | `hybrid-ocr` |
| `skew_degrees`, `rotation` | The skew preprocessing removed; how far the page was turned counterclockwise to stand upright (0, 90, 180, 270); the `bbox` of `kv` is relative to the upright page | `rotation`: all but `apple-vision` |
| `regions` | Layout regions in reading order: `type` (`doc_title`, `paragraph_title`, `text`, `table`, `seal`, `image` and so on), `bbox`, `text`, and `html` for tables | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `stop`, `status` | `eos` is normal, `cap` and `loop` mean decoding was cut off; `invalid` means structured output does not match the schema | `sikadeer-ocr` and `kv` |

All three lines above are correct and all score 0.5. Vision reports only 0.3, 0.5 or 1.0, so do not use `confidence` as a pass mark.

`⟦…⟧` marks what a person should check. In `hybrid-ocr` a dispute between the readers is `⟦PP-OCRv6|Flash⟧`, and a decoder reading that differs from both is `⟦dual read|decoder⟧`. `kv` writes `⟦value|?⟧` for unmatched field values, and its `bbox` uses relative coordinates from 0 to 999. `pp-ocr` and the `text` task of `sikadeer-ocr` add no marks.

### Model versions

`model_versions` records the models that read the page, so a result can be traced to the weights behind it:

```json
"model_versions": {"pp_ocrv6_det": "sha256:eb13b44b25bb", "pp_ocrv6_rec": "sha256:9c09abf0957f",
                   "orientation": "sha256:af9a0a4f317f", "sikadeer_flash": "sha256:145af5f643f9"}
```

| Key | Model | Appears in |
| :--- | :--- | :--- |
| `pp_ocrv6_det`, `pp_ocrv6_rec` | PP-OCRv6 line detection and recognition | `pp-ocr`, `hybrid-ocr` |
| `sikadeer_flash` | SikaDeer-Flash-OCR | `hybrid-ocr` |
| `sikadeer_full` | The full SikaDeer-OCR | Requests whose whole page it reads, and `hybrid-ocr` with `decoder` `used` |
| `orientation` | Page direction | All but `apple-vision`, when the model is installed and enabled |
| `layout`, `table` | Layout and tables | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `apple_vision` | Apple Vision | `apple-vision` |

A request whose whole page the full model reads (`sikadeer-ocr`, `kv` and so on) has only `sikadeer_full` and `orientation`.

- After `sha256:` come the first 12 hex digits of the SHA-256 of the weights file, computed when the service loads the model. A file that [`fetch.sh`](../../services/ocr/fetch.sh) downloaded matches the hash written in the script; find an earlier release with, for example, `git log -S 9c09abf0957f -- services/ocr/fetch.sh`. The full model is downloaded by hand: compare with `shasum -a 256 models/sikadeer-ocr/model.safetensors`.
- With weights you fine-tuned yourself, the value is the hash of your file; it does not show as an official release.
- `apple_vision` has no weights to download: the value is the macOS version and the Vision revision.
- `null` means the model was used and its version could not be told.
- The same version means the same weights only; another version of the code or another `ocr_config.yaml` can still give another result.

### Reading order

`lines` and `text` go by row: top to bottom, and left to right within a row. A page written mostly vertically goes right to left.

A page set in columns is read one column after the other, and a title or footer that runs across them stays where it is. That happens only when every column looks like running text: at least 3 lines, columns of about equal width, most lines filling their column with 10 characters or more, set close together. Forms, tables and receipts do not, and are read by row.

This is judged from the positions alone, and it goes wrong in two cases:

- **With a narrow gap between the columns**, `pp-ocr` and `hybrid-ocr` may detect both halves as one line, and no ordering can part them; measured with a gap of about 1.4 characters. `apple-vision` does not.
- **A table of two columns of long sentences with tight rows** is taken for columns and read one whole column after the other.

## Errors

```json
{"error": {"message": "...", "type": "...", "code": "429"}}
```

The gateway wraps the service's message, for example `litellm.RateLimitError: RateLimitError: OpenAIException - queue full (1 jobs), retry later`. Branch on the status code, not on the message.

| Status | Meaning | What to do |
| :--- | :--- | :--- |
| 400 | Bad request or image | Fix it; do not retry |
| 401 | Invalid key | Use a valid key |
| 403 | The key may not use the model, or the name does not exist | Fix the name or the key |
| 413 | Request or image over the size limit | Send a smaller image |
| 429 | Queue full, no memory left for the request body, or the key is at its limit | Back off and retry, with fewer at a time |
| 503 | Missing weights, a worker process replaced, the OCR service behind `redact` down, or database down | Retry later; contact the operator if it persists |
| 503 `Worker at capacity`, or the connection breaks during the upload | The gateway already holds [as many requests as it takes](configuration.md#gateway-and-access) | Back off and retry, with fewer at a time |

Calling a service directly, an unknown model is 404 and a malformed body 422.

The service sends `Retry-After` with a 429, but on Chat Completions the gateway renames it to `llm_provider-retry-after`, which SDKs ignore: clients back off on their own schedule (checked 2026-12). The [Documents API](documents-api.md) goes through a pass-through route, where `Retry-After` arrives as sent. Through Cloudflare Tunnel, a request that takes over 125 seconds ends with 524.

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

`max_retries` lets the SDK back off and retry on 429. A page can take minutes including queueing, so allow a long `timeout`. With the bundled Caddy, [compare the fingerprint of its root certificate](deploy-server.md#hand-out-the-root-certificate), then give it to the program: `SSL_CERT_FILE=root.crt python your_app.py`.

### PDF

`client.py` renders a PDF page by page and sends each image:

```bash
uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr document.pdf
```

Pages that have a text layer do not need OCR.
