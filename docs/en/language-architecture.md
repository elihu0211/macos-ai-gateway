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
| **Swift / Obj-C** | • Native PDF sandbox: `lib/aigw/pdfchild.swift` (bound to `libpdfium.dylib`)<br>• Native document recognition: `services/ocr/src/pipeline/vision_docs.swift` (macOS 26+ `RecognizeDocumentsRequest` for paragraphs, lists, tables, and barcodes)<br>• Apple framework bridges: `Vision`, `PDFKit`, `ImageIO`, `Accelerate (vImage)`, `CoreImage` | `/usr/bin/swift` is **pre-installed on macOS** (zero extra deps; compiles to ~95–107 KB each); direct access to `sandbox_init`, Accelerate NEON SIMD, and native Apple Silicon hardware decoders. | Cross-platform Linux core logic or trainable ML pipelines. |
| **C++ / Obj-C++** | • Unified GPU daemon: `services/ocr/src/pipeline/inference.py` (long-term `CoreML` + `Metal 4` + `MLX C++`)<br>• Profiled image hot loops: `stamps.py`, `sheets.py`, `notes.py` (`nanobind`) | Direct access to **Metal 4 / CoreML / MLX C++ / ONNX Runtime C++**, `IOSurface` / `CVPixelBuffer` zero-copy on 48 GB unified memory, precise memory pooling, and dynamic batching across M5 Max's per-core GPU Neural Accelerators. | Long-tail business rules, HTTP routing, config management, and rapidly tuned arbitration heuristics. |
| **Python** | • Offline R&D & regression: `trainer_ctc.py`, `evaluate.py`, `bench.py`<br>• **Pluggable preprocess pipeline**: `services/ocr/src/pipeline/preprocess/` (`PageContext`, `Stage` protocol, `registry.py`, presets, one file per stage — any hotspot swaps cleanly to C++ `nanobind` / Swift)<br>• Long-tail arbitration: `services/ocr/src/pipeline/` | Source of truth for all SOTA document models (PP-OCRv6, SikaDeer, layout/table); unmatched speed for visual debugging, data curation, fine-tuning, and CER regression tests. | High-concurrency public gateways, untrusted PDF parsing, and unified GPU scheduling hot paths. |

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
| **Phase 1** | Done (PR #64) | GPU-first M5 Max 48 GB defaults (`coreml.enabled: true`, SikaDeer-Flash MPS BF16, `full × 2`, `_PdfCache`, parallel `kv`) | M5 Max live: `pp-ocr` **466.1 pages/min**, `hybrid-ocr` **196.4 pages/min** (`0.58 s` p50), `kv` **1.76 s / 49.1 forms/min**, `phys_footprint` **22.19 GB / 0 swap** |
| **Phase 2** | Done (PR #65 + #66) | Native `lib/aigw/pdfchild.swift` bound to bundled `libpdfium.dylib` (`dlopen` before `sandbox_init`, `PDFKit` fallback); verified `performance_cores()` returns **18** on M5 Max (`6 Super + 12 Performance`) | 10-page 200 DPI PDF cold `68.2 → 25.5 ms/p` (2.67×), reused `16.6 → 9.3 ms/p` (1.79×), `max pixel diff = 0` |
| **Phase 3** | Profiled (no blind C++ rewrite) | **M5 Max 48 GB (`6a6fe16`) profiling**: all 15 pure-Python prep and arbitration modules take only **48.6–59.8 ms (1.5%–3.2%)** (`regions` on `sheet_note`: `79.9 ms`, 3.7%), and `services/redact/` completes a 28-redaction A4 page in **550.4 ms** end-to-end — confirming a wholesale C++ rewrite is not warranted. The real waste was redundant full-page `det` calls (PR #67 switches red-stamp re-detection to a local ROI: **1,080.7 → 190.4 ms, 5.67×**). `SikaDeer-OCR 1.22B`'s custom Barbet `mixer` Mamba2+Attention layers are not a drop-in HF model for MLX, while PyTorch MPS BF16 uses `3.51 GB`/worker with ~25.8 GB free headroom, so scaling `OCR_FULL_WORKERS` is simpler | Extract a function to `C++ / nanobind` or `Rust / PyO3` only when profiling shows a non-model hotspot >5% |
| **Phase 4** | Scale-driven | Replace LiteLLM gateway and `worker.py` / `/v1/documents` scheduler with **Go** | Start when concurrency exceeds >200 RPS, LiteLLM supply-chain removal is required, or idle memory must drop sharply |

## CD and operational rules on Mac Studio M5 Max 48 GB

- **Zero-container native stack**: Linux VMs on macOS cannot access Metal, CoreML, or Apple Vision, so every native component deploys via Homebrew, `launchd` (LaunchAgent), and Keychain.
- **Pre-installed toolchain first**: `/usr/bin/swift` and `/usr/bin/clang` ship with Command Line Tools; `scripts/setup.sh` builds `lib/aigw/pdfchild-native` automatically and falls back cleanly to `pdfchild.py` if compilation is skipped or fails, preserving `scripts/update.sh` rollback safety.
- **Add Rust/Go only when triggered**: Keep the server lean until Phase 3/4 begins, or publish prebuilt `arm64` binaries from CI so `scripts/update.sh` remains fast and predictable.
- **Reversible switches everywhere**: Every native accelerator must expose an override env var or automatic fallback to the verified baseline path.
