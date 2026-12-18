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
| `PROXY_HOSTNAME` | unset | Name callers use; runs the bundled Caddy with TLS |
| `PROXY_PORT` | 443 | Caddy's port |
| `PROXY_ADMIN_RANGES` | `"127.0.0.1/32 ::1/128"` | Who may reach the Admin UI and management routes through Caddy |
| `PROXY_MAX_BODY_MB` | `OCR_MAX_BODY_MB` or 32 | Largest request Caddy accepts |
| `TRUST_LOCAL_PROXY` | unset | `true` when `cloudflared` or another proxy on this machine forwards to the gateway; `PROXY_HOSTNAME` implies it |
| `API_DOCS` | unset | `true` serves the API reference and `/openapi.json` without login |
| `DISABLE_ENV_LOGIN` | unset | `true` disables the shared bootstrap account |
| `UI_USERNAME` | `admin` | Name of the bootstrap account |
| `LITELLM_LOG` | `WARNING` | Gateway log level |
| `PGPORT` | 5432 | PostgreSQL port; after changing it delete `LITELLM_DATABASE_URL` from the Keychain and run `setup.sh` again |

### OCR service

| Name | Default | Effect |
| :--- | :--- | :--- |
| `OCR_WORKERS` | `(GB − 16) ÷ 10`, 1 to 4 | Model processes |
| `OCR_QUEUE` | 32 | Model jobs that may wait |
| `OCR_VISION_WORKERS` | Half the performance cores, 1 to 8 | Apple Vision processes |
| `OCR_VISION_QUEUE` | 64 | Vision jobs that may wait |
| `OCR_BATCH_LINES` | 32 | Line crops merged into one model call; 0 turns merging off |
| `OCR_JOB_TIMEOUT` | 300 | Seconds before a hung worker is replaced |
| `OCR_MAX_BODY_MB` | 32 | Largest request |
| `OCR_MAX_MEGAPIXELS` | 50 | Largest image |
| `OCR_LANGUAGES` | `zh-Hant,en-US` | Apple Vision languages in priority order |
| `SIKADEER_MODEL_DIR` | `models/sikadeer-ocr` | Where the weights are |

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
| `scripts/service.sh uninstall` | Removes the LaunchAgents |
| `scripts/update.sh` | Pulls, backs up, applies, runs smoke tests, rolls back on failure |
| `scripts/backup.sh` | Backs up the database, trims old backups and large logs |
| `services/<name>/run.sh`, `gateway/run.sh` | Foreground runs for debugging |
| `scripts/proxy.sh` | Runs Caddy; used by the `proxy` job |
| `services/<name>/smoke.py <port>` | One real inference per engine |
| `services/ocr/bench.py` | Load test: `bench.py <model> <images>... -c concurrency -n requests` |
| `services/ocr/client.py` | Example client: `client.py <model> <image or PDF> [task]` |

`bench.py` and `client.py` need the `client` dependency group (`uv run --project services/ocr --group client python …`) and read `OCR_API_KEY` (required) and `OCR_BASE_URL` (default `http://127.0.0.1:4000/v1`).

## Ports

| Port | Service | Listens on |
| :--- | :--- | :--- |
| 443 | Caddy, when enabled | All interfaces |
| 4000 | LiteLLM Proxy and Admin UI | `GATEWAY_HOST` |
| 8001 | OCR service | Always `127.0.0.1` |
| 5432 | PostgreSQL | As configured in PostgreSQL |

## Keychain items

| Name | Created by | Purpose |
| :--- | :--- | :--- |
| `LITELLM_MASTER_KEY` | `setup.sh` | Admin API |
| `LITELLM_SALT_KEY` | `setup.sh` | Encrypts model credentials in the database; back it up separately |
| `LITELLM_UI_PASSWORD` | `setup.sh` | Bootstrap account password |
| `LITELLM_DATABASE_URL` | `setup.sh` | Database connection string |
| `HF_TOKEN` | You | Only for downloading the weights |

## File locations

| Path | Content |
| :--- | :--- |
| `~/macos-ai-gateway/` | Code and configuration (git) |
| `~/macos-ai-gateway/models/` | Weights, not in version control |
| `~/macos-ai-gateway/var/` | Files generated at run time, not in version control |
| `~/Library/Application Support/macos-ai-gateway/` | `settings.env`, `backups/` |
| `~/Library/Logs/macos-ai-gateway/` | One log per job; rotated above 20 MB by the backup job |
| `~/Library/LaunchAgents/local.macos-ai-gateway.*.plist` | Job definitions generated by `service.sh` |
| `~/Library/Application Support/Caddy/pki/authorities/local/root.crt` | Root certificate callers must trust when Caddy is used |
