# OCR specification

**English** · [繁體中文](../zh-TW/ocr-spec.md)

For people who maintain or evaluate OCR: what it is required to do, what the API design follows, what it trades off against mainstream services, and what is still missing. Fields are in the [API](api.md) and the [Documents API](documents-api.md), choosing an engine in [Choosing a model](ocr-models.md), and the pipeline in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Chinese). Painting out personal data is a different model, see the [De-identification specification](redact-spec.md).

## Scope

Read the text on images and whole documents, mainly printed and handwritten Traditional Chinese; return where each line is, compose Markdown, JSON or field values when asked, and mark what is uncertain.

Not done:

- **Painting out personal data.** That is the separate `redact` model, not a parameter of OCR: the two return different things (text and an image) and fail differently (a reading may come back with marks, a redaction had better fail as a whole). Google likewise keeps OCR (Vision, Document AI) and de-identification (Sensitive Data Protection) in separate services.
- **Taking URLs or cloud storage paths.** Only what is in the request.
- **Training custom models through the API.** Fine-tuning is offline scripts only, see the [architecture](../../services/ocr/docs/ARCHITECTURE.md#8-微調).

## Requirements

| # | Requirement | How it is met | How it is checked |
| :--- | :--- | :--- | :--- |
| O1 | All reading happens on this machine | Inference services listen on `127.0.0.1` and fetch no address; models come from the config file alone and cannot be added in the Admin UI | `store_model_in_db: false` in [`gateway/config.yaml`](../../gateway/config.yaml) and the addresses the services start on |
| O2 | Uncertain characters are visible | `hybrid-ocr` compares two readers, writes what it cannot settle as `⟦a\|b⟧` and lists it for review; a line under a stamp or another sheet, or with an amount or date that does not agree, is listed too, also with `pp-ocr` | `tests/test_arbiter.py`, `tests/test_stamps.py`, `tests/test_regions.py`, `tests/test_checks.py`, [measurements](ocr-evaluation.md) |
| O3 | On the default path no language model rewrites the page | With `hybrid-ocr`, only disputed lines that are mostly Chinese go to the full model, and only to confirm PP-OCRv6's reading; its own text never enters the result. An escalated `auto-ocr` page, and `paddleocr-vl`, `uzhi-ocr`, `sikadeer-ocr` and `kv`, have the model generate the page text | `tests/test_arbiter.py`, [measurements](ocr-evaluation.md#the-third-reading-only-confirms-pp-ocrv6) |
| O4 | A result points back to a place on the page | `apple-vision`, `pp-ocr` and `hybrid-ocr` give a box per line; the last two also a polygon and, when asked, a box per character. A pre-check escalation of `auto-ocr` leaves `lines` empty; a post-pass escalation keeps the `pp-ocr` boxes while `text` is the VLM output. `paddleocr-vl` and `uzhi-ocr` return text only | `tests/test_char_boxes.py` |
| O5 | A long document does not tie up the caller's connection | The Documents API answers `202` at once and reads page by page in the background | `services/ocr/tests/test_documents_api.py` |
| O6 | Sending again does not do the work again | `Idempotency-Key` | The same |
| O7 | Callers do not see each other's documents | A job belongs to the key's user, or to the key when it has none; anyone else gets `404` | The same |
| O8 | Retention is bounded, deletion possible and recorded | Automatic expiry, `DELETE`, a signed deletion record | The same |
| O9 | When it cannot keep up, it says no | Bounded queues and body memory answer `429`; documents also have a limit on unfinished jobs | `tests/test_queueing.py`, `services/ocr/tests/test_memory_limits.py` |
| O10 | A bad file only affects its own job | Type from content, a pixel limit, PDFs parsed in a sandboxed process, a worker replaced on timeout or too much memory | `tests/test_pdf_sandbox.py`, `services/ocr/tests/test_image_formats.py` |
| O11 | An off-the-shelf OpenAI client works | Chat Completions, with keys and routing by LiteLLM | CI's install job |
| O12 | A result can be traced to the weights that read it | Results carry [`model_versions`](api.md#model-versions), taken from the files that were loaded | `services/ocr/tests/test_model_versions.py` |

## API design

### Three kinds of call

| | Image or short document | One image, OpenAI format | Whole document |
| :--- | :--- | :--- | :--- |
| Endpoint | `POST /v1/ocr` | `POST /v1/chat/completions` | `POST /v1/documents` |
| Input | Multipart upload, or `document` in base64 | A base64 data URI, one per request | One file, multipart upload |
| Result | `document.v1` in the response | Text or a JSON string in the response | `202` with a job ID, then poll or follow SSE |
| Fits | New clients; up to 5 pages by default | Programs that already use an OpenAI SDK | Multi-page PDF and TIFF, or no wish to hold a connection |
| Retention | A PDF or TIFF has a temporary file until the request ends | Not written to disk | The file until the job ends, results until they expire ([Security](security.md)) |

States of a document job:

```mermaid
---
config:
  look: neo
---
stateDiagram-v2
    [*] --> queued: upload, 202
    queued --> processing: start splitting
    processing --> queued: splitting broke, retry
    processing --> completed: every page read
    processing --> failed: cannot open, too many pages, or a page failed
    completed --> [*]: DELETE or expiry
    failed --> [*]: DELETE or expiry
```

A job that is still queued or processing can be deleted too, and is deleted when it runs past the time limit.

### Fixed conventions

| Topic | Choice | Why |
| :--- | :--- | :--- |
| Inference format | OpenAI Chat Completions | Any OpenAI SDK works and the gateway supports it natively |
| Format of `/v1/ocr` | The request of Mistral's OCR API; the answer is `document.v1` with the fields of that API added | It is the OCR route built into the gateway, so keys, model limits, rates and usage apply as usual, and an existing SDK works. The gateway takes none of the formats of Google, Azure or AWS |
| Engine and output | `model` picks the engine, `task` picks `text`, `markdown`, `json` or `kv` | The engines trade off differently, so the caller chooses |
| Errors | OpenAI's `{"error": {…}}`; callers go by the status code | It is what the gateway passes on and SDKs parse; [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) Problem Details is not used |
| Coordinates | Pixels `[x0, y0, x1, y1]`, origin top left, with the page size; `kv` field boxes are relative, 0 to 999 | A box can be drawn straight on the image |
| Confidence | 0 to 1 per line; not comparable between engines | Engines compute it differently; `apple-vision` has three levels only |
| Model version | The first 12 hex digits of the SHA-256 of the weights file; for `apple-vision` the macOS version | No table of releases to keep up, and weights of your own never show as an official release |

### Asynchronous work and retries

| Topic | Standard or mainstream | Here |
| :--- | :--- | :--- |
| Long-running work | `202` with a status URL, or an operation resource ([AIP-151](https://google.aip.dev/151)) | `202` with `Location`; the resource carries its own `status`, plus SSE |
| Polling interval | The service suggests one (Azure advises at least 2 seconds, then longer each time) | `Retry-After: 2` on a `GET` of an unfinished job |
| Idempotency key | `Idempotency-Key` of the [IETF draft](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/) | The same header name |
| Same key, same payload | The original result | The original job, with `Idempotent-Replayed: true` |
| Same key, different payload | `422` | `422` |
| Retry before the first has finished | `409` | Creating a job finishes at once, so the same job comes back |
| The key | A UUID is recommended and its lifetime should be published | Optional, up to 255 characters, lives as long as the job |

The draft is not an RFC.

## Trade-offs against mainstream services

Limits of one request and one file:

| Service | Synchronous | Asynchronous | Page numbers | Traditional Chinese |
| :--- | :--- | :--- | :--- | :--- |
| This project (defaults, adjustable) | 32 MB, 5 pages | 50 MB, 200 pages | From 0 in `/v1/ocr`, from 1 in the Documents API | Printed and handwritten |
| [Google Document AI](https://docs.cloud.google.com/document-ai/docs/limits) | 40 MB, 15 pages | 1 GB, 500 pages | From 1 | Handwriting not stated |
| [Google Vision](https://docs.cloud.google.com/vision/quotas) | 20 MB an image; 5 pages of a PDF | 2,000 pages | From 1 | Handwriting not stated |
| [Azure Document Intelligence](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/service-limits) | None: always asynchronous | 500 MB, 2,000 pages (S0) | From 1 | Printed; handwriting lists Simplified only |
| [AWS Textract](https://docs.aws.amazon.com/textract/latest/dg/limits-document.html) | 10 MB, 1 page | 500 MB, 3,000 pages, from S3 only | No page selection | Printed; handwriting in English only |
| [Mistral OCR](https://docs.mistral.ai/resources/known-limitations) | 50 MB, 1,000 pages | Batch API | From 0 | Not stated |

| Mainstream practice | Here | Trade-off |
| :--- | :--- | :--- |
| Long documents as asynchronous jobs (Google, Azure, AWS) | The Documents API | Adopted, with progress over SSE as well |
| Results written to the caller's cloud storage (Google, Textract `OutputConfig`) | Results stay on the server until they expire | Not adopted: data does not leave the machine |
| Input given as a URL (Vision `imageUri`, Azure `urlSource`) | Only what is in the request | Not adopted: the server could be made to call out |
| A hierarchy of blocks, paragraphs, words and characters (Vision, Document AI, Textract) | Lines, with character boxes on request | No word level: Chinese has no word boundaries and the two readers are arbitrated by line |
| Markdown output (Mistral OCR) | `task=markdown`, the default of `/v1/ocr` | Adopted; layout and table models arrange the recognised lines, no language model rewrites them |
| Confidence values (all of them) | One per line | Adopted, and `hybrid-ocr` adds the second reading |
| Completion notifications (Textract SNS) | SSE | No webhooks: the server would have to call out |
| A handwriting flag (Azure `isHandwritten`, Textract `TextType`, Document AI `styleInfo`) | None | Gap |
| Page selection (the `pages` kind of parameter in Vision, Document AI, Azure, Mistral) | `pages` in `/v1/ocr` and the Documents API | Adopted |
| Image quality scores (Document AI) | `quality` of each page: a score, defects (text too small, blurry, faint, dark, noisy, text cut off) and the measures | Adopted, measured without a model; pages that are faint, dark or small are corrected before they are read ([measured](ocr-evaluation.md#image-quality)). Glare and a document cut off as a whole are not measured |
| Fields extracted by a prompt or schema (Mistral `document_annotation`) | `document_annotation_format` of `/v1/ocr` | The schema is adopted, but no language model writes the values: labels are matched with fields read on the page, so every value points back to its place. Prompts are not adopted |
| Choosing a version (Azure `api-version`, Document AI processor version, Vision `model`) | Path `/v1`, model versions fixed by the deployment | No choosing; results carry `model_versions`, which tells what read them |

## Limits and failures

The values are in [Configuration](configuration.md#settingsenv), and what each guards against in the [security answers](security.md).

| Situation | Behaviour |
| :--- | :--- |
| Queue full, no memory for the body, too many unfinished documents | `429`. The service sends `Retry-After`; on Chat Completions the gateway renames it ([API](api.md#errors)), on the Documents API it arrives as sent |
| Something wrong with the request or the file | `400`, `413`, `415`, `422`; do not retry |
| Model weights missing, a worker being replaced | `503` |
| The third reading is unavailable, one image | The dual read is returned, disputed lines keep their marks, `decoder` says why |
| The third reading is unavailable, a document | A full queue is waited for, a failure reads the page again; with no weights or with it switched off the marks stay |
| One page of a document cannot be read | The document is `failed`; the pages that were read can still be fetched |

## Security

| Risk | Basis | Current state |
| :--- | :--- | :--- |
| Reading another caller's object | [OWASP API1](https://api-security.owasp.org/editions/2023/en/0x11-t10) | Looked up by owner; someone else's is `404` |
| Resources exhausted | OWASP API4 | Size, pixels, pages, queues, job counts, time and memory are limited; document uploads are not under the gateway's rate limit, only the job counts |
| The server made to call out | OWASP API7 | No address is fetched |
| An admin setting sends content out | This project's security answers | An admin can still set up an external logging service for a team, and whether content is sent has not been tested; keep admin rights narrow ([Security](security.md)) |
| A disguised file type | [File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html) | Type from the file header, `Content-Type` not trusted |
| A file name with a path | The same | The server makes the stored name; the original is only displayed |
| Upload without permission | The same | The key is checked before the content is taken |
| Hostile content | The same | PDFs parsed in a sandbox; image decoding is not sandboxed; **no antivirus scan and no content rebuilding (CDR)** |

## Verification

```bash
scripts/test.sh
```

With the services running, `--live` adds a health check. Measure reading quality on your own data:

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

The error rates on record ([measurements](ocr-evaluation.md)) come from synthetic pages, synthetic handwriting and public documents; **no real scan has been measured**.

## Open decisions

None of these is done.

| Decision | Suggestion | What it needs |
| :--- | :--- | :--- |
| Versioning and deprecation policy | Within `/v1` only add fields, never change meaning; announce removal with `Deprecation` ([RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)) and `Sunset` ([RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)) | Decide first how long an old version is kept |
| Stable error codes through the gateway | The services and the Documents API have a fixed `error.code`; `/v1/ocr` and Chat Completions keep only the status after the gateway | Support in LiteLLM, or a conversion added to the gateway |
| Handwriting flag | Mark each line handwritten or printed | A classifier and evaluation data |
| An evaluation set of real paperwork | Set the bar for release on your own documents | Samples with invented personal data, and their ground truth |
| Completion notification | Not for now; if added, sign as [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md) does | Outbound connections and SSRF protection |
| `document.v1` for de-identification through the gateway | Not for now; use the `redact` model through the gateway | LiteLLM has no such route: [format](document-format.md#not-done-yet) |

## Sources

What mainstream services do, and their limits, was checked on 2026-12-23; read the originals again before relying on it.

- Google: [Cloud Vision OCR](https://docs.cloud.google.com/vision/docs/ocr), [Document AI process](https://docs.cloud.google.com/document-ai/docs/reference/rest/v1/projects.locations.processors/process), [ProcessOptions](https://docs.cloud.google.com/document-ai/docs/reference/rest/v1/ProcessOptions), [Enterprise Document OCR](https://docs.cloud.google.com/document-ai/docs/enterprise-document-ocr)
- Azure: [Document Intelligence response format](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response), [version migration](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/versioning/migration-guide-overview), [Read model](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/read), [languages](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/language-support/ocr)
- AWS: [StartDocumentTextDetection](https://docs.aws.amazon.com/textract/latest/dg/API_StartDocumentTextDetection.html), [Block](https://docs.aws.amazon.com/textract/latest/dg/API_Block.html)
- Mistral: [OCR API](https://docs.mistral.ai/api/endpoint/ocr), [Document processing](https://docs.mistral.ai/studio/document-processing)
- LiteLLM: [`/ocr`](https://docs.litellm.ai/docs/ocr)
