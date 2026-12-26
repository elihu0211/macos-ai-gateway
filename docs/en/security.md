# Security and stability answers

**English** · [繁體中文](../zh-TW/security.md)

For security teams, legal and audit staff, and architects. Each question gets its answer first, then the limits and what is not done yet. Do not treat anything marked "estimate" or "not tested" as a promise. Outside sources were checked in 2026-12.

| Question | State | In one line |
| :--- | :--- | :--- |
| [1. SSL inspection](#1-does-it-withstand-ssl-inspection-by-a-company-firewall) | Cloudflare Tunnel: no. WireGuard: yes | The tunnel has a public certificate, and a computer that trusts the company's CA accepts the interception: ask their IT to exclude this host name. WireGuard accepts only the public keys that were exchanged |
| [2. Encryption above TLS](#2-is-the-content-still-protected-when-https-is-broken) | No | TLS or WireGuard is the only layer; the server sees the image, and so does Cloudflare when the call comes through its tunnel |
| [3. A false public key](#3-how-do-callers-know-the-certificate-is-the-real-one) | Ordinary HTTPS checks | The system trust store verifies it; the issuer shows whether a company device inspects the connection |
| [4. Written to the SSD](#4-are-files-written-to-the-ssd) | Yes | The documents API keeps the upload until the job ends and the result for 24 hours more |
| [5. Proof of deletion](#5-can-you-prove-a-file-is-destroyed) | Partly | A signed deletion record; it proves neither that no other copy exists nor that the blocks of the SSD are cleared |
| [6. Left after a crash](#6-does-a-crash-leave-files-behind) | Yes, cleared on restart | Clean-up code does not run when a process is killed; the next start does it |
| [7. Keys](#7-where-are-the-keys-and-can-operators-export-them) | Partly | In the Keychain, but whoever can log in as the service account can export them |
| [8. Recorded content](#8-does-litellm-record-files-or-results) | Mostly | Images and results reach neither the database nor the logs; error messages do |
| [9. Network boundary](#9-how-is-inference-kept-apart-from-the-network) | Partly | The inference services listen on this machine only; the public entry has no rate limit; a WireGuard peer reaches the admin UI |
| [10. Memory](#10-does-memory-run-out-when-many-people-upload-large-files) | Partly | Not with ordinary scans; it may when every limit is reached at once |
| [11. Engine](#11-which-engine-for-scans-tables-and-traditional-chinese) | Yes | Small CTC models do the default work, Vision is the fallback, and the language model of `hybrid-ocr` sees only the doubtful lines. An escalated `auto-ocr` page and the MLX models generate the page |
| [12. Hostile PDFs](#12-what-protects-against-a-hostile-pdf) | Yes | Scripts never run; a PDF is parsed in a sandboxed process, and too much time or memory costs one job |

## Transport

### 1. Does it withstand SSL inspection by a company firewall

**Not through Cloudflare Tunnel; through WireGuard it does.** The tunnel presents a public certificate. On a computer that already trusts the company's own CA, the inspecting device can open the connection and see files, keys and results. With the tunnel:

- **TLS 1.3 alone does not stop it.** The inspecting device signs a certificate with the company's own CA. A computer that already trusts that CA accepts it, whatever the TLS version.
- **Pinning the certificate is no way out.** Cloudflare replaces it regularly and [does not support pinning](https://developers.cloudflare.com/ssl/reference/certificate-pinning/).
- **Ask the caller's IT to exclude this host name from decryption.** Who issued the certificate received tells whether the connection is inspected, see [question 3](#3-how-do-callers-know-the-certificate-is-the-real-one).

[WireGuard](deploy-server.md#use-wireguard-instead) uses no certificate and does not care which CAs a computer trusts: each end accepts only the public key exchanged beforehand, and a device in between can let the traffic pass or stop it, nothing else. The way from the calling program to the peer's WireGuard is plain HTTP, though, and for the peer to protect.

### 2. Is the content still protected when HTTPS is broken

**No.** Images travel as base64 in JSON and PDFs as they are. Once TLS or WireGuard is opened, files, virtual keys and results are plain text.

- **"Zero knowledge" does not hold.** OCR has to read the image, so the server always sees plain text. Please do not claim otherwise.
- **Web Crypto in the browser does not stop someone who can change the traffic**, because they can also change the page that does the encrypting. This project has no upload page of its own either.
- **Do not send documents that no third party may see through Cloudflare Tunnel.** TLS ends at Cloudflare, which can read the content. Call through [WireGuard](deploy-server.md#use-wireguard-instead) or the [SSH tunnel](deploy-server.md#8-issue-keys), or process them on the server: the content is then opened only on this Mac.

Not done: envelope encryption (HPKE) for the documents API, so that only the OCR service can open a file. It is worth doing only when documents must travel through Cloudflare without it seeing them, and the results have to be encrypted too.

### 3. How do callers know the certificate is the real one

**The system trust store verifies it, as for any HTTPS site. Never turn verification off.** (WireGuard has no certificate: take the public key from an administrator you really know.) Cloudflare obtains the certificate; [Let's Encrypt, Google Trust Services or SSL.com issues it](https://developers.cloudflare.com/ssl/reference/certificate-authorities/), it is [valid for 90 days](https://developers.cloudflare.com/ssl/reference/certificate-validity-periods/) and replaced automatically, so do not compare fingerprints.

Look at the issuer on the caller's side; if it is the company's own CA, the connection is opened on the way:

```bash
openssl s_client -connect ai.example.com:443 -servername ai.example.com </dev/null 2>/dev/null | openssl x509 -noout -issuer
```

## Retention and deletion

### 4. Are files written to the SSD

**The documents API writes them; `/v1/ocr` keeps a temporary file while it reads a PDF or TIFF; single images and the de-identification service are not written to files.**

| Written to | What | Kept for |
| :--- | :--- | :--- |
| The system's temporary folder, by the gateway and the OCR service | Uploads over 1 MiB, and the PDFs and TIFFs of `/v1/ocr` | One request |
| `DOCUMENTS_DIR` | The original file | Until the job ends; at most 24 hours if it never does |
| `DOCUMENTS_DIR` | Text, positions and the original file name | 24 hours after completion (`DOCUMENTS_TTL_HOURS`), or until deleted |
| `DOCUMENTS_DIR` | Deletion records: document ID, hash and size of the file, times, owner code | 1825 days (`DOCUMENTS_RECORD_DAYS`) |
| The swap files and sleep image of macOS | Pieces of any program's memory, images and text included | Up to the system; swap is always encrypted |

Only the service account can read the documents folder, and it is excluded from Time Machine.

- **There is no RAM disk.** One mounted the usual way can still be paged out to the SSD (inferred, not tested), and decoded images and text are in the memory of the programs anyway.
- **Overwriting does not clear old blocks on an SSD** (NIST SP 800-88r2). Encryption does, so [turn FileVault on](deploy-server.md#1-system-settings); the health check warns when it is off. FileVault protects a lost machine, not one where somebody is logged in.
- Callers who need files kept off the disk should send single images in base64, to `/v1/chat/completions` or `/v1/ocr`.

### 5. Can you prove a file is destroyed

**A signed deletion record can be shown; destruction cannot be proved.** When a document is deleted or expires, the server keeps a record and signs it, and the receiver checks it offline with the public key, see [deletion records](documents-api.md#deletion-records). The record is written only once the file is really gone; when the disk refuses, `DELETE` answers 500 and the service tries again every minute.

- **It proves a limited thing.** That the server stated it deleted a file with a certain hash, and that the statement was not changed since. It does not prove that no backup, snapshot or manual copy exists, or that the blocks of the SSD are cleared. Call it a deletion record, not a proof of destruction.
- **A record is data too.** With the hash, whoever holds the same file can confirm that it was processed; the owner code may be a user ID. Shorten `DOCUMENTS_RECORD_DAYS` if records need not stay that long.
- **The operator could still forge one.** The private key is on the server: whoever can log in as the service account can sign anything and remove records. There is no third-party timestamp.
- **Verifiable erasure needs a key.** Encrypt each document with a key of its own and destroy the key to delete it. This only works if plain text never reached the disk, so the temporary folder above has to be dealt with first. Not done.

Ask your legal department whether a contract requires it, how long records must be kept, and how the Personal Data Protection Act or the rules of your industry apply.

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
- **There is no private key for decryption**, because there is no encryption above TLS. What to guard for the public entry are the [two credentials](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/local-management/tunnel-permissions/) in `~/.cloudflared/`: `cert.pem` manages every tunnel of the account, so delete it after the set-up; `<UUID>.json` runs this tunnel, and whoever has it could start a second connector and receive part of the requests (inferred, not tested).
- **The private key of WireGuard is in the login Keychain too** (`WIREGUARD_PRIVATE_KEY`). It reaches wireproxy through the environment at the start and is not written to the configuration. Whoever has it can pose as this Mac towards the peers and receive the files and keys they send. If it leaks, [change it](deploy-server.md#what-to-know-when-using-it) and have the peers replace the public key.
- **Make PostgreSQL ask for a password.** Homebrew's default asks for none, so other accounts on the same Mac can read and change the database. `healthcheck.sh` warns when it does; [step 4 of the deployment](deploy-server.md#4-install-the-tools) says how to change it.

### 8. Does LiteLLM record files or results

**Not for normal requests: images, prompts and results reach neither the database nor the logs.** Tested with marked fake data; the test caught the last step before the database and did not use a real one.

What stays is a usage record for 90 days: time, model, key alias, source IP, status, and the `user` and tags the caller fills in. Do not put names or case numbers there.

Two environment variables of LiteLLM would start recording content, so `settings.env` cannot turn them on: the gateway always starts with `STORE_PROMPTS_IN_SPEND_LOGS=false`, and it does not start with `LITELLM_LOG=DEBUG`.

Gaps that remain:

- **The gateway's log has the error messages of the services word for word.** The database keeps only the status of a failed request (rows from before this change keep their text until they expire). Today the messages are fixed sentences that quote nothing from the page, and an unexpected error is logged by its type only.
- **An administrator can still connect an external logging service for a team and turn off the masking of its content.** The API accepts it; whether content is then really sent has not been tested. Models cannot be added there: they are loaded from `gateway/config.yaml` only. Keep that role to few people; there is no audit log of what administrators do.

Masking logs is not a defence: the filter built into LiteLLM knows the pattern of keys, not names or ID numbers. So the rule is not to write content at all, rather than to mask it afterwards.

### 9. How is inference kept apart from the network

| Part | Listens on | Notes |
| :--- | :--- | :--- |
| OCR and de-identification services | `127.0.0.1` | Fixed, no setting changes it |
| LiteLLM | `127.0.0.1` by default | `GATEWAY_HOST` can open it, but as plain HTTP, for tests only |
| `cloudflared` | No inbound port; one metrics port on this machine | Connects out to Cloudflare and forwards only the calling paths; the admin UI is not published |
| `wireproxy` (WireGuard) | TCP 4000 of the VPN address, which is on no network interface of this Mac; a random UDP port to connect out; one status port on this machine | Only peers whose public key was exchanged can connect; it forwards whole connections, whatever the path. The status port shows the peers' public keys, addresses and byte counts to any program on this Mac, and no private key |

- **The public entry has no rate limit.** Cloudflare Free has [one rate limiting rule, which counts by IP only](https://developers.cloudflare.com/waf/rate-limiting-rules/), and the deployment steps do not set it. LiteLLM limits each key instead: a new one gets 16 requests at a time and 600 a minute unless you [give it others](deploy-server.md#8-issue-keys). Keys made before this default have no limit until you set one. Document uploads are not covered by the gateway's rate limits, only by a number of jobs.
- **A WireGuard peer reaches the admin UI and the management API.** Unlike Cloudflare Tunnel it cannot let only the calling paths through, so the login and the keys are all that stand in between. Use a firewall or network policy on the peer's side to restrict who can connect, and never give a peer the master key.
- **`127.0.0.1` does not tell accounts apart.** Any program on the same Mac can use the inference services without a key, though it cannot see other callers' documents.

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
| Memory of one worker process | fast and de-identification 4 GB, dual 5 GB, the full model 14 GB | `OCR_FAST_MAX_MEMORY_MB` and so on |
| Memory of the PDF parser | 1.5 GB, on top of the worker's; one beside each worker that has a PDF | `PDF_MAX_MEMORY_MB` |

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
| Mixed difficulty, and a rewritten page is acceptable | `auto-ocr`: `pp-ocr` first, then `paddleocr-vl` for a hard page |
| A vision language model on purpose | `paddleocr-vl` or `uzhi-ocr`: they generate the page text |

Error rates by layout are in the [OCR evaluation](ocr-evaluation.md); which model runs on the CPU or the GPU is in the [architecture](architecture.md).

- The `text` of a page set in columns is read column by column; the [API reference](api.md#reading-order) says how that is told and where it fails. `markdown` and `json` follow the layout blocks, but pages in columns have not been measured.
- The error rates come from generated pages and public documents. **No real scans have been measured.**
- `paddleocr-vl` and `uzhi-ocr` are vision language models on MLX and generate the page text. This repository has no Traditional Chinese error rates for them.

### 12. What protects against a hostile PDF

**Embedded scripts never run. A PDF is parsed in a sandboxed process of its own: a parser that is broken into cannot read other files, write or connect, and one that takes too much time or memory is ended and costs only that job.**

| Defence | State |
| :--- | :--- |
| JavaScript and XFA forms | Never run: the PDFium in use is built without them |
| Fetching outside addresses | Never: only what is in the request is read |
| Image formats | The Documents API, de-identification and MLX OCR take PNG, JPEG, TIFF, WebP and BMP. Chat Completions and a single-image `/v1/ocr` on the OCR service also decode HEIC with macOS ImageIO |
| Number and size of pages | Checked before a page is rendered |
| Sandbox | Each PDF has its own parser process in a macOS sandbox that denies everything by default: it reads system files, fonts, its own Python and that one upload, writes nothing, has no network, starts no program, reaches no other process and gets none of the environment of the service |
| Time and memory | A page that takes more than 30 s, or a parser over 1.5 GB (looked at every 0.05 s), ends the parser and gives a 503; `PDF_TIMEOUT`, `PDF_MAX_MEMORY_MB` |
| Bad pages in a row | After two pages in a row that break the parser or the worker, the rest of the document is not read |
| Output of de-identification | The PDF is rebuilt from pixels, without scripts, attachments or text of the original |

- **Images have no sandbox.** Pillow decodes PNG, JPEG and the rest in the worker process; the list of formats, the pixel limit and the memory limit of the worker are what holds there. HEIC on the OCR service is decoded by macOS ImageIO in the worker process.
- The sandbox is entered with `sandbox_init`. Apple calls it deprecated, and offers a program no other way to close itself in; where it fails, no PDF is parsed.
- The cost: about 0.06 s more for each page of an OCR document (measured here in 2026-12: an A4 page at 200 dpi took 70 ms to render instead of 10).
- A heavy file that stays within the limits still occupies a worker. Checking the structure does not catch every decompression bomb; limiting resources does. Only holders of a valid key can send files, so issue keys per person and set rate limits.

## Not done yet

| Order | Item | Questions | Effort |
| :--- | :--- | :--- | :--- |
| 1 | A dedicated service account, tested | 7 | Medium |
| 2 | Measure recognition and the order of columns once with real documents | 11 | Medium |
| 3 | Envelope encryption, and a key for each document | 2, 5 | Large; only when a contract asks for it |

## What to tell customers

**You can say:**

- Calls through Cloudflare Tunnel use TLS, which ends at Cloudflare before they are passed on to the server; Cloudflare is a third party that can see the content.
- Calls through WireGuard are encrypted between the two ends, and no third party opens them on the way.
- Files uploaded through the documents API are deleted when the job ends, and results 24 hours after completion or on request.
- Images and results are not written to the gateway's database or logs. Usage records are kept for 90 days.
- After a document is deleted, a deletion record signed by the server can be had.
- Inference runs on this machine, and the inference services accept only local connections.

**Do not say:** zero knowledge, end-to-end encrypted, only we can see the content, never touches the disk, completely destroyed, gone when the power is off, operators cannot get the keys.
