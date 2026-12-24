# Language architecture

**English** · [繁體中文](../zh-TW/language-architecture.md)

This document defines the optimal responsibility boundary for each language (Go, Rust, Swift/Obj-C, C++/Obj-C++, Python) in `macos-ai-gateway` running natively on a **Mac Studio M5 Max 48 GB** (18 CPU cores, 32/40 GPU cores, 48 GB unified memory, no containers, launchd + Homebrew + Keychain), along with a phased refactoring roadmap. See [Architecture](architecture.md) for the current system and [Dual-read architecture](../../services/ocr/docs/ARCHITECTURE.md) for the OCR pipeline internals.

<img src="../assets/language-architecture.en.png" alt="Optimal language placement layered architecture diagram for macos-ai-gateway" width="100%">

## Core principle

**Do not rewrite the entire repository in a single language.**

- **100% C++** slows iteration on the 15 domain-specific OCR preprocessing and long-tail rules (overlapping receipts, sticky notes, red/blue stamps, sideways lines, amount/date checks) by 3–5×, and forces server CD to maintain heavy C++ build toolchains—while measured bottlenecks sit in GPU inference and PDF sandbox startup, not in glue code.
- **100% Python** pays GIL, memory footprint, and IPC overhead on high-concurrency gateways, untrusted PDF sandboxing, 50 MP image de-identification, and unified GPU scheduling.
- **Best strategy**: **put each runtime bottleneck on its strongest native language, and keep Python permanently for offline R&D and fast-changing domain rules**, separated by clean boundaries (loopback HTTP, shared memory, `stdin`/`stdout` pipes, C ABI).

## Per-language placement matrix

| Language | Optimal modules | Why it wins on M5 Max 48 GB | What NOT to put here |
| :--- | :--- | :--- | :--- |
| **Go** | • Entry & tunneling: `deploy/` (`cloudflared`, `wireproxy`)<br>• API gateway: `gateway/` (long-term LiteLLM replacement)<br>• HTTP & scheduling: `services/ocr/worker.py`, `services/ocr/documents/` | Single static binary, ~30–50 MB idle memory (hundreds of MB leaner than Python gateway + FastAPI); native goroutines handle queuing, timeouts, cancellation, and streaming; eliminates LiteLLM supply-chain churn and matches `wireproxy`. | Image processing and deep-learning inference (`cgo` overhead and poor Metal/CoreML ergonomics). |
| **Rust** | • PDF sandbox parser (optional replacement for `lib/aigw/pdfchild.py`)<br>• De-identification engine: `services/redact/` (regex/PII rules & masking via `PyO3`) | **Memory safety** against hostile/malformed PDFs and 50 MP images (no segfaults or buffer overflows); no GC, < 5 ms cold start; GIL-free multithreading for PII scanning and pixel redaction. | Apple GPU / CoreML / MLX model execution (ecosystem lags Obj-C++/C++/Python). |
| **Swift / Obj-C** | • Native PDF sandbox: `lib/aigw/pdfchild.swift` (landed; next step links `libpdfium.dylib`)<br>• Apple framework bridges: `Vision`, `PDFKit`, `ImageIO`, `Accelerate (vImage)`, `CoreImage` | `/usr/bin/swift` is **pre-installed on macOS** (zero extra deps; compiles to ~86 KB); direct access to `sandbox_init`, Accelerate NEON SIMD, and native Apple Silicon hardware decoders. | Cross-platform Linux core logic or trainable ML pipelines. |
| **C++ / Obj-C++** | • Unified GPU daemon: `services/ocr/src/pipeline/inference.py` (long-term `CoreML` + `Metal 4` + `MLX C++`)<br>• Profiled image hot loops: `stamps.py`, `sheets.py`, `notes.py` (`nanobind`) | Direct access to **Metal 4 / CoreML / MLX C++ / ONNX Runtime C++**, `IOSurface` / `CVPixelBuffer` zero-copy on 48 GB unified memory, precise memory pooling, and dynamic batching across M5 Max's per-core GPU Neural Accelerators. | Long-tail business rules, HTTP routing, config management, and rapidly tuned arbitration heuristics. |
| **Python** | • Offline R&D & regression: `trainer_ctc.py`, `evaluate.py`, `bench.py`<br>• Long-tail OCR prep & arbitration: `services/ocr/src/pipeline/` (15 modules) | Source of truth for all SOTA document models (PP-OCRv6, SikaDeer, layout/table); unmatched speed for visual debugging, data curation, fine-tuning, and CER regression tests. | High-concurrency public gateways, untrusted PDF parsing, and unified GPU scheduling hot paths. |

## Inter-layer IPC and ABI boundaries

```mermaid
flowchart LR
  GO["Go gateway & scheduler"] -->|"HTTP loopback (127.0.0.1)"| PY["Python prep & arbitration"]
  GO -->|"stdin JSON + raw RGB pipe"| SB["Swift / Rust PDF sandbox<br/>(sandbox_init)"]
  GO -->|"HTTP /v1"| RD["Rust de-id engine<br/>(services/redact)"]
  PY <-->|"nanobind / PyO3 (in-process)"| HOT["C++ image hot loops"]
  PY <-->|"Unix socket + shared memory<br/>(zero-copy tensors)"| GPU["C++ / Obj-C++ GPU daemon<br/>(CoreML · MLX · Metal 4)"]
```

| Boundary | Transport / ABI | Rationale |
| :--- | :--- | :--- |
| Entry ↔ Gateway ↔ Services | Loopback HTTP (`127.0.0.1`) | Preserves existing security boundaries and allows independent restarts/upgrades |
| Scheduler ↔ PDF sandbox | `stdin`/`stdout` JSON lines + raw RGB bytes | Strictly isolates untrusted files under `sandbox_init`, `phys_footprint`, and timeout limits |
| Workers ↔ GPU daemon | Unix socket control + shared memory tensors | Avoids >100 ms socket copies for 38 MB float pages; enables millisecond zero-copy transfers |
| Python ↔ single hot loop | `nanobind` (C++) / `PyO3` (Rust) | Extract only functions verified >5% of total runtime by profiling |

## Phased refactoring roadmap

| Phase | Status | Scope | Trigger / Exit criteria |
| :--- | :--- | :--- | :--- |
| **Phase 1** | Done (PR #64) | GPU-first M5 Max 48 GB defaults (`coreml.enabled: true`, SikaDeer-Flash MPS BF16, `full × 2`, `_PdfCache`, parallel `kv`) | `scripts/test.sh` green + server `bench.py` and `footprint` baseline |
| **Phase 2** | In progress (`feat/native-pdf-sandbox`) | Native `lib/aigw/pdfchild.swift` (86.3 KB); next step binds bundled `libpdfium.dylib` and fixes M5 Max 18-core (`6 Super + 12 Performance`) `performance_cores()` detection | Native cold-start speed + PDFium ~15 ms/page rendering and exact pixel parity |
| **Phase 3** | Metric-driven | Move `SikaDeer-OCR 1.22B` to **MLX** (or unified `C++/Obj-C++` GPU daemon); port `services/redact/` hot path to **Rust / PyO3**; extract any >5% prep hotspot to **C++ / nanobind** | Start when `kv` latency, `hybrid-ocr` throughput, or 50 MP `redact` time becomes the measured bottleneck |
| **Phase 4** | Scale-driven | Replace LiteLLM gateway and `worker.py` / `/v1/documents` scheduler with **Go** | Start when concurrency exceeds >200 RPS, LiteLLM supply-chain removal is required, or idle memory must drop sharply |

## CD and operational rules on Mac Studio M5 Max 48 GB

- **Zero-container native stack**: Linux VMs on macOS cannot access Metal, CoreML, or Apple Vision, so every native component deploys via Homebrew, `launchd` (LaunchAgent), and Keychain.
- **Pre-installed toolchain first**: `/usr/bin/swift` and `/usr/bin/clang` ship with Command Line Tools; `scripts/setup.sh` builds `lib/aigw/pdfchild-native` automatically and falls back cleanly to `pdfchild.py` if compilation is skipped or fails, preserving `scripts/update.sh` rollback safety.
- **Add Rust/Go only when triggered**: Keep the server lean until Phase 3/4 begins, or publish prebuilt `arm64` binaries from CI so `scripts/update.sh` remains fast and predictable.
- **Reversible switches everywhere**: Every native accelerator must expose an override env var or automatic fallback to the verified baseline path.
