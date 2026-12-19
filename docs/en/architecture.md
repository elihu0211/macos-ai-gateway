# Architecture

**English** · [繁體中文](../zh-TW/architecture.md)

For people who maintain or evaluate this gateway: how the parts connect, how a request travels, and why it is built this way. To install it, see [Server deployment](deploy-server.md); request fields are in the [API reference](api.md) and settings in [Configuration](configuration.md).

## Components

```mermaid
---
config:
  look: neo
---
flowchart LR
  C["Client<br/>OpenAI SDK"]
  A["Admin browser"]
  E["Caddy or Cloudflare Tunnel<br/>optional, TLS"]
  subgraph gw["Gateway: LiteLLM Proxy, port 4000"]
    L["Check key and model access<br/>record usage"]
    U["Admin UI"]
  end
  subgraph sv["OCR service, port 8001, loopback only"]
    W["HTTP, limits, queues"]
    V["Vision processes × N<br/>Apple Vision"]
    M["Model processes × N<br/>SikaDeer-OCR"]
  end
  D[("PostgreSQL<br/>keys, models, usage")]
  C --> E --> L
  A --> U
  L --> D
  U --> D
  L --> W
  W -->|"apple-vision, hybrid-ocr line boxes"| V
  W -->|"sikadeer-ocr, hybrid-ocr lines"| M
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style sv fill:transparent,stroke:#10b981,stroke-width:1.5px
```

Only the gateway faces callers. Services have no authentication and are protected by listening on loopback.

| Component | Does | Does not | In the repository |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | Keys, permissions, usage, Admin UI | Inference | `gateway/` |
| Service front end | HTTP, size limits, admission, queues, supervising workers | Recognition | `services/ocr/worker.py`, `lib/aigw/queueing.py` |
| Vision processes | Decode images, run Apple Vision, order lines | HTTP | `services/ocr/vision.py` |
| Model processes | Each holds one SikaDeer-OCR | HTTP | `services/ocr/engine.py` |
| PostgreSQL | Gateway state | Inputs and results (never stored) | `scripts/setup.sh`, `scripts/backup.sh` |

```text
gateway/          LiteLLM configuration and launcher
services/<name>/  one model service each: code, dependencies, port, smoke test
lib/aigw/         queueing shared by services
scripts/          setup, services, update, backup, TLS proxy
deploy/           Caddy and Cloudflare Tunnel configuration
```

## Deployment on the server

```mermaid
---
config:
  look: neo
---
flowchart TB
  R["GitHub repository<br/>code, config, lockfiles"]
  subgraph lan["Callers"]
    C["Application"]
    A["Admin over SSH tunnel"]
  end
  subgraph srv["Mac server, user logged in"]
    subgraph ld["launchd LaunchAgents"]
      P["proxy, optional<br/>Caddy"]
      G["gateway"]
      S["one per service<br/>ocr"]
      B["backup<br/>daily 03:30"]
    end
    DB[("PostgreSQL<br/>brew services")]
    K["Login Keychain<br/>four secrets"]
    F["models/, logs/, backups/"]
    H["GPU (Metal)<br/>Neural Engine"]
  end
  R -->|"update.sh: pulled when you run it"| srv
  C -->|"HTTPS"| P
  P --> G
  A -->|"port 4000 /ui"| G
  G --> S
  G --> DB
  B --> DB
  G --> K
  S --> F
  S --> H
  style lan fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style srv fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style ld fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
```

Everything on the machine is one of three kinds: what comes from git (rebuildable), secrets (Keychain), and data (PostgreSQL, weights, backups).

## One `hybrid-ocr` request

```mermaid
---
config:
  look: neo
---
sequenceDiagram
  autonumber
  participant C as Client
  participant L as Gateway
  participant S as OCR service
  participant V as Vision process
  participant M as Model process
  C->>L: Image (data URI) and virtual key
  L->>L: Check key and model access
  L->>S: Forward request
  alt A place is free in both queues
    S->>V: Image
    V-->>S: Line crops
    S->>M: Crops, merged with other waiting requests
    M-->>S: Text and agreement per line
    S-->>L: Result in reading order
    L-->>C: OpenAI-format reply
  else A queue is full
    S-->>L: 429
    L-->>C: 429
    Note over C: The OpenAI SDK backs off and retries
  end
```

The gateway records status and duration, never content. If the database is unreachable, the key check fails and the gateway answers 503 instead of letting the request through.

## Design decisions

Why OCR has three models is covered in [Choosing a model](ocr-models.md).

### Queueing

- **Admission first.** A request takes its place before any pixel is decoded, so an overloaded service answers 429 at once instead of doing work it will throw away.
- **Two lanes.** Vision jobs and model jobs queue separately, so a slow handwritten page does not block a printed one.
- **One process per worker.** A crash, a hang (`OCR_JOB_TIMEOUT`) or an out-of-memory kill takes down one job; that process is replaced and the HTTP service keeps answering.
- **No work for callers who left.** A job whose caller disconnected while waiting is dropped unrun.
- **Merging.** Line crops of `hybrid-ocr` requests that are waiting together go to the model in one call, up to `OCR_BATCH_LINES`. Whole images are not merged. With the real weights a merged line took 248 ms against 377 ms one at a time (M4 Pro, checked 2026-12).
- **No cooldown.** LiteLLM normally pauses a backend that failed. Each model here has a single backend, so a pause would reject everything.

### Processes, not threads

Apple Vision runs one recognition at a time inside a process, so more threads add nothing. Separate processes do (M4 Pro, 8 performance cores, synthetic page, Vision alone, checked 2026-12):

| Vision processes | 1 | 2 | 4 | 6 | 8 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Pages per minute | 210 | 390 | 700 | 960 | 1160 |

Each process takes about 0.5 GB. The default is half the performance cores, which leaves the rest to the gateway, the database and decoding.

### Pixels go to Vision directly

Encoding a photo to PNG before handing it to Vision cost more than recognizing it. The decoded pixels are wrapped in a `CGImage` instead: a 12 MP photo went from 0.89 s to 0.33 s with identical results (checked 2026-12).

### BF16 on the Apple GPU

The SikaDeer-OCR library runs BF16 only on CUDA, which leaves a Mac in FP32. The model processes load the weights in BF16 and run under MPS autocast (M4 Pro, synthetic Traditional Chinese, checked 2026-12):

| 48 lines and 4 pages | FP32 | BF16 |
| :--- | :--- | :--- |
| Seconds per 8-line page | 5.0 | 2.8 |
| GPU memory | 7.3 GB | 4.5 GB |
| Character errors on the pages | 1.1% | 0.9% |

### Memory: sized for the peak

Model processes default to `(physical memory in GB − 16) ÷ 10`, between 1 and 4. One peaks around 5.5 GB (checked 2026-12). On a 48 GB machine:

| Use | Approximate memory |
| :--- | :--- |
| 3 model processes | 17 GB |
| Vision processes (about 0.5 GB each) | 3 GB |
| LiteLLM gateway | 1.5 GB |
| System, PostgreSQL and headroom | about 26 GB left |

All model processes share one GPU, so throughput grows far less than the process count. With the real weights on a 24 GB M4 Pro, two processes served 22% to 24% more images per minute than one; three and four have not been measured. Raise `OCR_WORKERS` only after a [load test](operations.md#tune-concurrency) on the deployment machine.

### Native, no containers

Linux containers on macOS run in a virtual machine and cannot use Metal or Apple Vision. So dependencies come from Homebrew, services run under launchd, and secrets live in the Keychain.

### LaunchAgent, not LaunchDaemon

Secrets are in the user's login Keychain, so the services run as LaunchAgents in that user's session. Jobs are marked `Interactive`, without which launchd throttles their CPU and I/O, and may open 8192 files instead of 256. The price of an agent is that someone must be logged in after a reboot; see [Server deployment](deploy-server.md#2-decide-how-to-recover-after-a-reboot).

### git is the source of truth, without a GitOps controller

Code, configuration, lockfiles and service definitions are in git; machine differences live only in `settings.env`. A person runs `update.sh` on the server. The update counts as good only after each service passes a real inference, and rolls back otherwise.

| Approach | Used | Why |
| :--- | :--- | :--- |
| A person runs `update.sh` to pull | Yes | Reversible and traceable on one machine, nothing extra to run |
| Controllers such as Argo CD or Flux | No | They reconcile Kubernetes clusters |
| Scheduled automatic pulls | No | Anything pushed to a public repository would run on the server |

### TLS is a separate piece

The gateway listens on loopback. Whatever faces other machines sits in front of it: the bundled Caddy for a LAN, or Cloudflare Tunnel for the internet. See [Let other machines in](deploy-server.md#10-let-other-machines-in).

### Dependency problems already handled

| Problem | Cause | What this repository does |
| :--- | :--- | :--- |
| `/ui` returns 404 | The LiteLLM 1.114.x PyPI wheels ship without the Admin UI ([BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358), checked 2026-12) | Pin 1.113.7; `setup.sh` checks that the UI files exist |
| Cannot connect to the database after a pip install | Prisma is not part of the `proxy` extra | Install `extra-proxy` too and run `prisma generate` |
| Reporting views are not created | LiteLLM matches an English error message, but a localized PostgreSQL replies in its own language | Set `lc_messages = 'C'` on the `litellm` database only |

## Security boundaries

| Boundary | Measure |
| :--- | :--- |
| Network | Gateway and services listen on `127.0.0.1`; TLS comes from Caddy or Cloudflare Tunnel |
| Admin surface | Caddy serves the UI and management routes only to `PROXY_ADMIN_RANGES` (this machine by default); the example tunnel publishes only the calling paths; API docs are off unless `API_DOCS=true` |
| Identity | Callers use virtual keys; the master key is for administration |
| Secrets | Kept in the Keychain, never written to files or process arguments |
| Database | A dedicated non-superuser role; model credentials encrypted with the salt key |
| Content | Inputs and results are not logged; usage records are kept 90 days |
| Input | Data URIs only, never fetched URLs; requests up to 32 MB and 50 megapixels |
| Supply chain | Versions and hashes are locked; the weights are pinned to a revision because they include code that runs on load |
