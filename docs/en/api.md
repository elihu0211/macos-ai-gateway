# API reference

**English** · [繁體中文](../zh-TW/api.md)

For client developers: which endpoint to call, what to send, what comes back and how to handle errors. Requests ready to import are in the [Postman collection](postman.md), and the machine-readable definitions in [OpenAPI](../openapi/).

## Choose an endpoint

All on the gateway, with one key:

| To do this | Endpoint | Input | Result |
| :--- | :--- | :--- | :--- |
| Read an image or a short document, with positions, layout, [form fields](#fields-of-a-form) or Markdown | [`POST /v1/ocr`](#the-ocr-endpoint) | A file upload or base64; an image, PDF or multi-page TIFF, up to 5 pages by default | [`document.v1`](document-format.md), at once |
| Read one image at a time from a program that already uses an OpenAI SDK | [`POST /v1/chat/completions`](#chat-completions) | Base64, one image | Text, or JSON with an entry per line, at once |
| Read a long document without holding a connection open | [`/v1/documents`](documents-api.md) | A file upload; a whole PDF or multi-page TIFF | A job ID first, then poll or receive events |
| Paint out the personal data in an image or PDF | [`POST /v1/chat/completions` with `model` `redact`](redact-api.md) | Base64, one image or a PDF of up to 20 pages | The painted file and the positions |

For new programs use `/v1/ocr`: you do not split pages or encode base64 yourself, and the fields of the result are those of `document.v1` in the Documents API. For the model, see [Choosing a model](ocr-models.md).

## Address and key

| | |
| :--- | :--- |
| Address | `http://127.0.0.1:4000` on the server itself; from other machines, the `https://` address [published to them](deploy-server.md#10-let-other-machines-in). The `base_url` of an OpenAI SDK needs `/v1` added |
| Key | `Authorization: Bearer <virtual key>`. Create one under **Virtual Keys** in the Admin UI, where it can be limited by model, budget, rate and expiry; for the Documents API, create it with [`scripts/documents-key.sh`](documents-api.md#1-let-a-key-use-the-documents-api) |
| Models you may use | `GET /v1/models`. The list is empty for a key that belongs to a user not yet created in the Admin UI; the models still work |
| Timeout | A request can take minutes with its time in the queue: set the client's timeout to 600 seconds |

The public address has a public certificate; programs need no extra setting. A request through Cloudflare Tunnel has to be answered within 125 seconds: use the [Documents API](documents-api.md) for longer work. WireGuard has no such limit; the address is then `http://` and the VPN address of the server.

### Try it in Postman

Importing the files, setting the key, uploading an image and getting the fields of a form: see [Call the API from Postman](postman.md).

## The OCR endpoint

`POST /v1/ocr` reads one file and answers with the result. The request is compatible with Mistral's OCR API. For `apple-vision`, `pp-ocr`, `hybrid-ocr`, `sikadeer-ocr` and `auto-ocr` the answer is `document.v1` with the fields of that API added. `paddleocr-vl` and `uzhi-ocr` are answered by the MLX OCR service: one image as a data URI, and `{"pages":[{"index":0,"markdown":"…"}],"model":"…","seconds":…}`, which is not `document.v1`, and no PDF split.

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=apple-vision -F file=@samples/form.png
```

### What to send

Either a file upload (`multipart/form-data`) or JSON:

| Field | Upload | JSON | Content |
| :--- | :--- | :--- | :--- |
| `model` | Required | Required | `apple-vision`, `pp-ocr`, `hybrid-ocr`, `sikadeer-ocr`, `auto-ocr`, `paddleocr-vl`, `uzhi-ocr` |
| `file` | Required | | PNG, JPEG, TIFF, WebP, BMP, HEIC or PDF, recognised by content. HEIC is decoded only for a single image on the OCR service; PDF and multi-page TIFF pages are rendered without HEIC. `paddleocr-vl` and `uzhi-ocr` take an image only, and do not decode HEIC |
| `document` | | Required | `{"type": "document_url", "document_url": "data:application/pdf;base64,…"}`, or `image_url` for an image. No `http(s)` addresses |
| `pages` | Optional | Optional | Pages to read, **counted from 0**: `0-2,4` or `[0, 1]`, up to 1,000 characters or numbers; all of them if omitted |
| `document_annotation_format` | Optional, a JSON string | Optional, an object | The form fields wanted, see [Fields of a form](#fields-of-a-form) |
| `extra_body` | Optional, a JSON string | Optional, an object | The options below |

Options inside `extra_body`:

| Option | Values | Effect |
| :--- | :--- | :--- |
| `task` | `markdown`, `text`, `json`, `kv` | `markdown` if omitted. `apple-vision` can do `markdown` and `json` on macOS 26+ with `vision-docs-native` compiled, otherwise only `text`. `auto-ocr` has only `text`. Which engine supports what: [below](#request) |
| `dpi` | 72 to 300, default 200 | Resolution PDF pages are rendered at |
| `banned_chars`, `char_boxes` | | As in [Chat Completions](#request) |
| `stamp_fields` | A list of 1 to 50 labels | Checks whether these places carry a red or blue stamp, see [Missing stamps](#missing-stamps) |

> [!IMPORTANT]
> The gateway silently drops these options at the top level of the request: no error, and no effect. Always put them inside `extra_body`.

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=pp-ocr -F file=@scan.pdf -F pages=0-2 -F 'extra_body={"task": "json", "dpi": 300}'
```

One request reads up to `OCR_SYNC_MAX_PAGES` ([5](configuration.md#settingsenv)) pages; more gets a 413. Send them in batches with `pages`, or give the whole file to the [Documents API](documents-api.md). The pages of a request are read at the same time, as many as the pool that reads them has processes, and the answer keeps them in page order; each page takes its own place in the queue, and when one finds none or cannot be read, the request gets that error. A request may be up to 32 MB counted after base64, so an uploaded file up to about 24 MB.

### What comes back

```json
{
  "schema": "document.v1",
  "status": "completed",
  "model": "apple-vision",
  "source": {"media_type": "image/png", "sha256": "2f2858cb…", "page_count": 1},
  "pages": [{
    "index": 0, "page": 1, "status": "ok", "width": 900, "height": 420, "rotation": 0,
    "text": "清運登記表（虛構資料）\n姓名\n王小明…",
    "markdown": "清運登記表（虛構資料）\n姓名\n王小明…",
    "lines": [{"id": "p1-l1", "text": "清運登記表（虛構資料）", "confidence": 0.5, "status": null, "review": false,
               "bbox": [296, 22, 616, 60], "polygon": null, "writing": null}],
    "blocks": [], "fields": [],
    "dimensions": {"dpi": 200, "width": 900, "height": 420}
  }],
  "review": [], "warnings": [],
  "usage_info": {"pages_processed": 1, "doc_size_bytes": 20960}
}
```

(Shortened.) [`document.v1`](document-format.md#structure) defines every field. When you read it:

- If any page cannot be read, the whole request gets an error and no partial result. For success or failure page by page, use the [Documents API](documents-api.md).
- If `review` is not empty, a person has to look at those lines; do not treat `text` as confirmed.
- `page` counts from 1 and is the page number in the file; `index` counts from 0, like `pages` in the request.

Added to `document.v1`, in Mistral's format:

| Field | Content |
| :--- | :--- |
| `pages[].index`, `dimensions` | The index of the page; its width, height and `dpi` (an image file has no resolution, so `dpi` means something only for a PDF) |
| `pages[].markdown` | Never null; plain text when `task` is not `markdown` |
| `pages[].images` | Always an empty list: cropped pictures are not returned |
| `blocks[].top_left_x` and the other three coordinates, `content`, `image_id` | The same `bbox` and content written another way |
| `usage_info` | Pages read and size of the file |
| `document_annotation` | One JSON object as a string when fields were asked for, see the next section; otherwise `null` |

### Fields of a form

`document_annotation_format` takes a JSON Schema and fills one JSON object with the fields of the form, returned in `document_annotation`. It is written as for [document annotation in Mistral OCR](https://docs.mistral.ai/studio/document-processing/annotations), so what comes back is a **string** to parse once more.

```bash
cat > format.json <<'EOF'
{"type": "json_schema", "json_schema": {"name": "waste_form", "schema": {
  "type": "object",
  "properties": {
    "name": {"type": "string", "title": "姓名"},
    "weight_kg": {"type": "number", "title": "重量"},
    "plate": {"type": "string", "title": "車號"}
  }
}}}
EOF
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=hybrid-ocr -F file=@samples/form.png -F 'document_annotation_format=<format.json' | jq -c '(.document_annotation | fromjson), .warnings'
```

```json
{"name": "王小明", "weight_kg": 230, "plate": null}
[{"page": 1, "code": "annotation_missing", "field": "plate"}]
```

When you do not know which fields a form has, a schema without properties returns all of them, under the labels on the form:

```json
{"type": "json_schema", "json_schema": {"name": "form", "schema": {"type": "object", "additionalProperties": {"type": "string"}}}}
```

The difference from Mistral is where a value comes from: there a language model writes it, here it is a field that was read on the page (`pages[].fields`), found by its label. Nothing is inferred or reworded.

| Rule | Content |
| :--- | :--- |
| Where fields come from | The cell to the right of a label in a table, and lines such as "label: value". Tables with the label above the value, and lists of items, give no fields |
| How a label is found | The property name, `title` and `description` are compared with the labels: first equal, then one containing the other, last differing in a character or two. The last two are named as `annotation_label` |
| The same label in two groups | The heading of the group goes in front of the key, as in `產出單位／名稱` |
| Schemas supported | `string`, `number`, `integer`, `enum`, nested `object`, nullable values (also the `anyOf` the SDKs write), `$ref`; up to 200 properties, 5 levels deep. Arrays and booleans get 400. Other keywords, such as `format` and `pattern`, are not checked |
| Numbers | The only number in the content: `230 公斤` is `230`. With several, as in a date, it is `null` |
| Not found, or two answers | `null`, also for a property the schema requires |

Fields a person should look at are in `warnings`, where `field` is the path of the property:

| `code` | Meaning |
| :--- | :--- |
| `annotation_review` | There is a value, but the readers disagree about it, its confidence is below 0.5, [a stamp lies over it](ocr-models.md#writing-under-a-stamp), or [it does not agree with another amount](document-format.md#warnings-of-the-checks): a person has to check |
| `annotation_label` | The label on the page is not quite the one asked for; the one used is in `labels` |
| `annotation_missing` | No such label on the page |
| `annotation_ambiguous` | Several fields match and their content differs; they are in `labels` |
| `annotation_type` | There is content, but not the number asked for or a value of the `enum` |
| `annotation_repeated` | Without properties: a label came up again; every value is in `pages[].fields` |

Use `hybrid-ocr`: two readers check each other, and a disagreement gives `annotation_review`. `pp-ocr` is faster but reads once: only a value with a confidence below 0.5 or under a stamp gets that warning, and any other misread with a high confidence does not. For a form with neither a table nor colons, use `task=kv` in `extra_body`, where the full model finds the fields; `sikadeer-ocr` always does. `apple-vision` cannot return fields.

### Missing stamps

Name the places that should be stamped in `stamp_fields`, by their labels as printed on the form. It works with `pp-ocr` and `hybrid-ocr` and the tasks `markdown` (the default here) and `json`; anything else gets 400.

```bash
curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=pp-ocr -F file=@samples/form.png -F 'extra_body={"stamp_fields": ["姓名", "收受單位確認章"]}' | jq '{stamps, stamp_checks}'
```

An answer for a form with a stamp in the first place and none in the second:

```json
{
  "stamps": [{"id": "p1-s1", "page": 1, "bbox": [354, 419, 505, 572], "color": "red", "confidence": null}],
  "stamp_checks": [
    {"field": "姓名", "status": "stamped", "page": 1, "label": "姓名", "bbox": [43, 458, 1058, 535], "stamp_ids": ["p1-s1"], "review": false},
    {"field": "收受單位確認章", "status": "missing", "page": 1, "label": "收受單位確認章", "bbox": [4, 305, 267, 342], "stamp_ids": [], "review": true}
  ]
}
```

| `status` | Meaning | `review` |
| :--- | :--- | :--- |
| `stamped` | A red or blue stamp stands in this place; its `color` is in `stamps` | `false` |
| `missing` | The label is on the page, and no red or blue stamp was found in its place | `true` |
| `unknown` | The label was not found (`page` is `null`), or it is not clear which of two places a stamp belongs to | `true` |

| Rule | Content |
| :--- | :--- |
| Where the place is | In a table the cell of the label and the one beside it, or below it where the labels stand on top; elsewhere what follows the label on its row, or lies right below it |
| How a label is found | As for [form fields](#fields-of-a-form); `label` is the text that was found. A sentence that only mentions the place does not count |
| The same label in several places | One entry for all of them: `stamped` only when each has a stamp |
| What counts as a stamp | Red or blue ink with a border most of the way round and something of the same colour within; in red also solid ink. By colour and shape, with no model, so `confidence` is `null` |
| Sheets on top of one another, sticky notes | A stamp counts only for a place on the same sheet; stamps on sticky notes are left out |

It answers whether there is a stamp, **not whose it is or whether it is genuine**. Black stamps, solid blue ones, stamps without a border and greyscale scans come out as `missing`; a printed red or blue frame with text of the same colour in it, or very large print in these colours, can pass for a stamp. Two stamps that overlap are often not found. [What was measured](ocr-evaluation.md#missing-stamps).

### With Mistral's SDK

Point `server_url` at the gateway, without `/v1`:

```python
import base64
from mistralai.client import Mistral

client = Mistral(api_key="your-virtual-key", server_url="http://127.0.0.1:4000", timeout_ms=600_000)
data = base64.b64encode(open("scan.pdf", "rb").read()).decode()
reply = client.ocr.process(
    model="pp-ocr",
    document={"type": "document_url", "document_url": f"data:application/pdf;base64,{data}"},
    pages=[0, 1],
)
for page in reply.pages:
    print(page.index, page.markdown)
```

Options of that API which this one does not have:

| Option | What happens |
| :--- | :--- |
| `bbox_annotation_format` | 400: pictures are not described |
| `document_annotation_prompt` | No effect, named in `warnings`; say which field you mean with `title` or `description` |
| `include_image_base64`, `table_format`, `confidence_scores_granularity` and others | The file is read as usual, and `warnings` lists `ignored_<option>` |
| `include_blocks` | Not needed: `blocks` are always there when there is a layout |

## Chat Completions

`POST /v1/chat/completions` is OpenAI-compatible; any OpenAI SDK works.

### Request

Exactly one image per request, as a base64 data URI in `image_url`. URLs are not fetched and PDFs are not accepted.

| Field | Values | Effect |
| :--- | :--- | :--- |
| `model` | `apple-vision`, `pp-ocr`, `hybrid-ocr`, `sikadeer-ocr`, `auto-ocr`, `paddleocr-vl`, `uzhi-ocr` | Picks the engine ([which one](ocr-models.md)) |
| `task` (in `extra_body` with the OpenAI SDK) | `text` (default), `markdown`, `json`, `kv` | `markdown`, `json`: `pp-ocr` and `hybrid-ocr` assemble the recognised lines with the layout and table models, with no language model; `sikadeer-ocr` reads the page with the full model; `apple-vision` uses native document recognition on macOS 26+ with `vision-docs-native` compiled. `kv`: `hybrid-ocr` and `sikadeer-ocr` only. `auto-ocr` has only `text` |
| `banned_chars` (in `extra_body`) | A string, up to 20,000 characters | `pp-ocr`, `hybrid-ocr` (`text`, `markdown`, `json`): no reader writes any of these characters, on top of the Simplified forms `OCR_LANGUAGES` already keeps out. Use it for forms of a locale the model confuses, such as `凈` in Taiwan. The caller owns the list; the gateway has no locale tables. The decoder that gives a disputed line its third reading generates text and cannot be held to a list: a reading that holds a banned character counts for nothing and the line stays marked |
| `char_boxes` (in `extra_body`) | `true` or `false` (default) | `pp-ocr`, `hybrid-ocr` (`text`, `markdown`, `json`): adds `lines[].chars`, see below |
| `response_format` | `{"type": "json_object"}` | `content` becomes a JSON string, see below |
| `stream` | Not supported | `true` returns 400 |

The OCR service takes PNG, JPEG, TIFF, WebP, BMP, and HEIC decoded with macOS ImageIO; any other format gets a 400. `paddleocr-vl`, `uzhi-ocr` and `redact` do not decode HEIC. EXIF orientation is applied first. Transparency is laid on white, or on black when what is shown is light; grey levels of 16 bits or floating point are brought down to 8 bits; CMYK, palettes and 1 bit images are converted as usual. A request may be up to 32 MB and an image up to 50 megapixels ([settings](configuration.md#settingsenv)).

### Response

A standard `chat.completion`; the recognition result is in `choices[0].message.content`.

- `finish_reason` `length` means the model output repeated or ran too long; review that page.
- Token counts in `usage` are always 0.

#### With `response_format` `json_object`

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
| `lines[].marked`, `status`, `agreement` | Review marks, `agreed` / `resolved` / `review`, agreement of the two readers | `hybrid-ocr`; in `pp-ocr` only a line under a stamp or another sheet has `marked` and `status: review` |
| `lines[].stamp` | `over`: [a stamp lies over this line](ocr-models.md#writing-under-a-stamp), and its `status` is always `review`; `text`: the line is that stamp's own text. Other lines do not have it | `pp-ocr`, `hybrid-ocr` |
| `lines[].sheet`, `cut_off`, `note`, `upward` | Which of the [sheets that overlap](ocr-models.md#receipts-and-notes-that-overlap) the line is on (1 is the lowest); `true` when another sheet covers part of the line (its `status` is always `review`); which sticky note it is on; `true` for a [line that runs up the page](ocr-models.md#lines-that-run-up-the-page). A line has only those that apply | `pp-ocr`, `hybrid-ocr` |
| `lines[].contradicted` | The number on this line does not agree with another; the value is the [code of the check](document-format.md#warnings-of-the-checks) | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `sheets`, `notes` | Where the sheets on top and the sticky notes are: `{sheet, polygon}`, `{note, polygon}`; absent when there are none | `pp-ocr`, `hybrid-ocr` |
| `warnings` | What the checks found: `{code, labels}`; absent when nothing disagrees | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `lines[].readings` | Each reader's own reading: `pp_ocrv6`, `sikadeer_flash` (with unsure positions), plus `sikadeer_decoder` on lines sent to the decoder | `hybrid-ocr` |
| `lines[].differences` | The stretches that differ, with both confidences | `hybrid-ocr` |
| `review`, `escalated` | Lines still to review; lines sent to the decoder | `hybrid-ocr`; `pp-ocr` has `review` only |
| `decoder` | What happened to the disputed lines: `used`, `not-needed` (no line to send), `off`, `absent`, `busy` (full queue full, the lines stay marked), `failed` | `hybrid-ocr` |
| `skew_degrees`, `rotation` | The skew preprocessing removed (a page lying aslant is turned by the lines found on it, 45 degrees at most); how far the page was turned counterclockwise to stand upright (0, 90, 180, 270); the `bbox` of `kv` is relative to the upright page | `rotation`: all but `apple-vision` |
| `quality` | What the page is like to read from: `score`, `defects` and the measures, as in [Image quality](document-format.md#image-quality); `null` for a blank page | `apple-vision`, `pp-ocr`, `hybrid-ocr` |
| `regions` | Layout regions in reading order: `type` (`doc_title`, `paragraph_title`, `text`, `table`, `seal`, `image`, `note` for a sticky note, and so on), `bbox`, `text`, and `html` for tables | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `fields` | Form fields: `key`, `value`, `confidence`, `bbox`, `review`; the rules are in [Fields of a form](#fields-of-a-form) | `markdown` and `json` of `pp-ocr`, `hybrid-ocr` |
| `stop`, `status` | `eos` is normal, `cap` and `loop` mean decoding was cut off; `repaired` means incomplete fields were left out, `invalid` that structured output does not match the schema | `sikadeer-ocr` and `kv` |

All three lines above are correct and all score 0.5. Vision reports only 0.3, 0.5 or 1.0, so do not use `confidence` as a pass mark.

`⟦…⟧` marks what a person should check. In `hybrid-ocr` a dispute between the readers is `⟦PP-OCRv6|Flash⟧`, and the marks go when the decoder reads the same as PP-OCRv6. When it reads anything else they stay as they are, and its reading is in `readings.sikadeer_decoder`. `kv` writes `⟦value|?⟧` for unmatched field values, and its `bbox` uses relative coordinates from 0 to 999. `pp-ocr` and the `text` task of `sikadeer-ocr` add no marks. A line under a stamp or another sheet may have none in the text either: look at `lines[].status`.

### Examples

curl:

```bash
{ printf '{"model":"apple-vision","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,'; base64 -i samples/hello.png | tr -d '\n'; printf '"}}]}]}'; } | curl -s http://127.0.0.1:4000/v1/chat/completions -H "Authorization: Bearer $OCR_API_KEY" -H "Content-Type: application/json" -d @-
```

Python:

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

`max_retries` makes the SDK back off and resend on a 429.

`client.py` renders a PDF page by page and sends each image:

```bash
uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr document.pdf
```

Pages that have a text layer do not need OCR.

## Reading the result

The same for both endpoints.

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

- After `sha256:` come the first 12 hex digits of the SHA-256 of the weights file, computed when the service loads the model. A file that [`fetch.sh`](../../services/ocr/fetch.sh) downloaded matches the hash written in the script; find an earlier release with, for example, `git log -S 9c09abf0957f -- services/ocr/fetch.sh`. The hashes of the full model are in its own `models/sikadeer-ocr/SHA256SUMS`, and the script pins the hash of that file.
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
{"error": {"message": "...", "type": "...", "param": null, "code": "429"}}
```

Go by the HTTP status and do not match on `message`: the gateway wraps the text of the service, as in `litellm.RateLimitError: … queue full (1 jobs), retry later`.

| Status | Meaning | Retry? | What to do |
| :--- | :--- | :--- | :--- |
| 400 | Something is wrong with the request or the image, `pages` is out of range, or the model does not exist (when the key is not limited to certain models) | No | Correct it and send again |
| 401 | Invalid key | No | Use another key |
| 403 | The key may not use this model, or the model does not exist (when the key is limited to certain models) | No | Change the model name or the permissions of the key |
| 413 | The request, the image or the number of pages is over the limit | No | Make it smaller, send batches, or use the Documents API |
| 415 | `/v1/ocr`: not a supported file format | No | Convert the file |
| 422 | `/v1/ocr`: a field has a wrong value, such as a misspelt `task` | No | Correct it and send again |
| 429 | The queue is full or the request waited in it too long, there is no memory for the request body, or the key reached a limit | Yes | Back off, send again, and lower the concurrency |
| 503 | Weights missing, workers being replaced, the OCR service behind `redact` is unreachable, or the database is | Yes | Send again later; if it lasts, tell the operator |
| 503 `Worker at capacity`, or the connection drops during the upload | The gateway holds as many requests as it [may](configuration.md#gateway-and-access) | Yes | Back off, send again, and lower the concurrency |
| 524 | Behind a Cloudflare Tunnel, the request took more than 125 seconds | No | Use the Documents API |

The services send `Retry-After` with a 429, but the gateway renames it to `llm_provider-retry-after` for `/v1/ocr` and Chat Completions. SDKs do not know that name, so clients use a backoff of their own (checked 2026-12). Errors of the [Documents API](documents-api.md) arrive unchanged, with `Retry-After` and the [stable error codes](document-format.md#errors).

Causes and fixes are in [Troubleshooting](troubleshooting.md#status-codes).

## All endpoints

| Address | Path | Key | Description |
| :--- | :--- | :--- | :--- |
| Gateway `:4000` | `POST /v1/ocr` | Yes | [Read an image or a short document](#the-ocr-endpoint) |
| | `POST /v1/chat/completions` | Yes | [Read one image](#chat-completions), or [de-identify](redact-api.md) |
| | `/v1/documents` | Yes | Whole PDFs, asynchronously: the [Documents API](documents-api.md) |
| | `GET /v1/models` | Yes | Models this key may use |
| | `/ui` | Password | Admin UI |
| | `GET /health/readiness` | No | Includes database status; not public through the Tunnel |
| | `GET /health/liveliness` | No | Whether the process is alive |
| OCR service `127.0.0.1:8001` | `GET /health` | No | Workers and queues; 503 if a worker pool failed to start |
| | `POST /v1/ocr`, `/v1/chat/completions` | No | For the gateway and local debugging; [how a direct call differs](document-format.md#how-to-ask-for-it) |
| Redact service `127.0.0.1:8002` | `GET /health` | No | Workers and queue; 503 if the workers failed to start |
| | `POST /v1/redact`, `/v1/chat/completions` | No | For the gateway and local debugging; `/v1/redact` exists only here |
| MLX OCR service `127.0.0.1:8004` | `GET /health` | No | Whether each model's weights are present |
| | `POST /v1/ocr`, `/v1/chat/completions` | No | `paddleocr-vl`, `uzhi-ocr`; for the gateway and local debugging |

### Service health

```json
{"status": "ok", "fast": "ready", "dual": "ready", "full": "ready",
 "lanes": {"fast": {"slots": 4, "queue": 64, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "dual": {"slots": 2, "queue": 32, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0},
           "full": {"slots": 1, "queue": 16, "pending": 0, "done": 0, "rejected": 0, "seconds": 1.0}},
 "cores": {"total": 8, "used": 0},
 "bodies": {"budget_mb": 2048, "used_mb": 0, "requests": 0, "rejected": 0},
 "merged_jobs": 0}
```

| Field | Meaning |
| :--- | :--- |
| `fast`, `dual`, `full` | The three process pools: `ready`, `loading`, `absent` (no weights) or `failed` |
| `slots`, `queue` | Worker processes, and places to wait |
| `pending`, `done`, `rejected` | In the service now; finished and turned away since start |
| `seconds` | Moving average of one job |
| `cores` | Cores the `fast` and `dual` pools share, and how many their jobs count for now; `used` can exceed `total`, because each pool may always run one job |
| `bodies` | Memory set aside for request bodies, how many requests hold it, and how many were turned away since start |
| `merged_jobs` | Requests whose disputed lines shared a decoder call |
| `inference` | Only with `OCR_COREML` on: the process that holds the GPU sessions is `running` or `down`. While it is down the workers read on their CPU, so the status stays `ok` |

A worker process that cannot load its models when it starts is replaced 5 seconds later, and if that one fails too, once more after another 30 seconds; a pool replaces one process at a time. A pool is `failed`, and `/health` answers 503, only while none of its processes is `ready` or `loading`: before the next try, or after the last one. A process waiting for its next try takes no job while another of its pool is `ready` or `loading`; when the whole pool has failed, requests still go to it, and one that succeeds makes it `ready`. After the last try it takes jobs as usual. The `workers` field of the redact service behaves the same way.
