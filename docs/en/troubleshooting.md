# Troubleshooting

**English** · [繁體中文](../zh-TW/troubleshooting.md)

Start from what you see. Logs are in `~/Library/Logs/macos-ai-gateway/`: `ocr.log`, `redact.log`, `mlx-ocr.log`, `gateway.log`, `backup.log`.

## Install and start

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `error: PostgreSQL does not answer on port 5432` | Not running, or on another port | `brew services start postgresql@18`; for another port set `PGPORT` in `settings.env` |
| `error: launchd cannot read Documents, Desktop or Downloads` | macOS privacy protection | Move the project, for example to `~/macos-ai-gateway`, and run `scripts/setup.sh` again |
| `service.sh install` prints `Bootstrap failed` | The account is not logged in to the desktop | Log in through Screen Sharing and run it again |
| `User interaction is not allowed` | The Keychain is locked in SSH | `security unlock-keychain` |
| `error: database litellm exists but the Keychain has no LITELLM_SALT_KEY` | Different account, or the item was deleted | Put the original value back as in [Move to another machine](operations.md#move-to-another-machine) |
| The gateway keeps restarting | It cannot reach the database at start | Start PostgreSQL; launchd retries |
| `/ui` returns 404 | A LiteLLM version without the Admin UI | Run `scripts/setup.sh` again with the locked versions |
| Downloading weights answers 401 or 403, or `… was not downloaded, and the OCR service needs it` appears | The terms on the model page are not accepted, or the token cannot read gated repositories | Accept the terms and make the token as in [deployment step 5](deploy-server.md#5-get-access-to-the-models), then run `services/ocr/fetch.sh` again |
| Starting PostgreSQL by hand with `pg_ctl` fails: `postmaster became multithreaded during startup` | No valid locale | Use `brew services start postgresql@18`, which sets `LC_ALL`, or set `LC_ALL` yourself first |
| Adding a model in the Admin UI says `Set 'STORE_MODEL_IN_DB='True'`, or models added there are gone | Models are loaded from `gateway/config.yaml` only | Do not set the variable; [change that file](operations.md#change-settings) on a development machine, then update the server |
| Services are gone after a reboot | Nobody has logged in | See [Server deployment](deploy-server.md#2-decide-how-to-recover-after-a-reboot) |
| `/health` answers 503 with `failed`, and the log says `worker failed to start: …` | A worker process could not load its models when it started | The service replaces the process and tries twice more, after 5 and 30 s (`starting the worker process again` in the log). If it stays `failed`, fix what follows `worker failed to start:`, then run `scripts/service.sh restart` |
| With `OCR_COREML=true`, the first start takes longer, up to a minute or two on an older Mac, and a request in that time may time out | Core ML compiles the detector for 3 page sizes and reader A for 6 widths once; `/health` shows `loading` for the pool meanwhile | Wait for `CoreML: det on the GPU for 3 of 3 shapes` and `CoreML: rec on the GPU for 6 of 6 shapes` in `ocr.log`, then retry. A request waits at most 300 s, the smoke test's included, and `HEALTH_TRIES` does not change that: `/health` answers while the pool is still loading. Shapes already compiled are kept in `var/coreml`, so a second try is shorter and later starts just load them |
| With `OCR_COREML=true` the machine swaps or worker processes are killed | The inference process takes about 9 GB, and more with extra shapes or a larger batch in `coreml:` (see it with `footprint`; the resident size does not show GPU memory) | Lower `OCR_FAST_WORKERS` and `OCR_DUAL_WORKERS` in `settings.env` (3 `fast` processes read nearly as many pages as 9), or remove `OCR_COREML`, and run `scripts/service.sh restart` |
| `ocr.log` says `CoreML: … stays on the CPU` or `no CoreML provider` | A shape did not compile, or ONNX Runtime has no Core ML provider | The CPU does that work and the results are valid, only slower; delete `var/coreml` and restart to build again, or set `OCR_COREML=false` to stop trying |

## Calls from other machines

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Certificate error, or `Untrusted` from the Python client | A firewall on the way inspects TLS, or the hostname is more than one level below the domain and the certificate does not cover it | On the caller, [see who issued the certificate](security.md#3-how-do-callers-know-the-certificate-is-the-real-one): if that is the company's authority, ask IT to exclude this host from decryption. Use a hostname of one level, such as `ai.example.com`. Never turn verification off |
| 403 with `error code: 1010` | Cloudflare's Browser Integrity Check refuses the caller's User-Agent, such as the default one of Python's `urllib` | [Turn it off for this hostname](deploy-server.md#settings-at-cloudflare), or have the program send a `User-Agent` of its own |
| `cloudflared` keeps restarting and logs ``use `cloudflared tunnel run` to start tunnel`` | The service definition written by `cloudflared service install` lacks `tunnel run` | [Add the two arguments](deploy-server.md#run-it-as-a-service) |
| 404 on `/ui` at the public address | The tunnel publishes only the calling paths | Use the [SSH tunnel](deploy-server.md#8-issue-keys) to port 4000 |
| `wireguard` keeps restarting | The last line of `wireguard.log` says why: the configuration, the program or the key is missing, or the host name in `Endpoint` cannot be looked up | Correct what it names and check with `scripts/wireguard.sh --check` |
| `wireguard` is `running` but the peer cannot connect, and `wireguard.log` repeats `Handshake did not complete` | The peer does not answer: a wrong public key or `Endpoint`, or a firewall stops UDP | Compare the public keys and the port on both ends; the peer's firewall has to let that UDP port in, and the network of this Mac has to let UDP out |
| `wireguard.log` has a line with `starting again` every few minutes | No peer answers, so it starts again to find them | As in the row above. Harmless while the peers are off on purpose |
| `Received handshake response` is there, but the peer cannot reach the VPN address | The VPN addresses of the two ends do not match | The `Address` of one end has to be in the `AllowedIPs` of the other |
| A call through WireGuard gets no answer until it times out | The gateway is down | Look at `gateway` in `scripts/service.sh status`; [why it does not fail at once](deploy-server.md#what-to-know-when-using-it) |
| 524 through Cloudflare | No answer within 125 seconds | Use the [Documents API](documents-api.md), send smaller pages, or lower concurrency |

## Status codes

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| 400 `image_url must be an inline data:...;base64, URI` | A URL was sent | Send a base64 data URI |
| 400 `cannot decode image` | A broken file, or a format that path does not take. Chat Completions and a single-image `/v1/ocr` on the OCR service take PNG, JPEG, TIFF, WebP, BMP and HEIC. De-identification and MLX OCR take the first five, and the error text names `PNG, JPEG, TIFF, WebP or BMP` | For HEIC on de-identification or MLX OCR: `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |
| 401 | Wrong or expired key | Check the virtual key in the Admin UI |
| 403 `not available for this API key` | The key may not use that model, or `model` is misspelled | Change the key's model list; the names are `apple-vision`, `pp-ocr`, `hybrid-ocr`, `sikadeer-ocr`, `auto-ocr`, `paddleocr-vl`, `uzhi-ocr`, `redact` |
| 400 `Invalid model name passed in` | Misspelled `model` with a key that is not limited to certain models, the master key included | Fix the name |
| `task`, `dpi` or `char_boxes` of `/v1/ocr` has no effect and gives no error | It is at the top level of the request, where the gateway drops it | Put it inside [`extra_body`](api.md#what-to-send) |
| `/v1/ocr` read the page after the one you wanted | `pages` counts from 0 through the gateway | Subtract 1; only the [Documents API](documents-api.md) counts from 1 |
| 400 `invalid provider: openai` | `/v1/ocr` was called with `redact` | De-identify through [Chat Completions](redact-api.md) |
| 413 `… pages; this endpoint reads up to …` | More pages than `/v1/ocr` reads at once | Send batches with `pages`, or use the Documents API |
| 415 `not a PDF, PNG, …` | `/v1/ocr` or the Documents API got another format or a broken file; HEIC on the Documents API gets this too | Convert it to a supported format |
| 413 `request body larger than 32 MB` or `image larger than 50 megapixels` | Over the limit | Shrink or split the image |
| 429 `request bodies already take …` | The requests being served hold as many megabytes as `OCR_BODY_BUDGET_MB` or `REDACT_BODY_BUDGET_MB` allows | Back off and retry, send smaller images, or lower concurrency; raise the setting if there is memory to spare |
| 429 `Rate limit exceeded for api_key …` | The key is at its limit of requests at a time or a minute, which the message names | Lower the caller's concurrency, or raise the limits of that key in the Admin UI; the default for new keys is [a setting](configuration.md#gateway-and-access) |
| A failed request has no error text on the **Logs** page | It is not stored in the database, on purpose | Search `gateway.log` for the time of the request |
| 429 `queue full` | More load than it can handle | Back off and retry, or lower concurrency; if it persists see [Tune concurrency](operations.md#tune-concurrency) |
| 503 `Worker at capacity` | The gateway holds `GATEWAY_MAX_REQUESTS` requests; a client that was still uploading may see a broken connection instead | Lower the callers' concurrency; if memory allows, raise [the setting](configuration.md#gateway-and-access) |
| 503 `model files missing in …` or `model weights missing at …` | The folder in the message has no weights | For the OCR service run `services/ocr/fetch.sh`; for MLX OCR run `services/mlx-ocr/fetch.sh`; then restart |
| 503 `worker process exited and was restarted` | Usually out of memory | Retry; if it repeats lower `OCR_DUAL_WORKERS` and `OCR_FAST_WORKERS` |
| 503 `worker process timed out and was restarted` | A job ran past `OCR_JOB_TIMEOUT` | Look for the page that caused it in your client; raise the timeout if it is legitimate |
| 503 `worker process took too much memory and was restarted` | The page needed more than [one process may take](configuration.md#ocr-service); a small file can be made to unfold into gigabytes | Look for the page that caused it in your client. `worker process takes … MB` in the log has the amount: raise the limit if the page is legitimate, or if every page fails, because the models count too |
| 500 `the job failed (…)` | A job met an error nobody expected | `job failed:` in the log has the kind of error and the place in the code; the message is left out because it may quote the page |
| The log says `the file of document … could not be deleted` or `half an upload, …, could not be deleted` | The disk refuses to delete an upload; the service tries again every minute | Check the owner, permissions and flags (`ls -lO`) of that file or folder, in `files` or `incoming` in `DOCUMENTS_DIR` |
| Every request is 503 and so is `/health/readiness` | The database is down | Start PostgreSQL; it recovers within seconds |

## Recognition results

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Handwriting is read badly | `apple-vision` was used | Use `hybrid-ocr`; for joined-up writing try `sikadeer-ocr`, or [fine-tune](../../services/ocr/docs/ARCHITECTURE.md#8-微調) |
| `hybrid-ocr` misses some text | The detector did not box it | Compare with `sikadeer-ocr` |
| `escalated` stays 0 in `hybrid-ocr` while many lines are disputed | No full weights, `full.escalate` is `false`, or the `full` queue is usually full | Check `full` and `rejected` in `/health` |
| `sikadeer-ocr` makes many errors on small text of a full page | Long edge resized to 1280 px | Use `hybrid-ocr` |
| Full-width punctuation becomes half-width | Model behaviour | Apply NFKC normalization before comparing |
| Simplified characters appear | `apple-vision`, and requests whose whole page the full model reads (`sikadeer-ocr`, `kv`), are not held to Traditional; or `OCR_LANGUAGES` lists Simplified Chinese or Japanese | Use `pp-ocr` or `hybrid-ocr`, with only Traditional Chinese and English in `OCR_LANGUAGES` |
| `finish_reason` is `length` | The model output repeated or ran too long | Review that page by hand |

## Documents API

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `403`: `this key may not use documents` | The key's `allowed_routes` do not list the document paths | `scripts/documents-key.sh grant` |
| `POST` works but reading answers `401` | Your own `allowed_routes` lack `/v1/documents/*` | The same |
| `403`: `this key may not use hybrid-ocr` | The key, its user or its team is limited to other models | Change `model`, or widen the model access |
| `500`: `Cannot connect to host 127.0.0.1:8001` | The OCR service is not running | `scripts/service.sh status` |
| A job stays `queued` | Other jobs are ahead, or the models are still loading | See `lanes` and `documents` in `/health` |
| Polling answers `429` | The key's RPM limit | Use `/events` |

## Updates

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `error: the checkout has local changes` | A tracked file was edited on the server | Look with `git status`; move machine settings to `settings.env`, commit other changes from a development machine |
| `error: local and remote histories diverged` | Local commits, or rewritten remote history | Resolve by hand |
| `apply failed, rolling back` | The new version does not start or fails the smoke test | Read the logs, fix and push, then update again |
| `error: CI has not passed for …` | The run for that commit is unfinished, failed or never started | Look at the commit list on GitHub; fix a failure from a development machine and push |
| `error: cannot read the CI result …` | GitHub is unreachable, or the 60 anonymous API calls per hour are used up | Try again later; see `REQUIRE_CI` under [Update](operations.md#update) if it cannot wait |
