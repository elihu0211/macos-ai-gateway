# Architecture

**English** · [繁體中文](../zh-TW/architecture.md)

For people who maintain or evaluate this gateway: how the parts connect, how a request travels, and why it is built this way. To install it, see [Server deployment](deploy-server.md); request fields are in the [API reference](api.md) and settings in [Configuration](configuration.md).

## The full pipeline

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph entry["Entry"]
    direction LR
    C["Caller<br/>image or PDF"] --> L["LiteLLM :4000<br/>keys, routing"] --> W["OCR service :8001<br/>split pages, queue"]
  end
  subgraph prep["Preparation: pp-ocr, hybrid-ocr"]
    direction LR
    O["Turn page upright<br/>PP-LCNet"] --> P["Scale and deskew"] --> D["Find line boxes<br/>PP-OCRv6 det"]
  end
  subgraph read["Each line"]
    direction LR
    A["PP-OCRv6"] --> R{{"Arbitrate"}}
    B["SikaDeer-Flash<br/>hybrid-ocr only"] --> R
  end
  T["Third reading<br/>SikaDeer-OCR<br/>this line only"]
  MK["Mark ⟦…⟧<br/>human review"]
  LINES["Line text and boxes"]
  S["Layout and tables<br/>PP-DocLayoutV3<br/>rules or SLANet_plus"]
  FULL["Turn upright<br/>SikaDeer-OCR<br/>reads the page"]
  AV["Apple Vision"]
  RES["Response"]
  entry --> prep --> read
  read -->|"agree or settled"| LINES
  read -->|"disputed Chinese line"| T
  read -->|"disputed code or number"| MK
  T -->|"backs a reader"| LINES
  T -->|"otherwise"| MK
  MK --> LINES
  LINES -->|"text"| RES
  LINES -->|"markdown, json"| S
  S --> RES
  entry -->|"sikadeer-ocr, kv"| FULL
  entry -->|"apple-vision"| AV
  FULL --> RES
  AV --> RES
  style entry fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style prep fill:transparent,stroke:#64748b,stroke-width:1.5px
  style read fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

Two readers that generate no text read every line; the language model sees only disputed Chinese lines and whole-page field extraction. `pp-ocr` reads once with PP-OCRv6: no arbitration and no review marks. Modules and arbitration rules are in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Chinese).

## Components

```mermaid
---
config:
  look: neo
---
flowchart TB
  C["Caller<br/>OpenAI SDK, uploader"]
  A["Admin browser"]
  E["Caddy or Cloudflare Tunnel<br/>optional, TLS"]
  subgraph gw["Gateway: LiteLLM Proxy, port 4000"]
    direction LR
    L["Check key and model access<br/>record usage"] ~~~ U["Admin UI"]
  end
  subgraph sv["OCR service, port 8001, loopback only"]
    direction LR
    W["HTTP, limits, queues"]
    W -->|"apple-vision, pp-ocr"| F["fast × N<br/>Apple Vision, PP-OCRv6, layout, tables"]
    W -->|"hybrid-ocr"| R["dual × N<br/>PP-OCRv6 + SikaDeer-Flash"]
    W -->|"disputed Chinese lines, sikadeer-ocr, kv"| U1["full × 1<br/>SikaDeer-OCR"]
  end
  D[("PostgreSQL<br/>keys, models, usage")]
  C --> E
  E --> gw
  A --> gw
  gw --> sv
  gw --> D
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style sv fill:transparent,stroke:#10b981,stroke-width:1.5px
```

Only the gateway faces callers. Services are protected by listening on loopback; only the [Documents API](documents-api.md) also confirms keys with the gateway itself.

| Component | Does | Does not | In the repository |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | Keys, permissions, usage, Admin UI | Inference | `gateway/` |
| Service front end | HTTP, size limits, admission, queues, supervising workers | Recognition | `services/ocr/worker.py`, `lib/aigw/queueing.py` |
| `fast` processes | Decode images, Apple Vision, PP-OCRv6, layout and table assembly | HTTP | `services/ocr/jobs.py`, `vision.py` |
| `dual` processes | Preprocess, detect, both CTC readers, arbitration | HTTP, language model | `services/ocr/src/pipeline/` |
| `full` process | Third reading of disputed lines, `kv` and `sikadeer-ocr` | HTTP | `services/ocr/src/recognizers/sikadeer_full_reader.py` |
| Redact service | Finds personal data in a reading and paints it out; finds faces and barcodes with Apple Vision | Reading pages: it asks the OCR service on loopback | `services/redact/` |
| Document jobs | Splitting whole PDFs, scheduling, retries, resuming and expiry; state in the service's own SQLite | Writing content to the gateway database | `services/ocr/documents/` |
| PostgreSQL | Gateway state | Inputs and results (never stored) | `scripts/setup.sh`, `scripts/backup.sh` |

```text
config/           every setting with its default, read by scripts and services
gateway/          LiteLLM configuration and launcher
services/<name>/  one model service each: code, dependencies, port, smoke test
lib/aigw/         queueing shared by services
clients/python/   client of the OCR interface for applications: typed results, retries (standard library only)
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
  sequence:
    actorMargin: 24
    width: 120
---
sequenceDiagram
  autonumber
  participant C as Caller
  participant L as Gateway
  participant S as OCR service
  participant D as dual process
  participant F as full process
  C->>L: Image, virtual key
  L->>L: Check key
  L->>S: Forward
  alt a queue place is free
    S->>D: Image
    D-->>S: Readings, arbitration,<br/>disputed crops
    opt disputed Chinese lines, full has room
      S->>F: Batched crops
      F-->>S: Third reading
    end
    S-->>L: Result in reading order
    L-->>C: OpenAI-format reply
  else queue full
    S-->>L: 429
    L-->>C: 429
    Note over C: SDK backs off, retries
  end
```


## Design decisions

Why the OCR pipeline is split this way is in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Traditional Chinese); which model to use is in [Choosing a model](ocr-models.md).

### Queueing

- **Admission first.** A request takes its place before any pixel is decoded, so an overloaded service answers 429 at once instead of doing work it will throw away.
- **Three pools.** Quick work, dual reads and the full model queue separately, so slow decoding does not hold up printed pages. If `full` is busy or its process dies, `hybrid-ocr` returns the dual read with its marks instead of an error.
- **One process per worker.** A crash, a hang (`OCR_JOB_TIMEOUT`) or too much memory takes down one job; that process is replaced and the HTTP service keeps answering.
- **Megabytes have limits too.** Queues count jobs, but a 1.9 KB PDF can take a process to 700 MB, and 119 waiting requests may be 32 MB each. So the service reads the memory of a working process 10 times a second and replaces one that goes over its limit, and it sets memory aside for a body before reading it. It reads `phys_footprint`, which counts GPU memory; the resident size does not. `RLIMIT_AS` stopped only one of the two kinds of PDF tried (checked 2026-12).
- **No work for callers who left.** A job whose caller disconnected while waiting is dropped unrun.
- **Merging.** Disputed lines that are waiting together go to the decoder in one call, up to `OCR_BATCH_LINES`; crops of the same size share a batch.
- **No cooldown.** LiteLLM normally pauses a backend that failed. Each model here has a single backend, so a pause would reject everything.

### Processes, not threads

Apple Vision runs one recognition at a time inside a process, so more threads add nothing. Separate processes do (M4 Pro, 8 performance cores, synthetic page, Vision alone, checked 2026-12):

| Vision processes | 1 | 2 | 4 | 6 | 8 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Pages per minute | 210 | 390 | 700 | 960 | 1160 |

Each process takes about 0.5 GB. The default is half the performance cores, which leaves the rest to the gateway, the database and decoding.

### Pixels go to Vision directly

Encoding a photo to PNG before handing it to Vision cost more than recognizing it. The decoded pixels are wrapped in a `CGImage` instead: a 12 MP photo went from 0.89 s to 0.33 s with identical results (checked 2026-12).

### Inference on the CPU

The detector and both CTC readers use the `CPUExecutionProvider` of ONNX Runtime, the full model uses PyTorch on the CPU, and Apple Vision is bound to the CPU compute device. On the CPU the decoder takes about 0.7 s a line, and only disputed lines need it. For speed set `full.device` to `mps`, about 3 times faster (checked 2026-12).

### Memory: size for the peak

Under concurrent load the `full` process peaked at 6.4 GB, each `dual` process at about 2.5 GB and each `fast` process at about 1 GB (about 1.6 GB once it has done `markdown` or `json`), about 16 to 19 GB in total; a 48 GB machine keeps about 29 GB for the system, gateway and database (measured on a 24 GB M4 Pro, checked 2026-12). A `redact` process peaked at 1.9 GB on a page of 50 megapixels. The [default limits](configuration.md#ocr-service) are at least twice these peaks; `full` has none, because on `mps` it has not been measured. Process and thread counts are in [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml).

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
| Who sees plain text | Through Caddy only this Mac; through Cloudflare Tunnel also Cloudflare. The content has no encryption of its own besides TLS: OCR has to see the page |
| Admin surface | Caddy serves the UI and management routes only to `PROXY_ADMIN_RANGES` (this machine by default); the example tunnel publishes only the calling paths; API docs are off unless `API_DOCS=true`; models are added and removed in `gateway/config.yaml` only, not in the UI |
| Identity | Callers use virtual keys; the master key is for administration |
| Documents API | The gateway forwards it to the service. The gateway skips its check only for `POST /v1/documents`; the service confirms key, access and model with the gateway on every request and keeps callers' jobs apart. That route cannot reach the other endpoints of the service |
| Secrets | Kept in the Keychain, never written to files or process arguments |
| Database | A dedicated non-superuser role; credentials stored in it are encrypted with the salt key |
| Content | Inputs and results are not logged; usage records are kept 90 days |
| Input | Data URIs only, never fetched URLs; requests up to 32 MB and 50 megapixels |
| Supply chain | Versions and hashes are locked; the weights are pinned to a revision because they include code that runs on load |
