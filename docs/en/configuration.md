# Configuration

**English** · [繁體中文](../zh-TW/configuration.md)

Settings, scripts, secrets and file locations. What callers see is in the [API reference](api.md).

## settings.env

Settings for this machine, not in version control. It is at `~/Library/Application Support/macos-ai-gateway/settings.env`, one `NAME=value` per line. It is read as a shell file, so quote values that contain spaces. Values here override environment variables of the same name. Run `scripts/service.sh restart` after a change, or `install` after setting `PROXY_HOSTNAME`.

### Gateway and access

| Name | Default | Effect |
| :--- | :--- | :--- |
| `GATEWAY_HOST` | `127.0.0.1` | Gateway listen address; `0.0.0.0` serves plain HTTP to the LAN |
| `GATEWAY_WORKERS` | 1 | Gateway processes; a second one added no OCR throughput (checked 2026-12) |
| `GATEWAY_MAX_REQUESTS` | 64 | Requests one gateway process handles at a time, each held in memory whole; as many more wait up to 1 second, the rest get a 503. Open `/events` streams and Admin UI calls count too. Raise it together with `OCR_QUEUE_*` |
| `PROXY_HOSTNAME` | unset | Name callers use; runs the bundled Caddy with TLS |
| `PROXY_PORT` | 443 | Caddy's port |
| `PROXY_ADMIN_RANGES` | `"127.0.0.1/32 ::1/128"` | Who may reach the Admin UI and management routes through Caddy |
| `PROXY_MAX_BODY_MB` | `OCR_MAX_BODY_MB` or 32 | Largest request Caddy accepts |
| `PROXY_MAX_DOCUMENT_MB` | `DOCUMENTS_MAX_MB` + 1 | Largest document upload Caddy accepts |
| `REQUIRE_CI` | `true` | `update.sh` deploys only commits that passed CI; `false` skips the check |
| `TRUST_LOCAL_PROXY` | unset | `true` when `cloudflared` or another proxy on this machine forwards to the gateway; `PROXY_HOSTNAME` implies it |
| `API_DOCS` | unset | `true` serves the API reference and `/openapi.json` without login |
| `DISABLE_ENV_LOGIN` | unset | `true` disables the shared bootstrap account |
| `UI_USERNAME` | `admin` | Name of the bootstrap account |
| `LITELLM_LOG` | `WARNING` | Gateway log level |
| `PGPORT` | 5432 | PostgreSQL port; after changing it delete `LITELLM_DATABASE_URL` from the Keychain and run `setup.sh` again |

### OCR service

| Name | Default | Effect |
| :--- | :--- | :--- |
| `OCR_FAST_WORKERS` | Half the performance cores, 1 to 8 | Apple Vision and PP-OCRv6 processes |
| `OCR_DUAL_WORKERS` | Performance cores ÷ 4 | Dual-read processes |
| `OCR_QUEUE_FAST`, `OCR_QUEUE_DUAL`, `OCR_QUEUE_FULL` | 64, 32, 16 | Jobs that may wait for each pool |
| `OCR_BATCH_LINES` | 32 | Disputed lines merged into one decoder call; 0 turns merging off |
| `OCR_JOB_TIMEOUT` | 300 | Seconds before a hung worker is replaced |
| `OCR_MAX_BODY_MB` | 32 | Largest request |
| `OCR_BODY_BUDGET_MB` | 2048 | Request bodies the service holds at one time, added up; the next one gets a 429. While it waits, a request takes about twice its size in memory. 0 is no limit |
| `OCR_FAST_MAX_MEMORY_MB`, `OCR_DUAL_MAX_MEMORY_MB` | 4096, 5120; twice that with `OCR_COREML` on | Memory one process of the pool may take while it works, models included; above it the process is replaced and the request gets a 503. 0 is no limit |
| `OCR_FULL_MAX_MEMORY_MB` | 0, no limit | The same for the full model. It peaked at 6.4 GB on the CPU and has not been measured on `mps`, so [measure](operations.md#tune-concurrency) before you set it |
| `OCR_MAX_MEGAPIXELS` | 50 | Largest image |
| `OCR_COREML` | off | `1` runs reader A on the GPU; each `fast` process takes about 2 GB more, so halve `OCR_FAST_WORKERS`. The shapes, the batch and the folder of the compiled models are in `coreml:` of the pipeline settings |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision languages in priority order; with Traditional Chinese and neither Simplified nor Japanese, PP-OCRv6 writes no Simplified forms |
| `SIKADEER_MODEL_DIR`, `SIKADEER_FULL_MODEL_DIR`, `PPOCR_MODEL_DIR`, `ORIENTATION_MODEL_DIR`, `STRUCTURE_MODEL_DIR` | Under `models/` | Where the weights are |
| `OCR_CONFIG` | `services/ocr/config/ocr_config.yaml` | Pipeline settings: threads, thresholds, preprocessing, whether the decoder is used |

### Redact service

See the [De-identification API](redact-api.md). It reads pages through the OCR service, so that has to run too.

| Name | Default | Effect |
| :--- | :--- | :--- |
| `REDACT_WORKERS` | Half the performance cores, 1 to 4 | Worker processes; each holds a page while the OCR service reads it |
| `REDACT_QUEUE` | 32 | Jobs that may wait |
| `REDACT_JOB_TIMEOUT` | 900 | Seconds before a hung worker is replaced |
| `REDACT_OCR_URL` | `http://127.0.0.1:8001` | The OCR service that reads the pages |
| `REDACT_OCR_TIMEOUT` | 300 | Seconds to wait for one reading |
| `REDACT_MAX_BODY_MB` | 32 | Largest request |
| `REDACT_BODY_BUDGET_MB` | 2048 | Request bodies the service holds at one time, added up; the next one gets a 429. 0 is no limit |
| `REDACT_MAX_MEMORY_MB` | 4096 | Memory one worker may take while it works; above it the process is replaced and the request gets a 503. 0 is no limit |
| `REDACT_MAX_MEGAPIXELS` | 50 | Largest image, and largest PDF page at the resolution used |
| `REDACT_MAX_PAGES` | 20 | Most pages in one PDF |
| `REDACT_PDF_DPI` | 200 | Resolution PDF pages are rendered at when a request does not say |
| `REDACT_RULES_FILE` | None | A TOML file of rules added to the built-in ones (`services/redact/src/redaction/rules.toml` shows the shape). Read when the service starts; a rule that cannot be used stops it, naming the file and the rule |

### Documents API

See the [Documents API](documents-api.md).

| Name | Default | Effect |
| :--- | :--- | :--- |
| `DOCUMENTS_MAX_MB` | 50 | Largest file |
| `DOCUMENTS_MAX_PAGES` | 200 | Most pages in one job |
| `DOCUMENTS_MAX_ACTIVE_JOBS` | 10 | Unfinished jobs of one caller |
| `DOCUMENTS_MAX_QUEUED_JOBS` | 100 | Unfinished jobs of everybody |
| `DOCUMENTS_TTL_HOURS` | 24 | Hours a finished job is kept |
| `DOCUMENTS_DIR` | `~/Library/Application Support/macos-ai-gateway/documents` | Job database and uploads; the service excludes it from Time Machine backups when it starts |
| `DOCUMENTS_GATEWAY_URL` | `http://127.0.0.1:4000` | The gateway the service asks about keys |

## Files shared by all machines

| File | Content |
| :--- | :--- |
| `gateway/config.yaml` | Model list and gateway behaviour: no retries or cooldown, no message logging, usage records kept 90 days |
| `services/<name>/service.env` | The service's loopback port |
| `deploy/Caddyfile` | TLS, size limit, which paths are public |
| `deploy/cloudflared.example.yml` | Ingress rules to copy for Cloudflare Tunnel |

## Scripts

| Command | What it does |
| :--- | :--- |
| `scripts/setup.sh` | Installs gateway and services from lockfiles, creates secrets and the database; safe to repeat |
| `scripts/service.sh install` | Writes and starts the LaunchAgents |
| `scripts/service.sh status` | Job states, service health and gateway readiness |
| `scripts/service.sh restart` | Restarts the running jobs |
| `scripts/service.sh uninstall` | Removes the LaunchAgents; with `--documents` also the uploads and results of the documents API |
| `scripts/update.sh` | Pulls a commit that passed CI, backs up, applies, runs smoke tests, rolls back on failure |
| `scripts/healthcheck.sh` | Waits for the services, then runs one real recognition per engine; warns, without failing, when FileVault is off, Time Machine would copy the documents, or the Mac may sleep |
| `scripts/backup.sh` | Backs up the database, trims old backups and large logs |
| `services/<name>/run.sh`, `gateway/run.sh` | Foreground runs for debugging |
| `scripts/proxy.sh` | Runs Caddy; used by the `proxy` job |
| `scripts/documents-key.sh` | Makes, or grants access to, a key for the documents API |
| `services/<name>/smoke.py <port>` | One real inference per engine |
| `services/ocr/fetch.sh` | Downloads the PP-OCRv6, orientation, layout, table and SikaDeer-Flash models at pinned revisions and checks their hashes; `setup.sh` calls it |
| `services/ocr/bench.py` | Load test: `bench.py <model> <images>... -c concurrency -n requests` |
| `services/ocr/client.py` | Example client: `client.py <model> <image or PDF> [task]` |

`bench.py` and `client.py` need the `client` dependency group (`uv run --project services/ocr --group client python …`) and read `OCR_API_KEY` (required) and `OCR_BASE_URL` (default `http://127.0.0.1:4000/v1`).

## Ports

| Port | Service | Listens on |
| :--- | :--- | :--- |
| 443 | Caddy, when enabled | All interfaces |
| 4000 | LiteLLM Proxy and Admin UI | `GATEWAY_HOST` |
| 8001 | OCR service | Always `127.0.0.1` |
| 8002 | Redact service | Always `127.0.0.1` |
| 5432 | PostgreSQL | As configured in PostgreSQL |

## Keychain items

| Name | Created by | Purpose |
| :--- | :--- | :--- |
| `LITELLM_MASTER_KEY` | `setup.sh` | Admin API |
| `LITELLM_SALT_KEY` | `setup.sh` | Encrypts the credentials in the database; back it up separately |
| `LITELLM_UI_PASSWORD` | `setup.sh` | Bootstrap account password |
| `LITELLM_DATABASE_URL` | `setup.sh` | Database connection string |
| `HF_TOKEN` | You | Only for downloading the weights |

## File locations

| Path | Content |
| :--- | :--- |
| `~/macos-ai-gateway/` | Code and configuration (git) |
| `~/macos-ai-gateway/models/` | Weights, not in version control |
| `~/macos-ai-gateway/var/` | Files generated at run time, not in version control; with the GPU on, `coreml/` holds the compiled models (about 2.5 GB, safe to delete) |
| `~/Library/Application Support/macos-ai-gateway/` | `settings.env`, `backups/`, `documents/` (document jobs, not backed up) |
| `~/Library/Logs/macos-ai-gateway/` | One log per job; rotated above 20 MB by the backup job |
| `~/Library/LaunchAgents/local.macos-ai-gateway.*.plist` | Job definitions generated by `service.sh` |
| `~/Library/Application Support/Caddy/pki/authorities/local/root.crt` | Root certificate [given to the calling programs](deploy-server.md#hand-out-the-root-certificate) when Caddy is used |
