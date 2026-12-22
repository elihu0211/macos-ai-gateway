# Security and stability answers

**English** · [繁體中文](../zh-TW/security.md)

For security teams, legal and audit staff, and architects. Each question gets its answer first, then the limits and what is not done yet. Do not treat anything marked "estimate" or "not tested" as a promise. Outside sources were checked in 2026-12.

| Question | State | In one line |
| :--- | :--- | :--- |
| [1. SSL inspection](#1-does-it-withstand-ssl-inspection-by-a-company-firewall) | Partly | Yes when the program trusts only our root certificate, no with the system trust store |
| [2. Encryption above TLS](#2-is-the-content-still-protected-when-https-is-broken) | No | TLS is the only layer; the server has to see the image to read it |
| [3. A false public key](#3-how-do-callers-know-the-certificate-is-the-real-one) | Procedure in place | Compare the SHA-256 fingerprint of the root certificate over a separate channel |
| [4. Written to the SSD](#4-are-files-written-to-the-ssd) | Yes | The documents API keeps the upload until the job ends and the result for 24 hours more |
| [5. Proof of deletion](#5-can-you-prove-a-file-is-destroyed) | No | A delete confirms that the file is gone, but leaves no record or signed receipt |
| [6. Left after a crash](#6-does-a-crash-leave-files-behind) | Yes, cleared on restart | Clean-up code does not run when a process is killed; the next start does it |
| [7. Keys](#7-where-are-the-keys-and-can-operators-export-them) | Partly | In the Keychain, but whoever can log in as the service account can export them |
| [8. Recorded content](#8-does-litellm-record-files-or-results) | Mostly | Images and results reach neither the database nor the logs; error messages do |
| [9. Network boundary](#9-how-is-inference-kept-apart-from-the-network) | Partly | The inference services listen on this machine only; the proxy has no rate limit |
| [10. Memory](#10-does-memory-run-out-when-many-people-upload-large-files) | Partly | Not with ordinary scans; it may when every limit is reached at once |
| [11. Engine](#11-which-engine-for-scans-tables-and-traditional-chinese) | Yes, except two columns | Small CTC models do the work, Vision is the fallback, a language model sees only the doubtful lines |
| [12. Hostile PDFs](#12-what-protects-against-a-hostile-pdf) | Partly | Scripts never run, and a crash or too much memory costs one job; there is no sandbox |

## Transport

### 1. Does it withstand SSL inspection by a company firewall

**Yes, when the calling program trusts only the root certificate of this server: interception then breaks the connection and no content leaks.** The Python client takes the root as `ca_file`, the examples as `--ca-file`; see [Hand out the root certificate](deploy-server.md#hand-out-the-root-certificate).

- **TLS 1.3 alone does not stop it.** The inspecting device signs a certificate with the company's own CA. A computer that already trusts that CA accepts it, whatever the TLS version.
- **Installing our root in the system trust store is not enough.** The company's root stays trusted next to it, and the interception still works.
- **Browsers no longer support public key pinning** (Chrome and Firefox removed HPKP), so this works only in programs we control.
- **The caller's IT has to exclude this host name from decryption**, or the connection keeps failing.

Not done: mutual TLS. It would stop a stolen key from being used on another computer, but does not replace the above: the server turns the inspecting device away, yet by then the file has already been handed to it.

### 2. Is the content still protected when HTTPS is broken

**No.** Images travel as base64 in JSON and PDFs as they are. Once TLS is opened, files, virtual keys and results are plain text.

- **"Zero knowledge" does not hold.** OCR has to read the image, so the server always sees plain text. Please do not claim otherwise.
- **Web Crypto in the browser does not stop someone who can change the traffic**, because they can also change the page that does the encrypting. This project has no upload page of its own either.
- **Send confidential documents over a LAN or VPN to Caddy.** TLS then ends on this Mac. A Cloudflare Tunnel ends it at Cloudflare, which can read the content.

Not done: envelope encryption (HPKE) for the documents API, so that only the OCR service can open a file. It is worth doing only when traffic must pass a third party, and the results have to be encrypted too.

### 3. How do callers know the certificate is the real one

**They compare the SHA-256 fingerprint of the root certificate over a channel other than the one the file came through**: a contract, a handover in person, or a phone number they already knew. `scripts/ca-fingerprint.sh` prints it on the server; the steps are in [Hand out the root certificate](deploy-server.md#hand-out-the-root-certificate).

- Compare the **root**. The server certificate gets a new key at every renewal, so checking it proves nothing.
- A fingerprint in the same e-mail as the file is useless: whoever can swap the file can swap the fingerprint.

## Retention and deletion

### 4. Are files written to the SSD

**The documents API writes them; `/v1/chat/completions` with a single image and the de-identification service do not write files themselves.**

| Written to | What | Kept for |
| :--- | :--- | :--- |
| The system's temporary folder, by the gateway and the OCR service | Uploads over 1 MiB | One request |
| `DOCUMENTS_DIR` | The original file | Until the job ends; at most 24 hours if it never does |
| `DOCUMENTS_DIR` | Text, positions and the original file name | 24 hours after completion (`DOCUMENTS_TTL_HOURS`), or until deleted |
| The swap files and sleep image of macOS | Pieces of any program's memory, images and text included | Up to the system; swap is always encrypted |

Only the service account can read the documents folder, and it is excluded from Time Machine.

- **There is no RAM disk.** One mounted the usual way can still be paged out to the SSD (inferred, not tested), and decoded images and text are in the memory of the programs anyway.
- **Overwriting does not clear old blocks on an SSD** (NIST SP 800-88r2). Encryption does, so [turn FileVault on](deploy-server.md#1-system-settings); the health check warns when it is off. FileVault protects a lost machine, not one where somebody is logged in.
- Callers who need files kept off the disk should send single images to `/v1/chat/completions`.

### 5. Can you prove a file is destroyed

**Not today.** `DELETE` reports success only once the file is really gone; when the disk refuses, it answers 500 and the service tries again every minute. But a deletion leaves no record, and there is no signed receipt.

- **A signed receipt proves less than it seems.** It proves that the server stated at some time that it deleted a certain file. It does not prove that no backup, snapshot or manual copy exists, or that the blocks of the SSD are cleared. If you build it, call it a deletion record, not a proof of destruction.
- **Verifiable erasure needs a key.** Encrypt each document with a key of its own and destroy the key to delete it. This only works if plain text never reached the disk, so the temporary folder above has to be dealt with first.

Neither is done. Ask your legal department whether a contract, the Personal Data Protection Act or rules of your industry require it.

### 6. Does a crash leave files behind

**Yes, until the service starts again.** The code has `try…finally`, but it does not run when a process is killed, memory runs out or power fails.

| Event | What stays | Cleared |
| :--- | :--- | :--- |
| Failed upload or wrong format | Nothing | At once |
| A worker process crashes, times out or takes too much memory | The original file | When the job ends, after the page was retried |
| The main process is killed, or power fails | The original file and the text of finished pages | On the next start: partial files at once, or again every minute while the disk refuses; unfinished jobs once they are completed |
| The service is stopped or uninstalled | Files and results | **Never by itself**; run `scripts/service.sh uninstall --documents` |

"Gone when the power is off" does not hold, because the documents are on the SSD.

## Keys and access

### 7. Where are the keys, and can operators export them

**The master key, salt key, admin password and database URL are in the login Keychain, not in an `.env` file. Whoever can log in as the service account can still export them.** The Keychain protects against stolen files, not against people using the same account.

- **Separate accounts keep operators out:** run the services under a macOS account of their own, whose password operators do not have, and give them no `sudo`. For administration, [switch to a personal admin account](operations.md#switch-to-a-personal-admin-account). The whole set-up with a dedicated account has not been tested.
- **The Secure Enclave cannot hold the master key.** It only keeps P-256 keys it made itself, and LiteLLM needs the key in plain text to work.
- **There is no private key for decryption**, because there is no encryption above TLS. The private key to guard is Caddy's root key: whoever has it can pose as any website to programs that trust the root.
- **Check how PostgreSQL authenticates local connections.** Homebrew's default asks for no password, so other accounts on the same Mac can connect.

### 8. Does LiteLLM record files or results

**Not for normal requests: images, prompts and results reach neither the database nor the logs.** Tested with marked fake data; the test caught the last step before the database and did not use a real one.

What stays is a usage record for 90 days: time, model, key alias, source IP, status, and the `user` and tags the caller fills in. Do not put names or case numbers there.

Gaps that remain:

- **Error messages of the services are stored in the database and logged word for word.** Today they are fixed sentences that quote nothing from the page, and an unexpected error is logged by its type only.
- **Two environment variables start recording content:** `STORE_PROMPTS_IN_SPEND_LOGS=true` overrides the settings file, and `LITELLM_LOG=DEBUG` logs prompts and results. Set neither in production.
- **An administrator can still connect an external logging service for a team and turn off the masking of its content.** The API accepts it; whether content is then really sent has not been tested. Models cannot be added there: they are loaded from `gateway/config.yaml` only. Keep that role to few people; there is no audit log of what administrators do.

Masking logs is not a defence: the filter built into LiteLLM knows the pattern of keys, not names or ID numbers. So the rule is not to write content at all, rather than to mask it afterwards.

### 9. How is inference kept apart from the network

| Part | Listens on | Notes |
| :--- | :--- | :--- |
| OCR and de-identification services | `127.0.0.1` | Fixed, no setting changes it |
| LiteLLM | `127.0.0.1` by default | `GATEWAY_HOST` can open it, but as plain HTTP, for tests only |
| Caddy | Every interface | Serves only the calling paths; the admin UI is for this machine by default; request sizes are limited |

- **The proxy has no rate limit.** The standard build of Caddy does not include one. LiteLLM can limit the rate and concurrency of each key, but you have to set it; see [Issue keys](deploy-server.md#8-issue-keys). Document uploads are not covered by the gateway's rate limits, only by a number of jobs.
- **`127.0.0.1` does not tell accounts apart.** Any program on the same Mac can use the inference services without a key, though it cannot see other callers' documents.
- **Do not point a Cloudflare Tunnel at Caddy.** Requests would seem to come from this machine, and the admin UI could become public (inferred, not tested).

## Memory, engines and hostile files

### 10. Does memory run out when many people upload large files

**Not with ordinary scans.** With every limit reached at once, the estimate is still more than a 24 GB machine has.

| Limits | Default | Setting |
| :--- | :--- | :--- |
| Requests the gateway handles at a time | 64, and 64 more waiting with their body unread | `GATEWAY_MAX_REQUESTS` |
| Request body / uploaded document | 32 MB / 50 MB | `OCR_MAX_BODY_MB`, `DOCUMENTS_MAX_MB` |
| All request bodies of one service together | 2 GB, then 429 | `OCR_BODY_BUDGET_MB`, `REDACT_BODY_BUDGET_MB` |
| Image | 50 megapixels | `OCR_MAX_MEGAPIXELS`, `REDACT_MAX_MEGAPIXELS` |
| Pages of a PDF | OCR 200, de-identification 20 | `DOCUMENTS_MAX_PAGES`, `REDACT_MAX_PAGES` |
| Waiting jobs | fast 64, dual 32, full 16 | `OCR_QUEUE_FAST` and so on |
| Unfinished documents | 10 per caller, 100 in total | `DOCUMENTS_MAX_ACTIVE_JOBS`, `DOCUMENTS_MAX_QUEUED_JOBS` |
| Time of one job | OCR 300 s, de-identification 900 s | `OCR_JOB_TIMEOUT`, `REDACT_JOB_TIMEOUT` |
| Memory of one worker process | fast and de-identification 4 GB, dual 5 GB; fast and dual double with CoreML on | `OCR_FAST_MAX_MEMORY_MB` and so on |
| **Memory of the full model's process** | **No limit** | `OCR_FULL_MAX_MEMORY_MB`; not measured on the GPU yet |

- Pixels, requests at a time and the content of a PDF decide how much memory is needed, not the size of the file.
- A process over its limit is replaced and the request gets a 503. This contains one bad page; it does not lower what all processes take together.
- On a 24 GB machine, lower the number of processes and the queue lengths; see [Tune concurrency](operations.md#tune-concurrency).
- Swapping is mainly a matter of speed: macOS always encrypts swap.

### 11. Which engine for scans, tables and Traditional Chinese

**`hybrid-ocr` (the default) or `pp-ocr`.** The work is done by small CTC recognition models, neither Vision nor a vision language model. When they misread, a single character is wrong and the confidence shows it; they do not make up fluent sentences.

| Content | Use |
| :--- | :--- |
| Many clear printed or scanned forms | `pp-ocr` |
| Handwriting, filled-in forms, mixed pages | `hybrid-ocr`: two readings check each other, and only doubtful lines go to the full model |
| Tables with lines | Either of the two, with `markdown` or `json` |
| No model downloaded, print only | `apple-vision`; it cannot read vertical text |

Error rates by layout are in the [OCR evaluation](ocr-evaluation.md); which model runs on the CPU or the GPU is in the [architecture](architecture.md).

- **The `text` output of a two-column page mixes the columns**, because lines are ordered by row. Not fixed yet. `markdown` and `json` follow the layout blocks, but two columns have not been measured.
- The error rates come from generated pages and public documents. **No real scans have been measured.**
- This project does not use a vision language model on MLX. The small ones are about as large as the full model used here, and no public scores for Traditional Chinese were found.

### 12. What protects against a hostile PDF

**Embedded scripts never run, and a parser that crashes, hangs or takes too much memory costs only that one job. But there is no sandbox, and the full model's process has no memory limit, so a PDF made to exhaust resources can still slow the service down.**

| Defence | State |
| :--- | :--- |
| JavaScript and XFA forms | Never run: the PDFium in use is built without them |
| Fetching outside addresses | Never: only what is in the request is read |
| Image formats | PNG, JPEG, TIFF, WebP and BMP only |
| Number and size of pages | Checked before a page is rendered |
| Crashes and hangs | Parsed in a separate process, which is replaced when it breaks; after two such pages in a row the rest of the document is not read |
| Memory limit | Checked every 0.1 seconds while a job runs; a process over it is replaced. **Not for the full model**, which also parses the PDFs sent to `sikadeer-ocr` |
| Output of de-identification | The PDF is rebuilt from pixels, without scripts, attachments or text of the original |
| Sandbox | **Not done** |

Checking the structure does not catch every decompression bomb; limiting resources does. Only holders of a valid key can send files, so issue keys per person and set rate limits.

## Not done yet

| Order | Item | Questions | Effort |
| :--- | :--- | :--- | :--- |
| 1 | A memory limit for the full model, once it has been measured on the GPU | 10, 12 | Small |
| 2 | Keep error texts out of the database, lock the two environment variables, default rate limits for keys | 8, 9 | Small |
| 3 | Check how PostgreSQL authenticates local connections; a dedicated service account, tested | 7 | Medium |
| 4 | Render PDFs in a sandboxed process of their own | 12 | Large |
| 5 | Reading order of two columns; one measurement with real documents | 11 | Medium |
| 6 | Deletion records | 5 | Medium |
| 7 | Mutual TLS (optional) | 1 | Medium |
| 8 | Envelope encryption, and a key for each document | 2, 5 | Large; only when a contract asks for it |

## What to tell customers

**You can say:**

- Traffic uses TLS. When the client program trusts only the root certificate of this system, interception by a company firewall breaks the connection instead of leaking content.
- Files uploaded through the documents API are deleted when the job ends, and results 24 hours after completion or on request.
- Images and results are not written to the gateway's database or logs. Usage records are kept for 90 days.
- Inference runs on this machine, and the inference services accept only local connections.

**Do not say:** zero knowledge, never touches the disk, completely destroyed, gone when the power is off, operators cannot get the keys.
