# Configuration

**English** · [繁體中文](../zh-TW/configuration.md)

Settings, scripts, secrets and file locations. What callers see is in the [API reference](api.md).

## settings.env

Settings for this machine, not in version control. It is at `~/Library/Application Support/macos-ai-gateway/settings.env`, one `NAME=value` per line. It is read as a shell file, so quote values that contain spaces. Run `scripts/service.sh restart` after a change, or `install` after setting `LOG_DIR` or changing `AUTO_UPDATE` or `WIREGUARD`.

Every setting and its default is in [`config/defaults.env`](../../config/defaults.env), which is also the example to copy lines from. The scripts and the Python services both read it, and no default is written anywhere else. For each setting the first of these that has a value counts:

1. `settings.env`
2. An environment variable of the same name
3. `config/defaults.env`

The types and limits are in [`lib/aigw/settings.py`](../../lib/aigw/settings.py). `service.sh install`, `restart` and `update.sh` check every setting before they touch a running service, and each service checks its own when it starts. A value that cannot be used is named, such as `GATEWAY_PORT must be 1 to 65535, not '99999'`; a switch takes `true` or `false` only. Secrets are not settings: they are in the [Keychain](#keychain-items).

### Gateway and access

| Name | Default | Effect |
| :--- | :--- | :--- |
| `GATEWAY_HOST` | `127.0.0.1` | Gateway listen address; `0.0.0.0` serves plain HTTP to the LAN |
| `GATEWAY_PORT` | 4000 | Gateway port. The commands in this manual and the example clients use 4000 |
| `GATEWAY_LOCAL_HOST` | `127.0.0.1`, or `GATEWAY_HOST` when that is a single address | Where this Mac itself reaches the gateway |
| `GATEWAY_URL` | `http://GATEWAY_LOCAL_HOST:GATEWAY_PORT` | The gateway the scripts ask for its health and for keys |
| `GATEWAY_WORKERS` | 1 | Gateway processes; a second one added no OCR throughput (checked 2026-12) |
| `GATEWAY_MAX_REQUESTS` | 128 | Requests one gateway process handles at a time, each held in memory whole; as many more wait up to 1 second, the rest get a 503. Open `/events` streams and Admin UI calls count too. Raise it together with `OCR_QUEUE_*` |
| `KEY_MAX_PARALLEL_REQUESTS` | 16 | Requests at a time for a new API key made without a limit of its own; more get a 429. 0 is no limit. Existing keys keep what they have |
| `KEY_RPM_LIMIT` | 600 | The same for requests a minute |
| `REQUIRE_CI` | `true` | `update.sh` deploys only commits that passed CI; `false` skips the check, except with `--release` |
| `AUTO_UPDATE` | unset | `true` deploys the newest signed version tag every day at 04:30, see [Automatic updates](operations.md#automatic-updates) |
| `WIREGUARD` | unset | `true` adds a `wireguard` job that lets other machines in over WireGuard, see [Use WireGuard instead](deploy-server.md#use-wireguard-instead) |
| `TRUST_LOCAL_PROXY` | unset | `true` when Cloudflare Tunnel (`cloudflared`) forwards to the gateway, which then takes the caller's address from it |
| `API_DOCS` | unset | `true` serves the API reference and `/openapi.json` without login |
| `DISABLE_ENV_LOGIN` | unset | `true` disables the shared bootstrap account |
| `UI_USERNAME` | `admin` | Name of the bootstrap account |
| `LITELLM_LOG` | `WARNING` | Gateway log level: `INFO`, `WARNING`, `ERROR` or `CRITICAL`. The gateway does not start with `DEBUG`, which logs prompts, images and results |
| `PGPORT` | 5432 | PostgreSQL port; after changing it delete `LITELLM_DATABASE_URL` from the Keychain and run `setup.sh` again |
| `LOG_DIR` | `~/Library/Logs/macos-ai-gateway` | One log per job |
| `LOG_MAX_MB` | 20 | The backup job rotates a log larger than this |
| `BACKUP_DIR` | `~/Library/Application Support/macos-ai-gateway/backups` | Database backups |
| `BACKUP_KEEP` | 14 | Database backups kept, the latest ones |

### OCR service

| Name | Default | Effect |
| :--- | :--- | :--- |
| `OCR_PORT` | 8001 | Loopback port of the service; the gateway and the redact service follow it |
| `OCR_FAST_WORKERS` | Auto from cores and memory (8 on M5 Max 48 GB with GPU) | Apple Vision and PP-OCRv6 processes; they [share the cores](architecture.md#two-pools-share-the-cores) with the dual-read processes |
| `OCR_DUAL_WORKERS` | Auto from cores and memory (1 per 3 cores with GPU: 6 on M5 Max 48 GB; 1 per 4 cores on CPU) | Dual-read processes |
| `OCR_FULL_WORKERS` | 2 on >= 48 GB Macs, 1 otherwise | Full SikaDeer-OCR processes (third read, `kv`, `sikadeer-ocr`) |
| `OCR_QUEUE_FAST`, `OCR_QUEUE_DUAL`, `OCR_QUEUE_FULL` | 128, 64, 32 | Jobs that may wait for each pool |
| `OCR_BATCH_LINES` | 64 | Disputed lines merged into one decoder call; 0 turns merging off |
| `OCR_JOB_TIMEOUT` | 300 | Seconds before a hung worker is replaced |
| `OCR_QUEUE_MAX_WAIT` | 100 | Seconds a request whose caller is waiting for the answer may wait in a queue before it gets a 429. The default stays under the 125 seconds Cloudflare waits. Pages of stored documents are not limited. 0 is no limit |
| `OCR_MAX_BODY_MB` | 32 | Largest request |
| `OCR_SYNC_MAX_PAGES` | 5 | Most pages of a PDF or TIFF that `POST /v1/ocr` reads while the caller waits; longer files go to the Documents API |
| `OCR_BODY_BUDGET_MB` | 4096 | Request bodies the service holds at one time, added up; the next one gets a 429. While it waits, a request takes about twice its size in memory. 0 is no limit |
| `OCR_FAST_MAX_MEMORY_MB`, `OCR_DUAL_MAX_MEMORY_MB` | 4096, 5120 | Memory one process of the pool may take while it works, models included; above it the process is replaced and the request gets a 503. 0 is no limit |
| `OCR_FULL_MAX_MEMORY_MB` | 14336 | The same for the full model, whether it runs on the CPU or the GPU |
| `OCR_MAX_MEGAPIXELS` | 50 | Largest image |
| `OCR_COREML` | `coreml.enabled`, on | Enabled by default: runs PP-OCRv6 (Core ML) and SikaDeer-Flash (PyTorch MPS BF16) on the GPU in [one inference process](architecture.md#inference-the-full-model-on-the-gpu-the-rest-on-the-cpu) shared by every worker (set `OCR_COREML=false` to force CPU). The Core ML part takes about 9 GB, which the default process count leaves room for |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision languages in priority order; with Traditional Chinese and neither Simplified nor Japanese, `pp-ocr` and `hybrid-ocr` (`text`, `markdown`, `json`) write no Simplified forms |
| `SIKADEER_MODEL_DIR`, `SIKADEER_FULL_MODEL_DIR`, `PPOCR_MODEL_DIR`, `ORIENTATION_MODEL_DIR`, `STRUCTURE_MODEL_DIR` | Under `models/` | Where the weights are |
| `OCR_CONFIG` | `services/ocr/config/ocr_config.yaml` | Pipeline settings: threads, thresholds, preprocessing (including `border_trim: auto` scanner border trim, `illumination: auto` shadow flattening, `contrast_boost: auto` adaptive LAB CLAHE, and `perspective: none` 4-corner dewarp), whether the decoder is used. A file of your own needs only the keys that differ |

### Redact service

See the [De-identification API](redact-api.md). It reads pages through the OCR service, so that has to run too.

| Name | Default | Effect |
| :--- | :--- | :--- |
| `REDACT_PORT` | 8002 | Loopback port of the service; the gateway follows it |
| `REDACT_WORKERS` | One per 2 cores, efficiency cores not counted, 1 to 4 | Worker processes; each holds a page while the OCR service reads it |
| `REDACT_QUEUE` | 32 | Jobs that may wait |
| `REDACT_JOB_TIMEOUT` | 900 | Seconds before a hung worker is replaced |
| `REDACT_QUEUE_MAX_WAIT` | 100 | As `OCR_QUEUE_MAX_WAIT`, for de-identification |
| `REDACT_OCR_URL` | `http://127.0.0.1:OCR_PORT` | The OCR service that reads the pages |
| `REDACT_OCR_TIMEOUT` | 300 | Seconds to wait for one reading |
| `REDACT_MAX_BODY_MB` | 32 | Largest request |
| `REDACT_BODY_BUDGET_MB` | 2048 | Request bodies the service holds at one time, added up; the next one gets a 429. 0 is no limit |
| `REDACT_MAX_MEMORY_MB` | 4096 | Memory one worker may take while it works; above it the process is replaced and the request gets a 503. 0 is no limit |
| `REDACT_MAX_MEGAPIXELS` | 50 | Largest image, and largest PDF page at the resolution used |
| `REDACT_MAX_PAGES` | 20 | Most pages in one PDF |
| `REDACT_PDF_DPI` | 200 | Resolution PDF pages are rendered at when a request does not say |
| `REDACT_RULES_FILE` | None | A TOML file of rules added to the built-in ones (`services/redact/src/redaction/rules.toml` shows the shape). Read when the service starts; a rule that cannot be used stops it, naming the file and the rule |
| `REDACT_NAME_MODEL` | `true` | Also ask Apple's on-device model for names that no label gives away. `false`: rules only |

### PDF parsing

Each PDF, in the OCR service and in de-identification, is parsed in a [sandboxed process of its own](security.md).

| Name | Default | Effect |
| :--- | :--- | :--- |
| `PDF_TIMEOUT` | 30 | Seconds the parser may take for one page; then it is ended and the page gets a 503 |
| `PDF_MAX_MEMORY_MB` | 1536 | Memory the parser may take, on top of what its worker takes; above it the same. 0 is no limit |

### MLX OCR service

Native Apple Silicon MLX BF16 VLM service (`services/mlx-ocr/`, `paddleocr-vl` and `uzhi-ocr`).

| Name | Default | Effect |
| :--- | :--- | :--- |
| `MLX_OCR_PORT` | 8004 | Loopback port of the service |
| `MLX_OCR_QUEUE` | 16 | Requests that may wait |
| `MLX_OCR_JOB_TIMEOUT` | 300 | Seconds before a hung inference is ended. The gateway waits for the larger of this value and 600 |
| `MLX_OCR_QUEUE_MAX_WAIT` | 100 | As `OCR_QUEUE_MAX_WAIT`, for the MLX models |
| `MLX_OCR_MAX_BODY_MB` | 32 | Largest request body |
| `MLX_OCR_BODY_BUDGET_MB` | 1024 | Request bodies held at once; 0 is no limit |
| `MLX_OCR_MAX_MEGAPIXELS` | 50 | Largest image |
| `MLX_OCR_MAX_TOKENS` | 2048 | Maximum output tokens per page |
| `MLX_OCR_MODEL_DIR` | `models/paddleocr-vl-1.8-bf16` | Model weights directory |
| `MLX_OCR_UZHI_MODEL_DIR` | `models/uzhi-ocr-luma-3.1` | `uzhi-ocr` model weights directory |

### Documents API

See the [Documents API](documents-api.md).

| Name | Default | Effect |
| :--- | :--- | :--- |
| `DOCUMENTS_MAX_MB` | 50 | Largest file |
| `DOCUMENTS_MAX_PAGES` | 200 | Most pages in one job |
| `DOCUMENTS_MAX_ACTIVE_JOBS` | 20 | Unfinished jobs of one caller |
| `DOCUMENTS_MAX_QUEUED_JOBS` | 100 | Unfinished jobs of everybody |
| `DOCUMENTS_TTL_HOURS` | 24 | Hours a finished job is kept |
| `DOCUMENTS_RECORD_DAYS` | 1825 | Days a [deletion record](documents-api.md#deletion-records) is kept |
| `DOCUMENTS_DIR` | `~/Library/Application Support/macos-ai-gateway/documents` | Job database and uploads; the service excludes it from Time Machine backups when it starts |
| `DOCUMENTS_GATEWAY_URL` | `GATEWAY_URL` | The gateway the service asks about keys |

## Files shared by all machines

| File | Content |
| :--- | :--- |
| `config/defaults.env` | Every setting of `settings.env` with its default |
| `gateway/config.yaml` | Model list and gateway behaviour: no retries or cooldown, no message logging, no error texts in the database, usage records kept 90 days |
| `services/<name>/service.env` | Which setting is the service's loopback port |
| `deploy/cloudflared.example.yml` | Ingress rules to copy for Cloudflare Tunnel |
| `deploy/wireproxy.example.conf` | Configuration to copy for WireGuard |

## Scripts

| Command | What it does |
| :--- | :--- |
| `scripts/setup.sh` | Installs gateway and services from lockfiles, creates secrets and the database; safe to repeat |
| `scripts/service.sh install` | Writes and starts the LaunchAgents |
| `scripts/service.sh status` | Job states, service health and gateway readiness |
| `scripts/service.sh restart` | Restarts the running jobs |
| `scripts/service.sh uninstall` | Removes the LaunchAgents; with `--documents` also the uploads and results of the documents API |
| `scripts/update.sh` | Pulls a commit that passed CI, backs up, applies, runs smoke tests, rolls back on failure |
| `scripts/healthcheck.sh` | Waits for the services, then runs one real recognition per engine; warns, without failing, when FileVault is off, Time Machine would copy the documents, the Mac may sleep, or PostgreSQL asks no password |
| `scripts/backup.sh` | Backs up the database, trims old backups and large logs |
| `scripts/update.sh --release` | Like `update.sh`, but deploys only the newest version tag, which needs a trusted signature; used by the `update` job |
| `scripts/release.sh v1.2.3 [user@server]` | On a development machine: signs and [releases the newest commit of `main`](operations.md#release-a-version); with a server, deploys it at once and reports the result |
| `services/<name>/run.sh`, `gateway/run.sh` | Foreground runs for debugging |
| `scripts/wireguard.sh` | Runs WireGuard in the foreground; `--check` only checks the configuration |
| `scripts/documents-key.sh` | Makes, or grants access to, a key for the documents API |
| `services/<name>/smoke.py <port>` | One real inference per engine |
| `services/redact/evaluate.py` | Measures the [recall](redact-spec.md#recall) of de-identification: `generate` draws pages of invented data, `score` counts per kind |
| `services/ocr/fetch.sh` | Downloads the PP-OCRv6, orientation, layout, table, SikaDeer-Flash and SikaDeer-OCR models at pinned revisions, checks their hashes and fails when one is missing; `setup.sh` calls it |
| `services/mlx-ocr/fetch.sh` | Downloads the PaddleOCR-VL and Uzhi-OCR models (no pinned revision or hash); `setup.sh` calls it |
| `services/ocr/bench.py` | Load test: `bench.py <model> <images>... -c concurrency -n requests` |
| `services/ocr/client.py` | Example client: `client.py <model> <image or PDF> [task]` |

`bench.py` and `client.py` need the `client` dependency group (`uv run --project services/ocr --group client python …`) and read `OCR_API_KEY` (required) and `OCR_BASE_URL` (default `http://127.0.0.1:4000/v1`).

## Ports

| Default port | Service | Listens on |
| :--- | :--- | :--- |
| 4000 | LiteLLM Proxy and Admin UI | `GATEWAY_HOST` |
| 8001 | OCR service | Always `127.0.0.1` |
| 8002 | Redact service | Always `127.0.0.1` |
| 8004 | MLX OCR service (`paddleocr-vl`, `uzhi-ocr`) | Always `127.0.0.1` |
| 5432 | PostgreSQL | As configured in PostgreSQL |
| A free one at each start | State of the WireGuard tunnel, read by `scripts/wireguard_watch.py` | Always `127.0.0.1` |

## Keychain items

| Name | Created by | Purpose |
| :--- | :--- | :--- |
| `LITELLM_MASTER_KEY` | `setup.sh` | Admin API |
| `LITELLM_SALT_KEY` | `setup.sh` | Encrypts the credentials in the database; back it up separately |
| `LITELLM_UI_PASSWORD` | `setup.sh` | Bootstrap account password |
| `LITELLM_DATABASE_URL` | `setup.sh` | Database connection string |
| `HF_TOKEN` | You | Only for downloading the weights |
| `WIREGUARD_PRIVATE_KEY` | You | The WireGuard private key of this Mac, only there when you use WireGuard |

## File locations

| Path | Content |
| :--- | :--- |
| `~/macos-ai-gateway/` | Code and configuration (git) |
| `~/macos-ai-gateway/models/` | Weights, not in version control |
| `~/macos-ai-gateway/var/` | Files generated at run time, not in version control; with the GPU on, `coreml/` holds the compiled models (about 1.5 GB, safe to delete) |
| `~/Library/Application Support/macos-ai-gateway/` | `settings.env`, `backups/`, `documents/` (document jobs, not backed up) |
| `~/Library/Logs/macos-ai-gateway/` | One log per job; rotated above 20 MB by the backup job |
| `~/Library/Application Support/macos-ai-gateway/allowed_signers` | Who may sign versions for [automatic updates](operations.md#automatic-updates); you create it |
| `~/Library/Application Support/macos-ai-gateway/wireproxy.conf` | Peers and addresses of WireGuard, without the private key; you create it |
| `~/Library/LaunchAgents/local.macos-ai-gateway.*.plist` | Job definitions generated by `service.sh` |
| `~/.cloudflared/` | The tunnel's `config.yml` and `<UUID>.json`, the credential that runs it; the service definition is `~/Library/LaunchAgents/com.cloudflare.cloudflared.plist` |
