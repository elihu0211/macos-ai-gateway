# Compare where the OCR service does its work

**English** · [繁體中文](README.zh-TW.md)

Runs four setups on one Mac, beside the installed services, and writes one results file: peak memory of the whole service (`footprint`), pages per minute and p95 (`bench.py`), and accuracy on pages whose text is known.

| setup | code | CoreML |
| :-- | :-- | :-- |
| `cpu` | main | off |
| `main-gpu` | main | on, one set of sessions in every `fast` process, half as many of them |
| `port-gpu-det` | this branch | one inference process, detector and recogniser on the GPU |
| `port-cpu-det` | this branch | one inference process, recogniser on the GPU, detector on every worker's CPU |

Three more run when `--setups` names them: `cpu-x2` (twice as many `fast` processes, for a Mac with cores to spare), and `port-gpu-det-threads` and `port-cpu-det-threads` (a thread for each session in the inference process, `coreml.parallel`).

## Run it on the test host

1. On the development Mac, commit, then pack the code and the pages. `PAGES_DIR` holds `pages/` (with `gt.json`) and `pages80/` (with `truth.json`), which are generated, fictional paperwork and stay out of git.

   ```bash
   services/ocr/comparison/make_kit.sh PAGES_DIR ocr-compare-kit.tar
   ```

2. Copy `ocr-compare-kit.tar` to the host.
3. On the host:

   ```bash
   mkdir -p ~/ocr-compare && tar -xf ocr-compare-kit.tar -C ~/ocr-compare && bash ~/ocr-compare/start.sh
   ```

   The models are read from `~/macos-ai-gateway/models`; give another folder with `--models`.
4. Bring `~/ocr-compare/results.md` back. It holds numbers, the Mac's hardware, the names of busy programs and log lines of the test service; no text read from a page.

It needs `uv`, `git`, 15 GB of free disk and, the first time, the packages of `services/ocr/uv.lock` (from the network or uv's cache).

## What it touches

- A test service of its own on port 8911, loopback only. Port, documents folder, CoreML caches and logs are apart from the installed services. `settings.env` is only read, for the port of the installed OCR service, whose `/health` is watched.
- The installed models are read, not written. The full SikaDeer-OCR is not loaded.
- Everything it writes is under `~/ocr-compare`, except uv's cache, temporary files and what macOS itself caches for Core ML.
- **Guard:** when memory pressure is critical, less than 10% of the memory is free, or the test's processes take more than 60% of the memory, it kills the test service's process group and nothing else. It does not start a service with less than 30% free.

The installed services keep running, so they can slow down while the test loads the Mac, and their work spoils a timing.

## When to run it, and again

Timings count only on an idle Mac. Before each timed step it waits up to 10 minutes for a load average below 4, no other busy process and no request to the installed OCR service; otherwise it runs anyway and marks the step. Keep clear of the daily jobs (backup 03:30, update 04:30).

Run the same command again to redo only the steps that failed or were busy. `--fresh` starts over. `--phases memory` or `--setups cpu,port-gpu-det` runs a part. `Ctrl-C` stops it and its service. Over SSH, start it with `nohup` so that a lost connection does not end it:

```bash
nohup bash ~/ocr-compare/start.sh > ~/ocr-compare/run.log 2>&1 &
```

When `models/sikadeer-flash-ocr` exists, the `flash` phase loads Flash in the `dual` processes and reads every page with `hybrid-ocr`.

The `soak` phase then reads the pages over and over, for `--soak-minutes` (20) on every setup with CoreML, and shows whether the memory levels off.

Afterwards `rm -rf ~/ocr-compare` removes all of it.
