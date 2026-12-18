# Architecture

**English** · [繁體中文](../zh-TW/architecture.md)

For people who maintain or evaluate this service: how the parts connect, how a request travels, and why it is built this way. To install it, see [Server deployment](deploy-server.md); request fields are in the [API reference](api.md) and settings in [Configuration](configuration.md).

## Components

```mermaid
---
config:
  look: neo
---
flowchart LR
  C["Client<br/>OpenAI SDK"]
  A["Admin browser"]
  subgraph gw["Gateway: LiteLLM Proxy (port 4000)"]
    L["Check key and model access<br/>record usage"]
    U["Admin UI"]
  end
  subgraph wk["OCR worker: FastAPI (port 8001, localhost only)"]
    W["Decode image, route by model"]
    V["Apple Vision"]
    Q["Shared queue<br/>429 when full"]
    M["Model processes × N<br/>SikaDeer-OCR"]
  end
  D[("PostgreSQL<br/>keys, models, usage")]
  C --> L
  A --> U
  L --> D
  U --> D
  L --> W
  W -->|"apple-vision, hybrid-ocr line boxes"| V
  W -->|"sikadeer-ocr, hybrid-ocr lines"| Q
  Q --> M
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style wk fill:transparent,stroke:#10b981,stroke-width:1.5px
```

Only the gateway faces clients. The worker has no authentication and is protected by listening on localhost.

| Component | Does | Does not | In the repository |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | Keys, permissions, usage, Admin UI | OCR | `litellm_config.yaml`, `gateway/`, `scripts/run-gateway.sh` |
| Worker front end | HTTP, image decoding, Apple Vision, reading order, queue | Model inference | `worker.py` |
| Model processes | Each loads one SikaDeer-OCR and handles one job at a time | HTTP | `engine.py` |
| PostgreSQL | Gateway state | Images and recognized text (never stored) | `scripts/setup.sh`, `scripts/backup.sh` |

Also: `scripts/service.sh` manages the launchd services, `scripts/update.sh` deploys, and `client.py` and `bench.py` are client-side tools.

## Deployment on the server

```mermaid
---
config:
  look: neo
---
flowchart TB
  R["GitHub repository<br/>code, config, lockfiles, services"]
  subgraph lan["Client machines"]
    C["Application"]
    A["Admin (SSH tunnel)"]
  end
  subgraph srv["Mac server (user logged in)"]
    subgraph ld["launchd LaunchAgents"]
      G["gateway<br/>always on"]
      W["worker<br/>always on"]
      B["backup<br/>daily 03:30"]
    end
    P[("PostgreSQL<br/>brew services")]
    K["Login Keychain<br/>four secrets"]
    F["models/ weights<br/>logs/, backups/"]
    H["GPU (Metal)<br/>Neural Engine"]
  end
  R -->|"update.sh: pulled when you run it"| srv
  C -->|"port 4000"| G
  A -->|"port 4000 /ui"| G
  G --> W
  G --> P
  B --> P
  G --> K
  B --> K
  W --> F
  B --> F
  W --> H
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
  participant L as LiteLLM
  participant D as PostgreSQL
  participant W as Worker
  participant M as Model process
  C->>L: Image (data URI) and virtual key
  L->>D: Check key and model access
  L->>W: Forward request
  W->>W: Apple Vision finds lines, merge neighbours
  alt Queue has room
    W->>M: Line crops (one batch)
    M-->>W: Text and agreement per line
    W-->>L: Result in reading order
    L->>D: Status and duration, no content
    L-->>C: OpenAI-format reply
  else Queue full
    W-->>L: 429 with Retry-After
    L-->>C: 429
    Note over C: OpenAI SDK backs off and retries
  end
```

If the database is unreachable, step 2 fails and the gateway answers 503 instead of letting the request through.

## Design decisions

Why there are three models and how the hybrid mode trades off is covered in [Choosing a model](models.md).

### Concurrency: processes, a bounded queue, and rejection

The model reads one job at a time. N processes each load a copy and share one queue. The queue has a limit; when it is full the worker answers 429 at once so that callers back off, instead of piling up until they time out. Running the model in child processes also means that if the system kills one, the HTTP service survives and a new set of processes replaces it.

Requests are not batched together. The library only batches images whose resized grid is identical and the decoder cannot be left-padded, so pages of different sizes do not combine. The lines within one `hybrid-ocr` request are already batched.

LiteLLM normally cools down a backend that failed. Each model here has a single backend, so a cooldown would reject everything; it is disabled.

### Memory: sized for the peak, not filled up

By default N is `(physical memory in GB − 16) ÷ 10`, between 1 and 4. One model process peaks around 9 GB (checked 2026-12); the reserved 16 GB covers the system, gateway, database and spikes. A 48 GB machine gets 3:

| Use | Approximate memory |
| :--- | :--- |
| 3 model processes | 27 GB |
| LiteLLM gateway | 1.5 GB |
| Worker front end (HTTP, Vision) | 0.6 GB |
| System, PostgreSQL and headroom | about 19 GB left |

Memory is not the throughput bottleneck: all model processes share one GPU, so more processes do not guarantee more speed. **The throughput gain of several processes has not been measured with the real weights**; load test on the deployment machine as described in [Operations](operations.md#tune-concurrency). `apple-vision` gets no extra copies: it saturates at a concurrency of 2 (checked 2026-12).

### Native, no containers

Linux containers on macOS run in a virtual machine and cannot use Metal or Apple Vision. So dependencies come from Homebrew, services run under launchd, and secrets live in the Keychain.

### LaunchAgent, not LaunchDaemon

Secrets are in the user's login Keychain, so the services run as LaunchAgents in that user's session. The price is that someone must be logged in after a reboot; the server trade-off is in [Server deployment](deploy-server.md#2-decide-how-to-recover-after-a-reboot).

### git is the source of truth, without a GitOps controller

Code, configuration, lockfiles and service definitions are in git; machine differences live only in `settings.env`. A person runs `update.sh` on the server, and a failed update rolls back.

| Approach | Used | Why |
| :--- | :--- | :--- |
| A person runs `update.sh` to pull | Yes | Reversible and traceable on one machine, nothing extra to run |
| Controllers such as Argo CD or Flux | No | They reconcile Kubernetes clusters |
| Scheduled automatic pulls | No | Anything pushed to a public repository would run on the server |

The OCR model definitions stay in `litellm_config.yaml`; the Admin UI is for keys, users and budgets.

### Dependency problems already handled

| Problem | Cause | What this repository does |
| :--- | :--- | :--- |
| `/ui` returns 404 | The LiteLLM 1.114.x PyPI wheels ship without the Admin UI ([BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358), checked 2026-12) | Pin 1.113.7; `setup.sh` checks that the UI files exist |
| Cannot connect to the database after a pip install | Prisma is not part of the `proxy` extra | Install `extra-proxy` too and run `prisma generate` |
| Reporting views are not created | LiteLLM matches an English error message, but a Chinese-locale PostgreSQL replies in Chinese | Set `lc_messages = 'C'` on the `litellm` database only |

## Security boundaries

| Boundary | Measure |
| :--- | :--- |
| Network | Both services listen on `127.0.0.1` by default; only the gateway can be opened to the LAN, over plain HTTP |
| Identity | Callers use virtual keys; the master key is for administration |
| Secrets | Kept in the Keychain, never written to files or process arguments |
| Database | A dedicated non-superuser role; model credentials encrypted with the salt key |
| Content | Images and results are not logged; usage records are kept 90 days |
| Input | The worker accepts data URIs only and never fetches URLs |
| Supply chain | Versions and hashes are locked; the weights are pinned to a revision because they include code that runs on load |
