# Architecture

**English** · [繁體中文](../zh-TW/architecture.md)

For people who maintain or evaluate this gateway: how the parts connect, how a request travels, and why it is built this way. For the optimal placement of Go, Rust, Swift, C++, and Python and the phased refactoring roadmap, see [Language architecture](language-architecture.md). To install it, see [Server deployment](deploy-server.md); request fields are in the [API reference](api.md) and settings in [Configuration](configuration.md).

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
    O["Turn page upright<br/>PP-LCNet"] --> P["Levels, scale, deskew<br/>small writing looked at closer or enlarged<br/>a page aslant turned by its lines"] --> Q["Separate sheets<br/>and sticky notes"] --> D["Find lines in each<br/>PP-OCRv6 det"] --> K["Red stamps off, blue marked<br/>turn sideways lines"]
  end
  subgraph read["Each line"]
    direction LR
    A["PP-OCRv6"] --> R{{"Arbitrate"}}
    B["SikaDeer-Flash<br/>hybrid-ocr only"] --> R
  end
  T["Third reading<br/>SikaDeer-OCR<br/>this line only"]
  MK["Mark ⟦…⟧<br/>human review"]
  LINES["Line text and boxes"]
  S["Layout and tables, sheet by sheet<br/>PP-DocLayoutV3<br/>rules or SLANet_plus"]
  CH["Check amounts and dates<br/>rules, warnings only"]
  FULL["Turn upright<br/>SikaDeer-OCR<br/>reads the page"]
  AV["Apple Vision"]
  RES["Response"]
  entry --> prep --> read
  read -->|"agree or settled"| LINES
  read -->|"disputed Chinese line"| T
  read -->|"disputed code or number"| MK
  T -->|"same as PP-OCRv6"| LINES
  T -->|"otherwise"| MK
  MK --> LINES
  LINES -->|"text"| RES
  LINES -->|"markdown, json"| S
  S --> CH --> RES
  entry -->|"sikadeer-ocr, kv"| FULL
  entry -->|"apple-vision"| AV
  FULL --> RES
  AV --> RES
  style entry fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style prep fill:transparent,stroke:#64748b,stroke-width:1.5px
  style read fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

Two readers that generate no text read every line; the language model sees only disputed Chinese lines and whole-page field extraction. `pp-ocr` reads once with PP-OCRv6: no arbitration, and only lines under a stamp or another sheet, or with numbers that do not agree, are marked for review. Every step of the preparation always runs; there is no switch. Modules and arbitration rules are in the [dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) (Chinese).

## Components

```mermaid
---
config:
  look: neo
---
flowchart TB
  C["Caller<br/>OpenAI SDK, uploader"]
  A["Admin browser"]
  E["Cloudflare Tunnel or WireGuard<br/>optional, encrypted"]
  subgraph gw["Gateway: LiteLLM Proxy, port 4000"]
    direction LR
    L["Check key and model access<br/>record usage"] ~~~ U["Admin UI"]
  end
  subgraph sv["OCR service, port 8001, loopback only"]
    direction LR
    W["HTTP, limits, queues"]
    W -->|"apple-vision, pp-ocr"| F["fast × N<br/>Apple Vision, PP-OCRv6<br/>layout, tables, checks"]
    W -->|"hybrid-ocr"| R["dual × N<br/>preparation, PP-OCRv6 + SikaDeer-Flash"]
    W -->|"disputed Chinese lines, sikadeer-ocr, kv"| U1["full × N<br/>SikaDeer-OCR<br/>2 on ≥48 GB"]
  end
  sv -->|"auto-ocr escalation"| mx
  D[("PostgreSQL<br/>keys, models, usage")]
  C --> E
  E --> gw
  A --> gw
  subgraph rd["De-identification service, port 8002, loopback only"]
    R2["finds personal data and paints it out<br/>rules, OpenCV, Apple Vision"]
  end
  subgraph mx["MLX OCR service, port 8004, loopback only"]
    MX["paddleocr-vl, uzhi-ocr<br/>MLX vision language models"]
  end
  gw --> sv
  gw --> rd
  gw --> mx
  rd -->|"asks for a reading"| sv
  gw --> D
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style sv fill:transparent,stroke:#10b981,stroke-width:1.5px
  style rd fill:transparent,stroke:#f59e0b,stroke-width:1.5px
  style mx fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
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
| MLX OCR service | `paddleocr-vl` and `uzhi-ocr` generate the page text; `auto-ocr` calls `paddleocr-vl` when it escalates | Line boxes, dual read, Documents API | `services/mlx-ocr/` |
| Document jobs | Splitting whole PDFs, scheduling, retries, resuming and expiry; state in the service's own SQLite | Writing content to the gateway database | `services/ocr/documents/` |
| PostgreSQL | Gateway state | Inputs and results (never stored) | `scripts/setup.sh`, `scripts/backup.sh` |

```text
config/           every setting with its default, read by scripts and services
gateway/          LiteLLM configuration and launcher
services/<name>/  one model service each: code, dependencies, port, smoke test
lib/aigw/         queueing shared by services
clients/python/   client of the OCR interface for applications: typed results, retries (standard library only)
scripts/          setup, services, update, backup
deploy/           configuration templates of the public entry
```

## Packages

Direct dependencies and system components. Exact versions are in each service's `uv.lock` and are not copied here; the models and weights are in the [OCR design document](../../services/ocr/docs/ARCHITECTURE.md) (in Chinese).

| Package | Used by | What for | Licence |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy (`litellm[proxy,extra-proxy]`) | gateway | keys, routing, usage, admin UI | MIT; its `enterprise/` part is licensed separately |
| Prisma Client Python | gateway | LiteLLM's PostgreSQL client | Apache-2.0 |
| FastAPI, Uvicorn, Pydantic | OCR, de-identification, MLX OCR | HTTP interface and parameter checks | MIT, BSD-3-Clause, MIT |
| NumPy, OpenCV (`opencv-python-headless`) | OCR, de-identification | tensors, image preparation, contours, erasing | BSD-3-Clause and others, Apache-2.0 |
| Pillow | OCR, de-identification, MLX OCR | image decoding and encoding | MIT-CMU |
| mlx-vlm | MLX OCR | runs PaddleOCR-VL and Uzhi-OCR on Apple Silicon | MIT |
| pypdfium2 | OCR, de-identification | PDF to pictures and back | BSD-3-Clause, Apache-2.0 |
| PyObjC (Vision, Quartz) | OCR, de-identification | calls Apple Vision | MIT |
| ONNX Runtime | OCR | runs the ONNX models; CPU and Core ML providers | MIT |
| PyTorch, Transformers, safetensors | OCR | the full model (GPU or CPU) and the Flash fallback | BSD-style, Apache-2.0, Apache-2.0 |
| sikadeer-ocr, sikadeer-flash-ocr | OCR | code of the two models (git, pinned commits) | Apache-2.0 |
| python-multipart, PyYAML | OCR | document uploads, settings files | Apache-2.0, MIT |
| phonenumberslite | de-identification | phone numbers | Apache-2.0 |
| python-stdnum | de-identification | Luhn check of card numbers | LGPL-2.1-or-later |
| PostgreSQL 18, uv, Node.js | system (Homebrew) | the gateway's database, Python environments, Prisma | PostgreSQL License, MIT or Apache-2.0, MIT |
| cloudflared | system (optional) | entry for other machines (Cloudflare Tunnel) | Apache-2.0 |
| wireproxy | system (optional) | entry for other machines (WireGuard, run in user space) | ISC |

`clients/python` uses the standard library only.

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
      P["cloudflared, optional<br/>Cloudflare Tunnel"]
      V["wireguard, optional<br/>wireproxy"]
      G["gateway"]
      S["one per service<br/>ocr, redact, mlx-ocr"]
      B["backup<br/>daily 03:30"]
      U["update, optional<br/>daily 04:30"]
    end
    DB[("PostgreSQL<br/>brew services")]
    K["Login Keychain<br/>four secrets"]
    F["models/, logs/, backups/"]
    H["GPU (Metal)<br/>Neural Engine"]
  end
  R -->|"update.sh pulls: run by you or the update job"| srv
  C -->|"HTTPS, through Cloudflare"| P
  C -->|"WireGuard"| V
  P --> G
  V --> G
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
  participant A as fast process
  C->>L: Image, virtual key
  L->>L: Check key
  L->>S: Forward
  alt a queue place is free
    S->>D: Image
    D->>D: Upright, separate sheets<br/>stamps, sideways lines
    D-->>S: Readings, arbitration,<br/>disputed crops
    opt disputed Chinese lines, full has room
      S->>F: Batched crops
      F-->>S: Third reading
    end
    opt markdown, json
      S->>A: Image and the lines read
      A-->>S: Layout, tables, fields<br/>checks of amounts, dates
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
- **One process per worker.** A crash, a hang (`OCR_JOB_TIMEOUT`) or too much memory takes down one job; that process is replaced and the HTTP service keeps answering. A process that cannot load its models at its start is replaced too, up to twice and one at a time.
- **Megabytes have limits too.** Queues count jobs, but a 1.9 KB PDF can take a process to 700 MB, and 119 waiting requests may be 32 MB each. So the service reads the memory of a working process 10 times a second and replaces one that goes over its limit, and it sets memory aside for a body before reading it. It reads `phys_footprint`, which counts GPU memory; the resident size does not. `RLIMIT_AS` stopped only one of the two kinds of PDF tried (checked 2026-12).
- **No work for callers who left.** A job whose caller disconnected while waiting is dropped unrun.
- **Merging.** Disputed lines that are waiting together go to the decoder in one call, up to `OCR_BATCH_LINES`; crops of the same size share a batch.
- **No cooldown.** LiteLLM normally pauses a backend that failed. Each model here has a single backend, so a pause would reject everything.

### One OCR model, two entries

LiteLLM's own `/v1/ocr` works only with providers such as Mistral, while Chat Completions uses the OpenAI format. Each OCR model therefore has two entries of the same name in `gateway/config.yaml`, both pointing at the same service.

| Approach | Used | Why |
| :--- | :--- | :--- |
| Two entries of one name, told apart by `weight` and `supported_endpoints` | Yes | Both endpoints share one set of keys, model limits, rates and usage |
| Telling them apart by `order` | No | A failed call is sent a second time |
| Forwarding `/v1/ocr` straight to the service (pass-through) | No | The service would have to check keys itself, and the rate limits and usage of the model would not apply |

Tested with LiteLLM 1.113.7 (2026-12); the install job of CI checks it again on an upgrade.

### Processes, not threads

Apple Vision runs one recognition at a time inside a process, so more threads add nothing. Separate processes do (M4 Pro, 8 performance cores, synthetic page, Vision alone, checked 2026-12):

| Vision processes | 1 | 2 | 4 | 6 | 8 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| Pages per minute | 210 | 390 | 700 | 960 | 1160 |

Each process takes about 0.5 GB.

### Two pools share the cores

`fast` and `dual` each have processes for the whole machine: one per 2 cores and one per 4, efficiency cores not counted. A job counts for that many cores and starts when they are free, first come, first served. So one kind of work alone gets the whole machine, and two kinds together do not start more than the machine can run. Each pool may always run one job, so a small image never waits for a long page of the other pool. The cores are counted, not bound: macOS places the threads. `full` is not counted, because it computes on the GPU.

Pages per minute by the number of `fast` + `dual` processes, on an M5 Max with 18 cores and 48 GB (40 phone photos and scans, 8 to 24 callers at once, checked 2026-12):

| Processes | 3 + 1 | 6 + 3 | 9 + 4 |
| :--- | ---: | ---: | ---: |
| `apple-vision` alone | 490 | 870 | 1200 |
| `pp-ocr` alone | 41 | 56 | 54 |
| `hybrid-ocr` alone | 15 | 28 | 29 |
| `pp-ocr` + `hybrid-ocr` together | 34 + 10 | 31 + 12 | 37 + 10 |
| Peak memory of the whole service, the three `pp-ocr` and `hybrid-ocr` loads | 9.6 GB | 15.5 GB | 19.4 GB |

The first column is what the formula gave when it counted only the 6 fastest cores. `pp-ocr` and `hybrid-ocr` read the same text in all three. With one caller at a time, a page takes as long as before: 5 seconds with `pp-ocr`, 9 with `hybrid-ocr`. Two kinds together gain little, because 3 + 1 processes already kept 14 of the 18 cores busy. With 9 + 4 processes that did not share, the peak was 22 GB instead of 18, at about the same speed (2 threads per process).

### Pixels go to Vision directly

Encoding a photo to PNG before handing it to Vision cost more than recognizing it. The decoded pixels are wrapped in a `CGImage` instead: a 12 MP photo went from 0.89 s to 0.33 s with identical results (checked 2026-12).

### Inference: the full model on the GPU, the rest on the CPU

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph dflt["Apple GPU: default"]
    FULL["Full SikaDeer-OCR<br/>PyTorch mps<br/>full.device: auto"]
  end
  subgraph opt["Apple GPU: one inference process, OCR_COREML=true (default on)"]
    direction LR
    DET["PP-OCRv6 detection<br/>Core ML, 3 page sizes"] ~~~ REC["PP-OCRv6 recognition<br/>Core ML, 4 lines a call, 6 widths"] ~~~ FLASH["SikaDeer-Flash recognition<br/>PyTorch MPS BF16, shared weights"]
  end
  subgraph cpu["CPU"]
    direction LR
    ORT["ONNX Runtime<br/>detector, both CTC readers<br/>layout, table, orientation"] ~~~ CV["OpenCV and rules<br/>separate sheets, stamps<br/>checks of amounts, dates"] ~~~ AV["Apple Vision OCR<br/>bound to the CPU"] ~~~ RD["De-identification<br/>rules, OpenCV"]
  end
  subgraph sys["macOS picks the device"]
    FV["Apple Vision<br/>faces, barcodes"]
  end
  dflt ~~~ opt ~~~ cpu ~~~ sys
  style dflt fill:transparent,stroke:#10b981,stroke-width:1.5px
  style opt fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
  style cpu fill:transparent,stroke:#64748b,stroke-width:1.5px
  style sys fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
```

The detector and both CTC readers use the `CPUExecutionProvider` of ONNX Runtime, and Apple Vision is bound to the CPU compute device (naming the GPU or the Neural Engine instead changed neither its speed nor its text on 60 generated pages, checked 2026-12). The full model uses PyTorch on the GPU (`full.device: auto`): about 0.24 s a disputed line against 0.7 s on the CPU (checked 2026-12). It reads as well there as on the CPU: 362 wrong characters against 363 on 50 lines and 4 whole pages, all generated (checked 2026-12). `full.device: cpu` keeps it off the GPU.

On the CPU, reader A reads one line a call with one thread, and `reader_a_threads` calls run at the same time, as reader B does. The recognition model of PP-OCRv6 takes about 5 times as long for a line in a batch as for a line alone, and a line is too small to share out: 4 threads read it only twice as fast as one. For 8 lines of width 320, one batch of 8 on 4 threads took 230 ms, and 8 calls of one line, 4 at a time, took 66 ms; for 40 lines it was 1,150 ms against 306 ms (M4 Pro, checked 2026-12). The readings are the same: of the 152 pages and photos of the Traditional Chinese part of MDPBench, leaving out the 18 that lie aslant and [are now turned](ocr-evaluation.md#image-quality), none of the 134 had another text or another line box, and 8 of 6,525 lines had another confidence, by 0.001 at most. Old and new were run one after the other, two processes side by side, on a machine that was doing other work as well (load 11 to 17 both times): one of these 134 took 3.6 s where it took 6.6 s; the 18 that are turned are detected all over again and took 6.9 s where they took 6.6 s; all 152 together, 4.0 s where it took 6.6 s. In the first half of `hybrid-ocr` (68 of the pictures) the 57 that are not turned took 4.0 s where they took 5.6 s, with the same text and the same line boxes as well, and the 11 that are turned 6.6 s where they took 5.6 s. With four processes (36 of the pictures, measured before pages were turned and before sheets that overlap were looked for), 4.4 s where it took 5.9 s. `recognizer.a_batch` brings batches back; the path on the GPU is unchanged: with Core ML on, old and new read 15 of the pictures with the same text, line boxes and confidences. The table under [Two pools share the cores](#two-pools-share-the-cores) and the two tables about the GPU below were measured on the server before this change and have not been measured again.

The orientation check looks for the lines of a page before it judges it, and the reading that follows reuses what was found: the detector remembers the SHA-256 of the page it looked at last and the boxes it found, and does not look again at the same pixels, which saves a detection of about 1.1 s. A page taken for turned is detected once more, turned upright, to make sure, and the reading reuses that one; a page that is then scaled or straightened is detected again, for its pixels differ. It keeps the fingerprint only, not the pixels. The detector and reader A now normalise their input with a table (`cv2.LUT`): about 11 ms a page where it took 65 ms, and the same numbers to the last bit.

The detector and recognition (reader A) of PP-OCRv6 and SikaDeer-Flash (reader B) run on the GPU **by default** (tuned for a 48 GB Mac Studio M5 Max server; set `OCR_COREML=false` to force CPU). **One inference process holds every Core ML session and the Flash MPS model**, and the `fast` and `dual` processes send it their prepared pages and lines through shared memory (`rec_batch: 4`, `MERGE_LINES: 64`, `OCR_BATCH_LINES: 64`, `OCR_BODY_BUDGET_MB: 4096`, `DOCUMENTS_MAX_ACTIVE_JOBS: 20`, `GATEWAY_MAX_REQUESTS: 128`). On a 48 GB M5 Max, the default pools are `fast × 8`, `dual × 6` (GPU cost: 3 CPU cores per dual worker), and `full × 2` (`OCR_FULL_WORKERS`, auto `2` on >= 48 GB; `/v1/documents` scheduler runners: `8 / 12 / 4`). PP-OCRv6 uses the `CoreMLExecutionProvider` of ONNX Runtime, while SikaDeer-Flash uses PyTorch `mps` BF16 (loading `models/sikadeer-flash-ocr/model.safetensors` when present, or reusing `encoder.*` and `ctc.*` from `models/sikadeer-ocr/model.safetensors` without an extra download, on its own lane thread so detection never blocks it; waiting small Flash requests are merged into a single forward pass while keeping each request's own `banned` mask). The Core ML part takes about 9 GB, however many processes use it; with sessions of its own, each `fast` process took 3.5 GB instead of 1.9, for reader A alone. Every session has its own thread, so a page in the detector does not hold up the lines of another: 280 pages a minute instead of 243 with one thread for all (3 `fast` processes, generated pages). `det_shapes: []` leaves the detector on the CPU: the inference process then takes 2 GB, but every `fast` process at work more, so with 9 of them the whole service takes no less. For multi-page PDF batching and `kv` latency: each worker caches one open sandboxed PDF parser (15 s idle TTL, discarded immediately on any error); `pp-ocr` with layout/tables decodes the page once (`pp_ocr_described`); `/v1/documents` runs `WORKERS["dual"] * 2` dual runners and `WORKERS["full"] * 2` full runners; and `kv` runs `full` (`read_kv_fast` with GPU orientation) in parallel with `fast` (`pp_ocr_lines`) and verifies fields with pure-stdlib `verify_kv_lines` (falling back to `read_kv_checked` if `fast` is overloaded or fails). The two M5 Max tables below are pre-GPU-Flash baselines to be re-measured on the server with `bench.py`.

`pp-ocr` on 152 pages and phone photos, 8 at a time, on an M5 Max with 18 cores and 48 GB, the full model not loaded (checked 2026-12):

| What runs on the GPU | `fast` processes | Pages per minute | Peak memory of the whole service | Wrong characters |
| :--- | ---: | ---: | ---: | ---: |
| Nothing | 9 | 67 | 12.9 GB | 39.9 % |
| Reader A, sessions in every process | 6 | 127 | 20.4 GB | 39.6 % |
| Reader A, one inference process | 9 | 135 | 16.2 GB | 39.6 % |
| Detector and reader A, one inference process | 9 | 304 | 15.4 GB | 39.7 % |

The set is a hard one, from 7 % wrong on plain printed pages to 60 % on photos of mixed ones; each kind is within 2 points in all four. These four speeds were taken before v1.1.0, the two middle rows just before v1.0.0.

The installed service of v1.1.0 with `OCR_COREML` off and then on, the full model loaded, 9 `fast` and 4 `dual` processes, the pages of MDPBench in Traditional Chinese sent to the OCR service itself (checked 2026-12):

| Load | CPU | GPU |
| :--- | ---: | ---: |
| `pp-ocr`, one page at a time (26 pages), median | 2.62 s | 0.75 s |
| `hybrid-ocr`, one page at a time (13 pages), median | 4.07 s | 3.24 s |
| `pp-ocr`, 16 callers (152 pages), pages per minute | 65 | 235 |
| `hybrid-ocr`, 8 callers (38 pages), pages per minute | 30 | 50 |
| Wrong characters, `pp-ocr` with 16 callers | 37.4 % | 37.1 % |
| Wrong characters, `hybrid-ocr` with 8 callers | 43.6 % | 43.6 % |
| Peak memory of the whole service over all of the above | 20.7 GB | 21.9 GB |

`hybrid-ocr` gained less in the baseline table above because its second reader (SikaDeer-Flash) stayed on the CPU at the time; with `OCR_COREML=true` (now on by default), it also runs inside the inference process on MPS BF16 (falling back to CPU ONNX whenever MPS or weights are unavailable or a run fails).

#### Mac Studio M5 Max 48 GB live benchmark (`115ea8e`, 2026-12-24, synthetic pages)

Measured directly against `http://127.0.0.1:8001/v1/ocr` after deploying PR #64 + PR #65 (`fast × 8`, `dual × 6`, `full × 2`, `rec_batch: 4`, `MERGE_LINES: 64`, `OCR_COREML=true`; 24-line Traditional Chinese A4 `1654×2339`, 6-field form `900×500`, 5-page 200 DPI PDF):

| Load | Concurrency / Total | OK | Throughput / Wall | `p50` | `p95` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `pp-ocr` A4 Chinese page | `c=1` / `n=4` | `4/4` | 150.1 pages/min | 0.40 s | 0.41 s |
| `pp-ocr` A4 Chinese page | `c=16` / `n=32` | `32/32` | **466.1 pages/min** | 1.62 s | 2.75 s |
| `hybrid-ocr` A4 Chinese page | `c=1` / `n=4` | `4/4` | 101.9 pages/min | **0.58 s** | 0.61 s |
| `hybrid-ocr` A4 Chinese page | `c=12` / `n=24` | `24/24` | **196.4 pages/min** | 3.15 s | 4.13 s |
| `kv` form (6 fields) | `c=1` / `n=2` | `2/2` | 34.4 forms/min | **1.76 s** | 1.76 s |
| `kv` form (6 fields) | `c=2` / `n=4` | `4/4` | **49.1 forms/min** | 2.45 s | 2.46 s |
| 5-page 200 DPI PDF (`pp-ocr` `markdown`) | whole file | `5/5` | **1.77 s (0.35 s/p)** | — | — |

Total `phys_footprint` across all 18 OCR processes: **20.91 GB** idle (`9.90 GB` inference process, `3.50 GB` × 2 `full`) → **22.19 GB** post-load (`9.97 GB` inference, `3.51 GB` × 2 `full`), **0.00M swap** (~25.8 GB headroom left on 48 GB). Native `lib/aigw/pdfchild.swift` bound to bundled `libpdfium.dylib` (10-page 200 DPI synthetic PDF, `max pixel diff = 0`): on M5 Max 48 GB (`6a6fe16`) cold spawn dropped `49.2 → 20.5 ms/p` (**2.40×**) and reused rendering `12.8 → 7.8 ms/p` (**1.63×**, **6.28×** faster than cold Python overall); on M4 Pro cold `68.2 → 25.5 ms/p` (2.67×) and reused `16.6 → 9.3 ms/p` (1.79×). Switching red-stamp re-detection to a local ROI (`stamps.separate(..., roi=True)`) cut A4 stamped re-detection from `1,080.7 → 190.4 ms` (**5.67×**, keeping all 24 lines, measured on M4 Pro). The MDPBench tables above remain the reference for hard real-world error rates. Just before v1.0.0, on 40 images of the set above, the GPU also left most cores free (3.3 in use instead of 17.4 with `pp-ocr`, 4.7 instead of 10.6 with `hybrid-ocr`), and both engines at once read 170 + 20 pages a minute instead of 45 + 13. The text was not the same, but as good: 1.4 % of the characters of `pp-ocr` differed and 3.5 % of those of `hybrid-ocr`. More `dual` processes do not help: with 9 instead of 4, `hybrid-ocr` read 39 pages a minute alone and 21 beside `pp-ocr`, for 2 GB more, while most cores were free. So the numbers of processes are the same with the GPU, except for the memory.

Core ML puts a whole model on the GPU only when it knows every shape: with a free dimension, ONNX Runtime leaves nodes such as Resize on the CPU and Core ML optimises again for every new shape. So a model on the GPU is pinned to a short list of shapes with one session each (`coreml` in [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml)). Core ML keeps GPU buffers for every shape, so more shapes and larger batches cost memory: with 8 lines at a time, 6 widths and 12 detector shapes, a process took 21 GB. A page, or a batch of lines, is padded up to the smallest shape that holds it, and the padding is cut off the output. A page larger than every shape (or more than 4 times the smallest that holds it), a session that did not build, a run that fails, `OCR_COREML=false` and a build of ONNX Runtime without the provider all leave the work to the CPU session, which every reader and the detector keep. The service therefore never depends on the GPU.

Checked on an M4 Pro with another benchmark running (2026-12): detection of a page took 24 to 300 ms instead of 106 to 1216 ms, and 64 lines, 8 at a time, took 0.55 s instead of 6.4 s; two at a time take about as long per line. The GPU computes what the CPU computes: the same padded input gave the same text and the same confidences on both. Padding does change what the model sees, so what the detector pads with matters: it pads with zero, the mean colour. Repeating the last row and column of the page moved the boxes less on rendered pages, but on a tall receipt photographed with a phone it filled more than half the input with the dark edge of the photo, and two such pages lost 2 and 4 of their 54 boxes with no error. With zero padding and both models on the GPU, 80 generated pages (13,451 characters of each quality) had 2, 7, 2 and 1,205 wrong characters as clean, scanned, photographed and photocopied pages, against 6, 3, 2 and 1,316 with everything on the CPU (M5 Max, 2026-12). Padding also moved the confidence of 202 of 4,709 lines by more than 0.05, which changes which lines `hybrid-ocr` sends to the third reading. Fewer than 6 widths pad more and move more lines.

The Neural Engine is not used. ONNX Runtime keeps the FP32 of the model and Core ML does not run FP32 there; an FP16 copy of reader A was faster there and took less memory (about 1.6 GB for 6 widths), but converting it needs another dependency and one of four trial runs hung, so it is not used; detection was no faster. Core AI, the newer framework of macOS 27, was tried for reader A (FP16, fixed widths, on the GPU, behind the same inference process): 254 pages a minute against 243, a peak of 8.4 GB against 9.4 and 1,603 wrong characters against 1,590, which is too little for a converter and a runtime more to depend on. On the Neural Engine it was slower than on the GPU, 7.0 ms a call against 4.2 (checked 2026-12). The layout model does not build with a fixed shape, the table model keeps 90 of its 190 nodes on the CPU anyway, and ONNX Runtime 1.32 has no Core ML implementation of quantized operators, which an int8 model such as the Flash reader uses (read from its source, not tried), so those stay on the CPU.

### Memory: size for the peak

| Process | 152 phone photos and scans | The largest page allowed: 50 megapixels, square, dense | Default limit |
| :--- | ---: | ---: | ---: |
| `fast`, `markdown` included | 2.1 GB | 2.7 GB | 4 GB |
| `dual` | 2.4 GB | 2.9 GB | 5 GB |

Measured on an M5 Max with macOS 27.3 and `coreml:` off, checked 2026-12. With the default numbers of processes, the most that can be at its peak at once takes about 36 GB on a machine with 18 cores and the full model on the GPU (9 `fast` and 1 `dual` at work, 3 `dual` idle), and about 23 GB with 8 performance cores and the full model on the CPU. On a machine with less memory for its cores there are fewer processes: 8 GB are left for the full model and the other programs, and each process counts for 3 GB. What a page takes, on top of the 0.3 to 1 GB between pages:

- **Text detection**: 1.3 GB for a page of 2048 × 1536 pixels and up to 2 GB for a square one. A larger page is first scaled down to 2048 pixels a side; one whose writing is then too small is looked at in full instead, in pieces no larger than that, and what comes on top is the probability map and the normalised pixels of the whole page: for a page of 3,705 × 4,084 pixels full of small writing the peak of a single process went from 1.8 GB to 2.2 GB (M4 Pro, checked 2026-12).
- **SikaDeer-Flash, by the area of the piece it reads**: attention grows with the square of the area. A line of text takes a few MB, a box of 768 × 768 pixels 1.3 GB and one of 1280 × 1280 10 GB. The detector sometimes draws such a box around part of a picture. So a piece of more than 768 × 768 pixels is scaled down to that area, and pieces of more than 512 × 512 are read one at a time.
- **Freed memory that malloc keeps**: macOS counts it as used by the process. With it, `dual` processes took 3.5 GB on ordinary pages and stayed above 4 GB for several pages after a large picture. The service turns this cache off for its worker processes (`MallocLargeCache=0`), which costs about 2 to 3 % more CPU time for a page and about 5 % for a small image of a few lines.

On the CPU the `full` process peaked at 6.6 GB (24 GB M4 Pro, checked 2026-12). On the GPU it peaked at 4.9 GB and takes 3.6 to 3.8 GB between jobs, because each job gives back the GPU buffers PyTorch would keep; without that it grew from 4.1 to 5.4 GB in three pages. A `redact` process peaked at 1.9 GB on a page of 50 megapixels. The [default limits](configuration.md#ocr-service) of `full` and `redact` are at least twice these peaks. With `coreml:` on, the inference process takes about 9 GB (8.4 to 8.9 GB measured, and no more after 10 minutes and 3,080 pages without a pause), which the default numbers of processes leave room for, and a `fast` process peaks lower, at 1.5 GB instead of 1.9, because the detector is not in it. The limits stay the same; the inference process has none, because it builds only the shapes in the list. Measure with `footprint`, because the resident size does not show GPU allocations. Process and thread counts are in [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml).

### Native, no containers

Linux containers on macOS run in a virtual machine and cannot use Metal or Apple Vision. So dependencies come from Homebrew, services run under launchd, and secrets live in the Keychain.

### LaunchAgent, not LaunchDaemon

Secrets are in the user's login Keychain, so the services run as LaunchAgents in that user's session. Jobs are marked `Interactive`, without which launchd throttles their CPU and I/O, and may open 8192 files instead of 256. The price of an agent is that someone must be logged in after a reboot; see [Server deployment](deploy-server.md#2-decide-how-to-recover-after-a-reboot).

### git is the source of truth, without a GitOps controller

Code, configuration, lockfiles and service definitions are in git; machine differences live only in `settings.env`. A person runs `update.sh` on the server, or turns on the optional [automatic updates](operations.md#automatic-updates). The update counts as good only after each service passes a real inference, and rolls back otherwise.

| Approach | Used | Why |
| :--- | :--- | :--- |
| A person runs `update.sh` to pull | Yes, the default | Reversible and traceable on one machine, nothing extra to run |
| Scheduled pulls of signed version tags | Optional, off by default | Being able to push is not enough: code reaches the server only with a signing key, and the list of trusted keys is on the server, where a push cannot change it |
| Controllers such as Argo CD or Flux | No | They reconcile Kubernetes clusters |
| Scheduled pulls of the newest commit | No | Anything pushed to a public repository would run on the server |

### TLS is a separate piece

The gateway listens on loopback, and other machines come in through the Cloudflare Tunnel or WireGuard in front of it, see [Let other machines in](deploy-server.md#10-let-other-machines-in). Without either the gateway still serves this machine.

Cloudflare [recommends managing a tunnel in its dashboard for most uses](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/), because the configuration can then be changed from any machine. This project uses a file on the server, because which paths are public is a security boundary: the template is in version control, and a test checks which paths it lets through and refuses.

WireGuard runs in wireproxy rather than in the WireGuard app of macOS or `wg-quick`: it creates no network interface, so it needs no administrator rights and lets no peer reach another port of this Mac. The price is that it forwards TCP connections and cannot restrict paths.

launchd only starts a program again when it has ended, and wireproxy keeps running with a dead tunnel: it looks up a host name in `Endpoint` once. `scripts/wireguard_watch.py` therefore runs it, looks at the last handshakes once a minute and ends when a new start can help. All peers share one process. One process for each would keep a restart from touching the others, at the price of a configuration and a job for every peer; instead a peer that is merely off is no reason to restart. Nor does it restart while wireproxy would refuse to start, such as with a name that cannot be looked up: the tunnels that still work would be lost.

### Dependency problems already handled

| Problem | Cause | What this repository does |
| :--- | :--- | :--- |
| `/ui` returns 404 | The LiteLLM 1.114.x PyPI wheels ship without the Admin UI ([BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358), checked 2026-12) | Pin 1.113.7; `setup.sh` checks that the UI files exist |
| Cannot connect to the database after a pip install | Prisma is not part of the `proxy` extra | Install `extra-proxy` too and run `prisma generate` |
| Reporting views are not created | LiteLLM matches an English error message, but a localized PostgreSQL replies in its own language | Set `lc_messages = 'C'` on the `litellm` database only |

### Pluggable preprocessing, C++17 GCD acceleration and fair queueing

Image preprocessing runs as a composable stage pipeline under `services/ocr/src/pipeline/preprocess/` (`PreprocessPipeline`, presets such as `default` / `scan_clean` / `mobile_photo` / `accounting_voucher`, and per-stage `timings_ms`). On macOS, `scripts/setup.sh` compiles `services/ocr/libpreprocess_native.dylib` (zero external dependencies, C++17 + Apple GCD) containing:

- `normalize_illumination_rgb_u8`: fused bilinear background upsampling, illumination division and rounding without full-frame `float32` allocations.
- `estimate_skew_binary_u8`: parallel sparse-ink projection search replacing dense `warpAffine` sweeps.
- `SlabPool` (`NativeSlabPool` in `native.py`): thread-safe fixed-size slab allocator exposing zero-copy `uint8` NumPy views (`apply_illumination_into()` writes directly into caller-owned slab views).

If the native library is absent, every stage falls back cleanly to OpenCV/NumPy. On M5 Max, warm 300-DPI A4 preprocessing dropped from ~91 ms to ~40 ms (`services/ocr/baselines/m5-max-48gb.json` guards `preprocess_a4_total_ms`).

For concurrent multi-project traffic, `WorkerPool` schedules jobs with per-tenant Deficit Round Robin (DRR) keyed by `tenant_from_headers()` (`X-Project-Id` > `X-Tenant-Id` > `X-LiteLLM-User-Id` > `X-Forwarded-User` > hashed `Authorization` > `"default"`), while async PDF `PoolReader` jobs use `doc:<id>` so large PDFs interleave page by page instead of starving single-page requests. `Lane.admit()` checks `kern.memorystatus_vm_pressure_level` via `libSystem.sysctlbyname` and sheds load with `Overloaded` at critical pressure to protect unified memory from swap thrashing.

For mixed workloads, `auto-ocr` uses a two-stage router (`services/ocr/src/pipeline/router.py` and `worker.py`): a pre-check of `blurry_fax` or `watermark` sends the page straight to `paddleocr-vl` on `:8004`, and `lines` is then empty. Other pages run `pp-ocr` first and escalate on `low_quality`, `blurry_fax`, `watermark`, `vertical_layout`, `low_line_confidence` (any line below 0.50) or `low_confidence` (median below 0.88). A successful escalation replaces the page `text` with the VLM output; a post-pass escalation keeps the `pp-ocr` line boxes. If `:8004` is down, the `pp-ocr` result is returned.

## Security boundaries

| Boundary | Measure |
| :--- | :--- |
| Network | Gateway and services listen on `127.0.0.1`; the TLS of Cloudflare or WireGuard encrypts calls from other machines, and `cloudflared` and `wireproxy` only connect outwards |
| Who sees plain text | Called on the server, over an SSH tunnel or through WireGuard, only the two ends; through Cloudflare Tunnel also Cloudflare. The content has no encryption of its own besides that of the transport: OCR has to see the page |
| Admin surface | The tunnel publishes only the calling paths; the UI and management routes are reached over an SSH tunnel; a WireGuard peer reaches them too, held back by the login and the network rules on its side; API docs are off unless `API_DOCS=true`; models are added and removed in `gateway/config.yaml` only, not in the UI |
| Identity | Callers use virtual keys; the master key is for administration |
| Documents API | The gateway forwards it to the service. The gateway skips its check only for `POST /v1/documents`; the service confirms key, access and model with the gateway on every request and keeps callers' jobs apart. That route cannot reach the other endpoints of the service |
| Secrets | Kept in the Keychain, never written to files or process arguments |
| Database | A dedicated non-superuser role; credentials stored in it are encrypted with the salt key |
| Content | Inputs and results are not logged; usage records are kept 90 days |
| Input | Uploaded files and data URIs only, never fetched URLs; requests up to 32 MB and 50 megapixels |
| Outbound | The gateway fetches no price lists, announcements or templates and sends no telemetry (`gateway/run.sh`) |
| Deployment | Only commits that passed CI are deployed; automatic updates also need a version tag signed by a trusted key |
| Supply chain | Versions and hashes are locked. The OCR service weights are pinned to a revision and checked against a hash, because the full model includes code that runs on load. Weights downloaded by `services/mlx-ocr/fetch.sh` have no pinned revision and no hash check |
