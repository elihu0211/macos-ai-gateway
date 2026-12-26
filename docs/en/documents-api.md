# Documents API: whole PDFs, asynchronously

**English** · [繁體中文](../zh-TW/documents-api.md)

For callers that send whole PDFs or multi-page images. An upload returns a job ID at once; the server splits the file into pages, reads several at a time, and you follow the progress, fetch the result and delete it. For a single image or a document of up to 5 pages, [`/v1/ocr`](api.md#the-ocr-endpoint) is enough; pages count from 0 there and from 1 here. You need a server installed as in [Deploy a server](deploy-server.md), with the OCR weights. Every field is defined in the [OpenAPI description](../openapi/documents.yaml).

The address is the one of the other endpoints: `http://127.0.0.1:4000` on the server, the public `https://` address from [other machines](deploy-server.md#10-let-other-machines-in).

| Method and path | What it does |
| :--- | :--- |
| `POST /v1/documents` | Upload; answers `202` with the job ID |
| `GET /v1/documents/{id}` | Progress and the state of every page |
| `GET /v1/documents/{id}/events` | Progress as Server-Sent Events |
| `GET /v1/documents/{id}/result` | The result, `format=json`, `text`, `markdown` or `document.v1` |
| `DELETE /v1/documents/{id}` | Cancel, delete the file and the results, and answer with the record of it |
| `GET /v1/documents/{id}/deletion-record` | The [signed deletion record](#deletion-records) of a document that is gone |

## One run from start to end

Takes `samples/hello.png` from this repo from upload to deletion. You need the environment of [Getting started](getting-started.md); run every command in the repo root.

**1. Start the services**, one terminal each:

```bash
services/ocr/run.sh
```

```bash
gateway/run.sh
```

**2. In a third terminal, make a key** (what this does is in [the next section](#1-let-a-key-use-the-documents-api)) and put the printed value in an environment variable. Run the rest in this same terminal:

```bash
scripts/documents-key.sh new my-app alice
```

```bash
export OCR_API_KEY=sk-the-key-just-printed
```

**3. Upload**, keeping the job ID:

```bash
ID=$(curl -sS http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -F file=@samples/hello.png -F model=pp-ocr | plutil -extract id raw -o - -) && echo "$ID"
```

**4. Wait until it is done.** It stops at `completed` or `failed`; anything else, or an error, is most often the key or a service, see [Errors](#errors):

```bash
while :; do
  STATUS=$(curl -sS http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY" | plutil -extract status raw -o - -)
  echo "$STATUS"
  case "$STATUS" in queued | processing) sleep 2 ;; *) break ;; esac
done
```

**5. Fetch the result:**

```bash
curl -sS "http://127.0.0.1:4000/v1/documents/$ID/result?format=text" -H "Authorization: Bearer $OCR_API_KEY"
```

With `format=json` (the default) the answer has this shape; the content is illustrative and only some fields are shown:

```json
{"id": "doc_…", "object": "document.result", "status": "completed", "model": "pp-ocr", "task": "text",
 "error": null, "pages": [{"page": 1, "status": "completed", "text": "Delivery note No.2026-1219\n…"}], "review": []}
```

**6. Delete.** Without this, the results are deleted by themselves after 24 hours:

```bash
curl -sS -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

## 1. Let a key use the documents API

An ordinary virtual key cannot: its `allowed_routes` must list the document paths. Make a new key on the server (printed once):

```bash
scripts/documents-key.sh new my-app alice
```

Or add the access to an existing key (paste it when asked; it is not echoed):

```bash
scripts/documents-key.sh grant
```

- The list is `llm_api_routes`, `info_routes`, `/v1/documents`, `/v1/documents/*`. Give the same when you call `/key/generate` yourself.
- A key that had no route list is **limited** to these paths afterwards.
- The master key may always use it.
- Jobs belong to the key's `user_id`: keys of one user see each other's jobs, a key without a user sees only its own. Anybody else gets `404`.
- The key's model restrictions apply.

## 2. Upload

```bash
curl -s http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr
```

| Field | Value | Default |
| :--- | :--- | :--- |
| `file` | PDF (without password), PNG, JPEG, TIFF (multi-page), WebP, BMP | required |
| `model` | `hybrid-ocr`, `pp-ocr`, `sikadeer-ocr`, `apple-vision`, `auto-ocr` ([how to choose](ocr-models.md)) | `hybrid-ocr` |
| `task` | `text`, `markdown`, `json`, `kv`; `apple-vision` and `auto-ocr` read `text` only and `pp-ocr` has no `kv`. For `pp-ocr` and `hybrid-ocr`, `markdown` and `json` assemble the recognised lines with the layout and table models | `text` |
| `dpi` | Resolution PDF pages are rendered at, 72 to 300 | 200 |
| `pages` | Read only these pages, for example `1-3,5`; they keep their numbers in the file. A page the file does not have makes the job `failed` | all |

The answer is `202`, a `Location` header, `Retry-After` saying when to ask, and the job:

```json
{"id": "doc_5785a2f700069d093cfe87c0", "object": "document", "status": "queued", "model": "hybrid-ocr",
 "task": "text", "filename": "scan.pdf", "bytes": 202394, "pages": {"total": null, "completed": 0, "failed": 0},
 "page_status": [], "review_lines": 0, "error": null, "created_at": 1797652000, "updated_at": 1797652000,
 "expires_at": 1797738400}
```

**Sending it again does not read it again**: with an `Idempotency-Key` (up to 255 characters), the same key with the same file and fields returns the original job and `Idempotent-Replayed: true`; with anything different it is `422`. A key lasts as long as its job and is private to the caller.

## 3. Follow the progress

```bash
curl -sN http://127.0.0.1:4000/v1/documents/$ID/events -H "Authorization: Bearer $OCR_API_KEY"
```

| Event | Content |
| :--- | :--- |
| `page` | One page finished or failed: `page`, `status`, `review_lines`, `error` |
| `progress` | The overall status or the counts changed |
| `done` | The final state of the job; the stream then ends |
| `deleted` | The job was deleted or expired |

Reconnect after a drop; finished pages are replayed first. A `: keepalive` line is sent every 15 seconds when nothing happens.

You may poll `GET /v1/documents/{id}` instead. While the job is unfinished the answer carries `Retry-After` (seconds, 2 for now): ask again after that long. A finished job has none. The header passes the gateway unchanged (checked 2026-12 with the pinned LiteLLM 1.113.7 in front of a stand-in service). A job is `queued`, `processing`, `completed` or `failed`; one failed page makes the job `failed`, and the other pages can still be fetched. On a key with an RPM limit, polling counts towards it and answers `429`; the event stream counts once.

## 4. Fetch the result

```bash
curl -s "http://127.0.0.1:4000/v1/documents/$ID/result?format=markdown" -H "Authorization: Bearer $OCR_API_KEY"
```

| `format` | Content |
| :--- | :--- |
| `json` (default) | `status`, `error`, `pages[]` and the list of places to check, `review[]` |
| `text` | Plain text, pages separated by a form feed `\f`; a failed page is empty |
| `markdown` | A section per page, with notes on review and failures |
| `document.v1` | The [common document format](document-format.md), the structure `/v1/ocr` answers with |

`409` means the job is not finished, or nothing could be read at all (damaged file, too many pages); the message says which.

Each item of `pages[]` has `page`, `status`, `error`, `text`, `width`, `height`, the fields of a [Chat Completions response](api.md#with-response_format-json_object), and:

| Field | Meaning |
| :--- | :--- |
| `decoder` | What happened to the disputed lines of `hybrid-ocr`: `used` (sent to the decoder), `not-needed`, `off` (by configuration), `absent` (no full weights) |
| `parse_status` | For structured tasks; `repaired` means incomplete fields were left out, `invalid` that `text` is not a valid structure |
| `review` | Places on this page a person should look at |

[`model_versions`](api.md#model-versions) is recorded per page: a document whose reading an update of the service fell into may have pages of different versions. A page that was not read has none.

### Places to check

`review[]` lists every place a person should look at; uncertain characters are written `⟦a|b⟧`; a line [under a stamp](ocr-models.md#writing-under-a-stamp) or another sheet, or with [an amount or date that does not agree](document-format.md#warnings-of-the-checks), is listed as a whole, with or without marks:

```json
{"page": 2, "line": 7, "text": "無機⟦懂泥|護藻⟧", "bbox": [458, 414, 790, 504]}
```

`sikadeer-ocr` and `kv` have no line boxes, so `bbox` is `null`; a page whose reading did not finish properly has an entry with `line: 0`. **An empty list does not mean everything is right**: confident mistakes were rare in [the measurements](ocr-evaluation.md), but spot-check fields that matter.

## 5. Delete

```bash
curl -s -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

A running job stops; the source file and the results are removed. `"deleted": true` means the file is no longer in the folder, and `record` is the signed record of this deletion.

If the disk refuses to delete the file, the answer is `500`: the results are deleted and the job can no longer be found, but the source file is still there. The service tries again every minute. Repeat the same `DELETE`; `200` or `404` means the file is gone. There is no record until the file really is.

### Deletion records

Every document that is gone leaves a record, whether a caller deleted it or it expired, kept for 1825 days (`DOCUMENTS_RECORD_DAYS`). Fetch it any time after the deletion:

```bash
curl -s http://127.0.0.1:4000/v1/documents/$ID/deletion-record -H "Authorization: Bearer $OCR_API_KEY" > record.json
```

```json
{"statement": "{\"bytes\":48213,…}", "signature": "-----BEGIN SSH SIGNATURE-----\n…", "key_id": "SHA256:…"}
```

`statement` is the signed text, itself JSON:

| Field | What |
| :--- | :--- |
| `id` | The document ID |
| `sha256`, `bytes` | Hash and size of the uploaded file; `sha256` is `null` for a document uploaded before records existed |
| `reason` | `requested` (by a caller) or `expired` |
| `created_at`, `file_deleted_at`, `results_deleted_at` | Unix times: received, file gone, results deleted |
| `covers`, `not_covered` | What the record speaks for, and what it does not |

The signed statement holds neither the file name nor the caller. Beside it the server keeps an owner code (the user ID of the key, or else a hash of the key), only so that nobody but the caller who uploaded the document can fetch it. For a document not deleted yet the answer is `409`.

**Checking** needs no server. Ask the administrator for the public key, `record-key.pub`, and do not take it from the same channel as the record. `jq` is part of macOS since 15:

```bash
jq -j .statement record.json > statement.json
```

```bash
jq -r .signature record.json > statement.sig
```

```bash
echo "documents $(cat record-key.pub)" > signers
```

```bash
ssh-keygen -Y verify -f signers -I documents -n deletion-record -s statement.sig < statement.json
```

It passes only with `Good "deletion-record" signature`.

**It is not a proof of destruction.** The signature says that the holder of this server's private key stated this, and that it was not changed since. It does not prove that no backup, snapshot or manual copy exists, or that the blocks of the SSD are cleared, and the times are the server's own clock. The record is written at the deletion; the signature is made when it is fetched.

**The administrator** gives callers the public key with the command below. The private key, `record-key`, is in the same folder, made when the service first starts and left out of Time Machine. If it is lost, a new one is made, and records fetched after that are checked with the new public key.

```bash
cat "$HOME/Library/Application Support/macos-ai-gateway/documents/record-key.pub"
```

## Runnable examples

| File | Needs |
| :--- | :--- |
| [`services/ocr/examples/documents.py`](../../services/ocr/examples/documents.py) | The Python standard library; idempotency key, reconnecting event stream, `429` backoff |
| [`services/ocr/examples/documents.sh`](../../services/ocr/examples/documents.sh) | Only `curl` and `plutil`, both part of macOS |

```bash
OCR_API_KEY=sk-... python3 services/ocr/examples/documents.py scan.pdf --format markdown
```

## What the server does

- **Queueing**: batch pages enter when a worker is free and take at most one waiting place, so they do not push out interactive requests. When the queue of the full model is full, batch work **waits**; disputed lines are never skipped.
- **Fairness**: callers take turns, so one long document does not hold up everybody else.
- **Retries**: a page whose worker crashed, timed out or took too much memory is tried once more. After two such pages in a row the rest of the document is not read; pages already read keep their results. Any other unexpected error is tried up to 3 times; a problem in the file itself is not retried.
- **Restarts**: work resumes where it stopped; finished pages are not read again.
- **Retention**: the source file is deleted when the job ends; results are deleted 24 hours after it finished. A job still unfinished past that is deleted too. Nothing is deleted while the service is off; it catches up at the next start.
- **Records**: deletion records stay in the same database until they are older than `DOCUMENTS_RECORD_DAYS`.
- **Privacy**: files and results stay in the OCR service's own folder ([where](configuration.md)). They are not written to the gateway database or the logs. `scripts/backup.sh` does not copy them, and the service excludes the folder from Time Machine backups when it starts. While an upload over 1 MB arrives, the gateway and the OCR service each hold a system temporary file of it. Use FileVault for encryption at rest. Deleting removes the file; it does not erase the blocks of the SSD.

## Limits

| What | Default | Beyond it |
| :--- | :--- | :--- |
| File size | 50 MB | `413` |
| Pages | 200 | The job is `failed` |
| Unfinished jobs of one caller | 10 | `429` with `Retry-After` |
| Unfinished jobs of everybody | 100 | `429` with `Retry-After` |

They can be changed in [the settings](configuration.md#settingsenv). Also:

- The upload (`POST`) is not subject to the gateway's rate and budget limits; the limits above apply. Reads and deletes count towards RPM.
- A blocked or revoked key keeps working for up to 30 seconds.
- One server has one job database; several servers do not share jobs.

## Errors

The shape is `{"error": {"message": "...", "type": "...", "code": "...", "retryable": false, "retry_after": null}}`; branch on `code` ([the codes](document-format.md#errors)).

| Status | Meaning |
| :--- | :--- |
| 400 | The file is empty, or the model cannot do that `task` |
| 401 | No key, or an invalid, blocked or expired one |
| 403 | The key has no documents access (section 1), or may not use the model |
| 404 | No such job (including somebody else's) |
| 409 | Not finished, nothing could be read, or not deleted yet so there is no record |
| 413 | File too large |
| 415 | Not a supported format |
| 422 | Invalid field value, or an `Idempotency-Key` reused for a different request |
| 429 | Too many unfinished jobs, or over the key's RPM |
| 500 | The gateway cannot reach the OCR service; for `DELETE`, the source file could not be deleted yet |
| 503 | Model weights missing, the gateway cannot confirm the key right now, or a record cannot be signed |
