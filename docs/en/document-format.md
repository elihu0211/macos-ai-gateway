# Common document format `document.v1`

**English** · [繁體中文](../zh-TW/document-format.md)

For whoever decides on or builds the response format: one result structure for OCR, whole documents and de-identification. **What is built:** `POST /v1/ocr` of the gateway, `format=document.v1` of the Documents API, and `POST /v1/redact` when you call the redact service directly, all answer with this structure. `writing` and detection scores are still a proposal.

## Goals

- A caller writes one parser for single images, whole documents and de-identification.
- Layout, coordinates, disputes and failures are data fields, not something to parse out of a string.
- No existing caller breaks: the structure comes from new paths or a new `format`; the existing endpoints answer as before.

## How to ask for it

| Endpoint | Service | State |
| :--- | :--- | :--- |
| `POST /v1/ocr` | The gateway, `:4000`, with a key; see the [API](api.md#the-ocr-endpoint) | Built |
| `POST /v1/ocr` | The OCR service directly, `127.0.0.1:8001` | Built |
| `POST /v1/ocr` | The MLX OCR service directly, `127.0.0.1:8004` (`paddleocr-vl`, `uzhi-ocr`) | Built, but the answer is `{pages:[{index, markdown}], model, seconds}`, not `document.v1` |
| `POST /v1/redact` | The redact service directly, `127.0.0.1:8002` | Built; through the gateway use the [`redact` model](redact-api.md) |
| `GET /v1/documents/{id}/result?format=document.v1` | [Documents API](documents-api.md), through the gateway | Built |

`/v1/ocr` through the gateway takes a request written another way (`document`, `extra_body`, pages counted from 0) and adds fields in Mistral's format to the answer: see the [API](api.md#the-ocr-endpoint).

**Calling a service directly**, the request is one JSON object with the file in `file` (a base64 data URI). The other fields are those of the [OCR](api.md#request) and [de-identification](redact-api.md#request) requests, all at the top level; `task` is `text` by default. An unknown model gets a 404 and a malformed body a 422.

```json
{"file": "data:image/png;base64,…", "model": "pp-ocr", "task": "markdown"}
```

Both endpoints also take `multipart/form-data`: pick the file in the `file` field, the other fields as above; `entities` and `visual` of `redact` may be repeated or separated by commas.

```bash
curl -s http://127.0.0.1:8001/v1/ocr -F file=@scan.pdf -F model=pp-ocr -F pages=1-3
curl -s http://127.0.0.1:8002/v1/redact -F file=@scan.png -F entities=tw_id,phone -F 'fill=#FFFFFF'
```

`/v1/ocr` takes images, PDFs and multi-page TIFFs, and reads up to `OCR_SYNC_MAX_PAGES` ([5](configuration.md#settingsenv)) pages at once, one entry in `pages[]` each:

| Field | Content |
| :--- | :--- |
| `pages` | Which pages to read, for example `1-3,5`; omitted: all. `page` in the answer is the number in the file, `source.page_count` the pages the file has |
| `dpi` | Resolution a PDF is rendered at, 72 to 300, 200 by default |

More pages get `413`: ask in parts with `pages`, or hand the whole file to the [Documents API](documents-api.md). A PDF or TIFF has a temporary file while the request runs, deleted when it ends. If any page cannot be read, the whole request gets an error.

The [Postman collection](../postman/) has an example of every call.

The response body is the object below; its fields are also given as a [JSON Schema](../document.v1.schema.json). What `/v1/chat/completions` answers does not change.

## Structure

```json
{
  "schema": "document.v1",
  "id": "doc_5785a2f700069d093cfe87c0",
  "status": "completed",
  "model": "hybrid-ocr",
  "source": {"media_type": "application/pdf", "sha256": "9f2c…", "page_count": 1},
  "pages": [{
    "page": 1, "status": "ok", "width": 1654, "height": 2339, "rotation": 0,
    "quality": {"score": 1.0, "defects": [], "text_height": 38.0, "blur": 0.0, "contrast": 0.82,
                "brightness": 0.97, "noise": 0.004, "cut_off": 0.0},
    "text": "清運重量 230 公斤",
    "markdown": "清運重量 230 公斤",
    "lines": [{
      "id": "p1-l1", "text": "清運重量 230 公斤", "confidence": 0.93, "status": "review", "review": true,
      "bbox": [37, 142, 544, 199],
      "polygon": [[37, 142], [544, 142], [544, 199], [37, 199]],
      "writing": null
    }],
    "blocks": [{"id": "p1-b1", "type": "text", "bbox": [37, 142, 544, 199], "line_ids": ["p1-l1"], "html": null}],
    "fields": [],
    "model_versions": {"pp_ocrv6_rec": "sha256:9c09abf0957f"},
    "error": null
  }],
  "review": [{
    "page": 1, "line_id": "p1-l1", "reason": "readers_disagree",
    "alternatives": [{"text": "230", "source": "pp_ocrv6"}, {"text": "280", "source": "sikadeer_flash"}]
  }],
  "redactions": [],
  "output": null,
  "warnings": []
}
```

### Top level

| Field | Content |
| :--- | :--- |
| `schema` | Always `document.v1` |
| `model` | The engine that read, or `redact` |
| `id` | The document job's ID; `null` from `/v1/ocr` and `/v1/redact` |
| `status` | `completed` or `failed`. A document job with a failed page is `failed` and still gives the other pages; `/v1/ocr` and `/v1/redact` answer with an error instead |
| `source` | Type, SHA-256 and page count of the original file |
| `pages` | One result per page |
| `review` | Places a person should look at |
| `redactions` | What was painted out, see [de-identification](#de-identification) |
| `output` | A produced file: `{media_type, data}`, `data` being a data URI; de-identification only |
| `warnings` | `{page, code}`, for example `truncated` or `decoder_busy`, `ignored_<option>` for an option that had no effect, or one of the [warnings of the checks](#warnings-of-the-checks). `annotation_…` also has `field` and `labels`, see [Fields of a form](api.md#fields-of-a-form); `fields_unreadable` means the output of `task=kv` could not be parsed |
| `stamps`, `stamp_checks` | Only when `stamp_fields` was asked for: every red or blue stamp found, with its `color`, and for each field whether it has one, see [Missing stamps](api.md#missing-stamps). A check to look at has `review` set there and is not repeated in the top-level `review` |

### Page

| Field | Content |
| :--- | :--- |
| `page`, `status`, `error` | Page number from 1, `ok` or `failed`, and the [error object](#errors) of a failed page |
| `width`, `height`, `rotation` | Size in pixels of the original image; degrees counterclockwise the page was turned upright |
| `quality` | What the page is like to read from, see [Image quality](#image-quality); `null` for a blank page, a failed page, `sikadeer-ocr`, `kv` and de-identification |
| `text` | Plain text in [reading order](api.md#reading-order), without `⟦…⟧` marks |
| `markdown` | Only with `task=markdown`, otherwise `null`; `/v1/ocr` through the gateway always has a value, plain text for the other tasks |
| `lines` | Per line `id`, `text`, `confidence`, [`status`](#the-status-of-a-line), `review`, `bbox`, `polygon`, `writing`; also `chars` when `char_boxes` is asked for |
| `blocks` | Layout regions: `id`, `type`, `bbox`, `line_ids`, and `html` for a table. Only with `task` `markdown` or `json` |
| `fields` | Form fields: `key`, `value`, `confidence`, `bbox`, `review`. With `task` `markdown` or `json` they come from tables and "label: value" lines; with `kv` the full model finds them, without a confidence |
| `model_versions` | See [Model versions](api.md#model-versions) |

### Image quality

`pages[].quality` is measured on the image as it came, with no model, and where the writing is: sharp print beside a blurred photograph is a sharp page. It tells you whether to scan or photograph a page again before you rely on what was read from it:

| Field | Content |
| :--- | :--- |
| `score` | 0 to 1, that of the worst measure below: a sharp page that is too dark is not half good |
| `defects` | The defects that pull the score below 0.5: `text_too_small`, `blurry`, `faint`, `dark`, `noisy`, `text_cut_off` (writing that runs out of the image) |
| `text_height` | Median height of the lines, in pixels |
| `blur` | How much blur widens an edge, with the line height as 1; 0 on a sharp page |
| `contrast`, `brightness` | Contrast between writing and paper, and the level of the paper (of the writing, when it is light on a dark ground), with the whole range as 1 |
| `noise` | Standard deviation of the noise, with the contrast as 1 |
| `cut_off` | Share of the lines whose writing goes on to the edge of the image |

A page on which no line was found is measured as a whole, and `text_height`, `blur` and `cut_off` are `null`; with nothing on the page at all, `quality` itself is `null`, and a page too dark for anything to stand out on it is `dark` with a score of 0. Score and defects are graded for the engine that read the page: `apple-vision` draws its line boxes higher, and loses more to small writing, blur and noise; with the spreading of the levels (`preprocess.full_range`) turned off, faint and dark go by the limits for a page read as it came. How the limits were set, and which defects are corrected before reading, is in [OCR evaluation](ocr-evaluation.md#image-quality). Glare is not measured.

## Rules

| Rule | Reason |
| :--- | :--- |
| `lines`, `blocks` and `fields` are flat and point at each other by ID | No deep nesting to walk, and a new level breaks no old code |
| Coordinates are always pixels of the original image, `[x0, y0, x1, y1]`, origin top left | One unit; divide by the size for 0 to 1 ratios. Today's 0 to 999 boxes of `kv` have to be converted |
| `confidence` is 0 to 1, or `null` when the engine has none | No false precision; engines are not comparable |
| An engine without line boxes (`sikadeer-ocr`) gives empty `lines` and `blocks`, and still `text` | No invented places |
| `writing` is `printed`, `handwritten` or `null` | There is no classifier yet, so always `null` |
| A field without a value is `null` or an empty array, never left out; `chars` and `sheet` are the exceptions | A caller need not tell a missing field from an empty one |

### Disputes and review

`text` has no marks and reads as ordinary text. A disputed line takes the reading the arbiter chose, has `review` set to `true`, and `review[]` lists each reader's reading of the whole line.

`review[].reason` says why a person should look:

| `reason` | Meaning |
| :--- | :--- |
| `readers_disagree` | The readers differ; `alternatives` has the reading of each |
| `low_confidence` | `pp-ocr` or `hybrid-ocr` read the line with a `confidence` below 0.5; `alternatives` is empty. [Where the limit comes from](ocr-evaluation.md#low-confidence) |
| `under_stamp` | [A stamp lies over the line](ocr-models.md#writing-under-a-stamp), however sure the reader is. With `hybrid-ocr`, `alternatives` has the reading of each reader, which may be the same; with `pp-ocr` it is empty |
| `cut_off` | [Another sheet covers part of the line](ocr-models.md#receipts-and-notes-that-overlap): what was read is not the whole line |
| `amounts_…`, `amount_in_words_differs`, `sheet_…` | The number on the line does not agree with another, see [warnings of the checks](#warnings-of-the-checks) |

A form field with a confidence below 0.5 has `fields[].review` set to `true` as well. The confidence of `apple-vision` has another scale, so the limit does not apply to it.

**This changes how an unsure character shows.** Today's `⟦a|b⟧` stays in the text, so a caller that reads only `text` sees it (O2 in the [OCR specification](ocr-spec.md#requirements)); with `document.v1` it takes a look at `review`. So:

- When `review` is not empty, `text` is not confirmed content.
- A dispute without a line (`kv`, a page whose reading did not end normally) has `line_id: null`.

### Warnings of the checks

With `task` set to `markdown` or `json`, `warnings` has what the [checks of amounts and dates](ocr-models.md#checks-of-amounts-and-dates) found: `{page, code, labels}`, where `labels` are the labels or the content concerned. The `review` of those lines is `true`, and `review[].reason` is the same code.

| `code` | What does not agree |
| :--- | :--- |
| `amounts_do_not_multiply` | Quantity × unit price and the amount of the row |
| `amounts_do_not_add_up` | The items and the total |
| `amount_in_words_differs` | The total in Chinese words and in figures |
| `sheet_amounts_differ` | The amount paid or received on one of the sheets that overlap and the total on the other |
| `sheet_dates_differ` | The dates of sheets that overlap |

### Sheets that overlap

Where one sheet lies on another, `lines[]`, `blocks[]` and `fields[]` also have `sheet`: 1 is the lowest, and those on it count from 2. A page without overlapping sheets does not have it. A sticky note is a block of `type: "note"`.

### The `status` of a line

`lines[].status` says how the two readers compare on the line, with the values of [`lines[].status`](api.md#response) in Chat Completions. Only `hybrid-ocr` has two readers; with any other engine it is always `null`, also for a line of `pp-ocr` under a stamp (`review` in Chat Completions).

| `status` | Meaning |
| :--- | :--- |
| `agreed` | The two readers read the same; spacing and full or half width forms do not count as a difference |
| `resolved` | They differ and the line is settled: by score, or because the third reading is the same as PP-OCRv6's |
| `review` | They differ and the line is not settled, or [a stamp lies over the line](ocr-models.md#writing-under-a-stamp), or another sheet covers it, when the two readings may be the same. The `review` of the line is always `true` |

- **Whether a person has to look is still what `review` says.** `status` does not replace it: a line with a confidence below 0.5 can be `agreed` and have `review` set to `true`.
- **`agreed` does not mean correct.** Both readers can make the same mistake.
- **`resolved` can be wrong too, and the field does not say which way the line was settled.** Of the lines where the third reading was the same as PP-OCRv6's, 19% of 272 had an error ([measurement](ocr-evaluation.md#the-third-reading-only-confirms-pp-ocrv6)); there is no measurement for those settled by score.

### De-identification

`redact` answers with the same structure, holding places only:

- In `pages[]` only `page`, `status`, `width`, `height`, `model_versions` and `error` have values; `text` and `markdown` are `null`, and `lines`, `blocks` and `fields` are empty.
- `redactions[]` holds `{page, type, source, bbox}`, without what was painted out.
- `output` is the painted image or PDF; `null` with `dry_run`.
- If any page fails, the whole request fails and no partial result is returned ([fail closed](redact-spec.md#failure-model-and-privacy)).

### Errors

```json
{"error": {"type": "rate_limit_error", "code": "queue_full", "message": "…",
           "retryable": true, "retry_after": 2}}
```

`code` is a string that does not change; callers branch on it, not on `message`. Every error of the two services has this shape, `type` being `invalid_request_error` (4xx) or `server_error` (5xx). The interval is both in the body and in the `Retry-After` header. `/v1/ocr` and Chat Completions through the gateway use the gateway's own [error shape](api.md#errors), where this `code` appears only inside the text of `message`; the Documents API passes it on unchanged.

| `code` | Status | `retryable` |
| :--- | :--- | :--- |
| `invalid_request` | 400, 422 | No |
| `unauthenticated`, `permission_denied`, `not_found`, `conflict` | 401, 403, 404, 409 | No |
| `too_large` | 413 | No |
| `unsupported_media` | 415 | No |
| `queue_full` | 429 | Yes |
| `internal` | 500 | No |
| `unavailable` | 502, 503 | Yes |
| `page_failed` | A page of a document result that was not read | No |

## Compatibility

Within `document.v1` fields are only added and never change meaning; a change of meaning is `document.v2`. Callers ignore fields they do not know.

## Where the ideas come from

| Practice | Source |
| :--- | :--- |
| Flat arrays and references | Azure Document Intelligence, Amazon Textract |
| Fixed error codes | `reason` of Google's [AIP-193](https://google.aip.dev/193), Azure's `code` |
| A handwriting flag | Azure `isHandwritten`, Textract `TextType` |
| A quality score and named defects for each page | `imageQualityScores` of Google Document AI |
| Structure and Markdown together; the request format through the gateway | Mistral OCR |
| Status per page, a second reading, weight hashes, no personal data in answers | This project today |

Not taken:

- **Input by URL or cloud storage path:** the server could be made to connect out, and data would leave the machine.
- **Webhooks:** they need outbound connections, and SSE is enough.
- **A word level:** Chinese has no word boundaries.

## Not done yet

| What | Needs first |
| :--- | :--- |
| `/v1/redact` on the gateway, `:4000` | LiteLLM has no such route. A pass-through would have to check keys by itself and escape the rate limits and usage of the model; the `redact` model already works through the gateway, so this waits |
| Values for `writing`, detection scores for de-identification | Models and evaluation data |

## Open questions

| Question | Effect |
| :--- | :--- |
| Also give the text with its marks | Keeps today's property that reading the text alone shows disputes, at the cost of one more field. `markdown` still has the marks |
