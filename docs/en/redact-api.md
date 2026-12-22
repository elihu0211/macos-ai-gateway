# De-identification API

**English** · [繁體中文](../zh-TW/redact-api.md)

The `redact` model takes an image and returns it with the personal data painted out, plus a list of what was painted and where. It never lists what the data said. It runs on the same machine as the OCR service and sends nothing anywhere else. For client developers; settings are in [Configuration](configuration.md#redact-service).

It is a set of detectors, not a guarantee. It cannot find what has no label or format, such as a bare name or a street address, and the reading can miss a line. When a page matters, a person looks at the result: [Checking the result](#checking-the-result) says how to make that quick.

## How it works

1. **Read.** The OCR service reads the page with character boxes (`pp-ocr` by default), and with the layout model when seals or pictures are asked for.
2. **Find.** Rules and checksums find personal data in the text. The layout model and Apple Vision find what is not text.
3. **Paint.** Each box becomes solid black in a new image built from pixels alone: no EXIF, no PNG text chunks, no alpha channel. Nothing of the original page travels with it.

## Request

Same shape as OCR: `POST /v1/chat/completions` with exactly one image as a base64 data URI in `image_url`. The extra fields go in `extra_body` with the OpenAI SDK.

| Field | Values | Effect |
| :--- | :--- | :--- |
| `model` | `redact` | |
| `entities` | A list from the [table below](#entities); default: all of them; `[]`: none | The kinds of text to find |
| `visual` | A list of `seal`, `image`, `faces`, `barcodes`; default none | What is not text, to paint as well |
| `ocr_model` | `pp-ocr` (default), `hybrid-ocr`, `apple-vision` | Who reads the page. `apple-vision` has no character boxes, so it paints the whole line; it cannot find seals or pictures. A request with neither `entities` nor `visual` is refused |
| `mask_review` | `true` or `false` (default) | `hybrid-ocr` only: also paint every line it left marked for review |
| `pad` | 0 to 64, default 4 | Pixels added around every box |
| `dry_run` | `true` or `false` (default) | Find only: `image` is `null` |
| `stream` | Not supported | `true` returns 400 |

Any format Pillow reads, such as PNG or JPEG. A request may be up to 32 MB and an image up to 50 megapixels ([settings](configuration.md#redact-service)). Only inline data URIs; the service never fetches an address.

### Entities

| Name | Finds | Checked by |
| :--- | :--- | :--- |
| `tw_id` | Taiwan national ID numbers, such as `A123456789` | The check digit |
| `phone` | Mobile (`0912-345-678`, `+886 912 345 678`) and landline (`02-2345-6789`) numbers | The format |
| `email` | E-mail addresses | The format |
| `card` | Card numbers of 13 to 19 digits | Luhn |
| `account` | The digits after a label such as 統編, 統一編號, 銀行帳號, 匯款帳號 or 帳號 | The label |
| `name` | The 2 to 4 characters after a label such as 姓名, 收件人, 收貨人, 聯絡人 or 申請人 | The label |

Full-width digits and letters match too. The label of a labelled value stays readable: only the value is painted.

### Visual

| Name | Paints | Found by |
| :--- | :--- | :--- |
| `seal` | Seal and stamp regions | The layout model (`pp-ocr`, `hybrid-ocr`) |
| `image` | Every picture region, a logo and a photo alike | The layout model |
| `faces` | Faces, with a margin of a fifth of their size | Apple Vision, on this machine |
| `barcodes` | Barcodes and QR codes; the payload is never read | Apple Vision, on this machine |

One object can be found twice, as an `image` and as a `barcodes`: it is painted once and counted under both. There is no handwritten-signature detector. A seal that the layout model does not recognise, such as a plain square one, stays.

## Response

A standard `chat.completion`. `choices[0].message.content` is a JSON string:

```json
{
  "image": "data:image/png;base64,iVBORw0KGgo...",
  "findings": [
    {"type": "name", "source": "text", "box": [155, 78, 290, 129]},
    {"type": "tw_id", "source": "text", "box": [273, 139, 517, 189]},
    {"type": "barcodes", "source": "vision", "box": [700, 429, 887, 618]}
  ],
  "counts": {"name": 1, "tw_id": 1, "barcodes": 1},
  "width": 1000, "height": 640,
  "ocr_model": "pp-ocr", "review": 0, "truncated": false,
  "dry_run": false, "seconds": 1.262
}
```

| Field | Meaning |
| :--- | :--- |
| `image` | The redacted page, always a PNG of the same size as the upright input; `null` for `dry_run` |
| `findings[].type` | An entity, a visual name, or `review`: a line painted by `mask_review` that held no data of a known kind |
| `findings[].source` | `text`, `layout`, `vision` or `review` |
| `findings[].box` | `[x0, y0, x1, y1]` in pixels from the top left, as painted, padding included. EXIF orientation is applied first, so a photo taken sideways is measured upright |
| `counts` | The number of findings of each type |
| `review` | Lines `hybrid-ocr` left marked for review: they may be misread exactly where the data is |
| `truncated` | The reading ran too long, so lines may be missing |

`usage` counts are always 0.

## Checking the result

A clean answer is not proof that the page is clean. Before you trust a page:

- `truncated: true`, or `review` above 0 without `mask_review`: have a person look.
- Send the redacted image back with `dry_run: true`. It should find nothing. It uses the same detectors, so it catches a box that missed a character, not a kind of data the detectors do not know.
- `findings` tell a reviewer where to look, and carry no values.

## Errors

The OpenAI error shape; branch on the status.

| Status | Meaning | What to do |
| :--- | :--- | :--- |
| 400 | Bad request: unknown `entities` or `visual` name, seals with `apple-vision`, no image or two, an undecodable image | Fix it; do not retry |
| 413 | Request or image over the limit | Send a smaller image |
| 422 | A field of the wrong type | Fix it |
| 429 | Queue full | Back off and retry |
| 502 | The OCR service gave no usable reading, or one that does not belong to this image | Retry; tell the operator if it persists |
| 503 | The OCR service or Apple Vision could not do its part, or a worker was replaced | Retry later |

The service fails closed: when a detector cannot run it answers with an error and no image, never an image with less painted than was asked.

## Examples

### Python

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="sk-...", timeout=900)
with open("scan.png", "rb") as file:
    page = "data:image/png;base64," + base64.b64encode(file.read()).decode()

reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}],
    extra_body={"entities": ["tw_id", "phone", "email"], "visual": ["seal", "barcodes"]},
)
result = json.loads(reply.choices[0].message.content)
with open("scan.redacted.png", "wb") as file:
    file.write(base64.b64decode(result["image"].partition(",")[2]))
print(result["counts"])
```

### Command line

Standard library only, so it also runs with the Python that ships with macOS:

```bash
export OCR_API_KEY=sk-...
python3 services/redact/examples/redact.py scan.png scan.redacted.png --visual seal,faces,barcodes
python3 services/redact/examples/redact.py scan.png --dry-run
```

## What it does not do

- **No names or addresses without a label.** That needs a model that understands the text. Traditional Chinese models of that kind are weak, so it is left out until there is an evaluation set to hold one to.
- **No PDF.** Render each page to an image first (see the PDF example in the [API reference](api.md#pdf)).
- **Only black.** Blurring and pixelating can often be partly reversed, so there is no such option.
- **No allow list, deny list or custom pattern yet.** The kinds above are the whole set.
- **No signature detector.** One that is licensed for this project (Apache 2.0, not AGPL) has still to be chosen and evaluated.

## Privacy

The service logs no page and no finding; the gateway keeps usage and status only (`store_prompts_in_spend_logs: false`). The OCR service is reached on `127.0.0.1`. Faces and barcodes are found by Apple Vision in this process, not by a remote service.
