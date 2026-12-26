# Development

**English** · [繁體中文](../zh-TW/development.md)

For people changing this project or adding a service. The component-to-file map is in [Architecture](architecture.md#components). Work on a development machine; the server only runs `scripts/update.sh`.

## Run in the foreground

After setting up with [Getting started](getting-started.md), use one terminal tab each:

```bash
services/ocr/run.sh
```

```bash
services/redact/run.sh
```

```bash
services/mlx-ocr/run.sh
```

```bash
gateway/run.sh
```

Restart the service after changing Python code. To test recognition alone, skip the gateway:

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/client.py apple-vision samples/hello.png
```

The same for de-identification, which needs only the OCR and redact services:

```bash
OCR_API_KEY=unused OCR_URL=http://127.0.0.1:8002 python3 services/redact/examples/redact.py samples/hello.png /tmp/redacted.png
```

## Test concurrency without the real weights

First the queueing tests (standard library only):

```bash
python3 -m unittest discover -s tests
```

The tests of the documents API run the real HTTP service with a stand-in reader and gateway; no weights are needed:

```bash
uv run --project services/ocr python -m unittest discover -s services/ocr/tests
```

After changing a field or path of `/v1/documents` or `/v1/ocr`, regenerate the OpenAPI files, or the tests above fail. Change the [Postman collection](../postman/) too: `tests/test_postman.py` checks that every operation has a request:

```bash
uv run --project services/ocr python services/ocr/export_openapi.py
```

The SikaDeer-OCR repository has a tool that builds a tiny model with random weights. It has the real structure and produces gibberish, which is enough to exercise queueing, 429 and process recovery. From the project folder:

```bash
git clone https://github.com/OpenFormosa/sikadeer-ocr /tmp/sikadeer-src
```

```bash
git -C /tmp/sikadeer-src checkout efee55f0efcf879573e4a2f77547783ec98de104
```

```bash
uv run --project services/ocr python /tmp/sikadeer-src/tests/make_tiny_release.py /tmp/sikadeer-tiny
```

```bash
SIKADEER_FULL_MODEL_DIR=/tmp/sikadeer-tiny OCR_QUEUE_FULL=2 services/ocr/run.sh
```

More than 3 simultaneous `sikadeer-ocr` requests should produce 429s. The `full` process logs its PID in its `SikaDeer-OCR loaded` line: kill it with `kill -9` while it is idle and it is replaced without a request failing; kill it mid-job and a `sikadeer-ocr` request gets 503 while `hybrid-ocr` still returns the dual read. Values in `settings.env` override the ones on the command line.

## What CI does

[`ci.yml`](../../.github/workflows/ci.yml) runs on GitHub-hosted runners. A **pull request runs only `lint`**, on Linux. A push to `main`, a weekly schedule (which catches changes in Homebrew, the runner image and the model host) and a manual run run all of it:

| Job | What it runs |
| :--- | :--- |
| `lint` | Every event: shellcheck, ruff (syntax and pyflakes), actionlint |
| `test` | Not on a pull request, on macOS: `scripts/test.sh`, the four `unittest` suites: queues, arbiter and the deploy script; the Documents API over HTTP; de-identification; MLX OCR |
| `install` | Not on a pull request, on macOS: the deployment steps on a clean Mac, launchd services, smoke tests, a signed test release deployed by the `update` job, chat and Documents calls with a virtual key, a backup, uninstall |
| `ci` | Succeeds only when the jobs that should have run did: all three, or `lint` alone on a pull request. This is the one `update.sh` reads, and it reads it on a `main` commit, where all three ran |

### Test on your own Mac

A macOS runner takes a long time to get and costs many times a Linux minute, so a pull request does not use one. A green pull request therefore means `lint` passed, not that the tests did. Before you push:

```bash
scripts/test.sh
```

It runs the four suites with the locked dependencies, then type-checks the Python of the whole repository (`scripts/typecheck.sh`, which can also run alone), the same script the `test` job runs. With the services up (`scripts/service.sh install`), `scripts/test.sh --live` also runs every service's smoke test through `scripts/healthcheck.sh`.

### Warnings in the editor, and checks before a commit

The checker is pyright. Its one set of settings is [`pyrightconfig.json`](../../pyrightconfig.json) at the root of the repository, which VS Code (Pylance) and `scripts/typecheck.sh` both read: strict for the de-identification service, the shared library and the client, standard for the OCR service, the MLX OCR service and for every test. Each service is an environment of its own that points at its own virtualenv's `site-packages`, so an editor with the repository open sees the packages the service sees, whichever interpreter it has selected. An underlined import means that virtualenv is not installed yet:

```bash
uv sync --project services/ocr --group client
uv sync --project services/redact
uv sync --project services/mlx-ocr
```

The stubs for packages that ship no types (pypdfium2) are in `services/redact/typings/`. PyObjC cannot be typed, so its modules are `Any`, and the `importlib.import_module` that loads them is the one place that says so. The outputs of ONNX Runtime are typed as arrays, lists, dicts or sparse tensors, so they go through `infer()` in `pipeline/detector.py`.

To run the checks of the `lint` job and the type check before every commit, and the tests before every push, install the hooks once:

```bash
uv tool install pre-commit && pre-commit install
```

[`.pre-commit-config.yaml`](../../.pre-commit-config.yaml) lists them. The tools and versions are the `lint` job's, and a test keeps the two the same. A commit that fails a hook is not made; `git commit --no-verify` skips them, and the `lint` job of the pull request is where the first three run again.

The `install` job needs a clean machine, so a change to the setup scripts, launchd, `gateway/config.yaml` or the files the job exercises is checked on demand, before the merge:

```bash
gh workflow run ci.yml --ref <your-branch>
```

The merge to `main` runs everything again, and the server deploys only a commit whose `ci` passed. Only the newest commit of `main` is run: the next merge cancels a run that has not ended, so a [release](operations.md#release-a-version) is made from the newest commit only.

When GitHub is short of macOS machines, a job that got none within 15 minutes is cancelled, whatever the code. [`rerun-ci.yml`](../../.github/workflows/rerun-ci.yml) runs those jobs again, up to 3 times. It does nothing when a job really failed, when someone cancelled it, or when the branch has a newer run. If all 3 get no machine, wait a while and run them again yourself:

```bash
gh run rerun <run-id> --failed
```

CI holds no secret, so it leaves out the two gated SikaDeer models and the MLX OCR weights with `SKIP_GATED_MODELS=1` (a switch for CI only): verify `hybrid-ocr`, `sikadeer-ocr`, `paddleocr-vl`, `uzhi-ocr` and `auto-ocr` (which may call `paddleocr-vl`) on your own machine. CodeQL also scans the code and the workflows, and Dependabot opens weekly pull requests for dependencies and Actions (a release has to be a week old).

The server runs no self-hosted runner: on a public repository a pull request could run arbitrary code on it ([GitHub's security guidance](https://docs.github.com/en/actions/reference/security/secure-use)). The server pulls instead.

## What to check after a change

The automated tests cover queueing, arbitration, the Documents API, de-identification, MLX OCR, and the deploy and service scripts. Check the rest by hand according to what changed:

| Changed | Check |
| :--- | :--- |
| Anything | `scripts/test.sh`, and with the services up `scripts/test.sh --live` |
| `lib/aigw/`, `pipeline/arbiter.py` | `python3 -m unittest discover -s tests` |
| `services/redact/` | `uv run --project services/redact python -m unittest discover -s services/redact/tests`, then `services/redact/smoke.py 8002` Changes to finding names: also `services/redact/evaluate_names.py` with the OCR service running |
| `services/mlx-ocr/` | `uv run --project services/mlx-ocr python -m unittest discover -s services/mlx-ocr/tests`, then `services/mlx-ocr/smoke.py 8004` with the service up |
| `documents/` | Both `unittest` sets above, then `services/ocr/examples/documents.py` through the gateway |
| `worker.py`, `jobs.py`, `src/`, `vision.py` | One image through each model (`smoke.py 8001` covers every one that has weights); for concurrency changes also the section above |
| Detection, cropping, arbitration thresholds, preprocessing | Run `src/evaluate.py` on images with known text and re-measure the [OCR evaluation](ocr-evaluation.md) |
| `gateway/`, `deploy/` | `gateway/run.sh` starts, a virtual key works, `/ui` signs in, and a call through Cloudflare Tunnel works; after a change to WireGuard, a call through that |
| `scripts/`, each service's `*.sh`, `gateway/run.sh` | `uvx --from shellcheck-py==0.11.0.1 shellcheck -S warning scripts/*.sh services/ocr/*.sh services/ocr/examples/*.sh services/redact/*.sh services/mlx-ocr/*.sh gateway/run.sh`, the `tests/` suite for `update.sh`, then run the script |

## Upgrade LiteLLM

1.82.7, 1.82.8 and 1.107.0 are [malicious releases](https://github.com/advisories/GHSA-92x9-889m-jgmw). Two critical advisories of 2026-12 also rule out these versions (checked 2026-12):

| Versions | Vulnerability |
| :--- | :--- |
| Below 1.108.33, 1.109.0–1.112.8, 1.113.0–1.113.6, 1.114.0 | [Any virtual key can read the gateway's credentials](https://github.com/BerriAI/litellm/security/advisories/GHSA-6g5v-v6mm-qqfv) |
| Below 1.108.21, 1.109.0–1.111.0 | [`proxy_admin` can be taken without any key](https://github.com/BerriAI/litellm/security/advisories/GHSA-pr9m-xfj5-j534) |

The list changes, so read the [security advisories](https://github.com/BerriAI/litellm/security/advisories) before picking a version. Change it in `gateway/pyproject.toml`, then relock:

```bash
uv lock --project gateway
```

```bash
scripts/backup.sh && scripts/setup.sh
```

`setup.sh` rejects versions that ship without the Admin UI. Database migrations run when the gateway starts; once it starts cleanly, commit and push.

## Upgrade the OCR models

The library versions are the two `rev` values in `services/ocr/pyproject.toml`; the revisions and hashes of the OCR service models are in `services/ocr/fetch.sh` (for the full model `full_rev` and the hash of its `SHA256SUMS`). `services/mlx-ocr/fetch.sh` downloads PaddleOCR-VL and Uzhi-OCR with no pinned revision and no hash check. `barbet/` in the full weights repository contains code that runs on load, so read the diff before changing it. Then relock:

```bash
uv lock --project services/ocr
```

Re-measure the [evaluation](ocr-evaluation.md) after changing versions.

## Add an OCR engine

An engine of the OCR service:

1. Add its name to `MODELS` in `services/ocr/worker.py`, write the function and route to it in `read_one`.
2. Return a dict with at least `text`. Run the work as a job in one of the pools, taking a place in its lane first.
3. Add an entry to `model_list` in `gateway/config.yaml`.
4. Update the [API reference](api.md) and [Choosing a model](ocr-models.md).

`paddleocr-vl` and `uzhi-ocr` live in `services/mlx-ocr/`: change that folder as in [Add a service](#add-a-service), and leave them out of the OCR service's `MODELS`.

## Add a service

A service is a folder under `services/`; the scripts find it by its `service.env`.

| File | Content |
| :--- | :--- |
| `service.env` | `PORT="$NAME_PORT"`, a setting of its own |
| `pyproject.toml`, `uv.lock` | Its own dependencies, so services cannot break each other |
| `run.sh` | Starts it on `127.0.0.1:$PORT`; copy `services/ocr/run.sh` |
| `worker.py` | `GET /health` (503 when it cannot work) and the OpenAI-compatible endpoints it serves |
| `smoke.py` | Takes the port, runs one real inference, exits non-zero on failure |

Use `Lane` and `WorkerPool` from `lib/aigw/queueing.py` for admission and worker processes. Then:

1. Add its settings to `config/defaults.env` (`NAME_PORT=8003`, a free loopback port), their types to a group in `lib/aigw/settings.py`, and both to the [configuration](configuration.md) page. The service reads them with `load()`.
2. Add its models to `gateway/config.yaml`, with an `api_base` that `gateway/run.sh` exports.
3. Run `scripts/setup.sh` and `scripts/service.sh install`.
4. If it serves a path other than chat completions (such as `/v1/embeddings`), add the path to `path` in `deploy/cloudflared.example.yml`, and to `~/.cloudflared/config.yml` on the server.

## Ship to the server

GitHub rejects a direct push to `main`: open a pull request and merge it once `ci` passes. Wait for `ci` to pass on `main` too, then run `scripts/update.sh` on the server; one with automatic updates waits for you to [release a version](operations.md#release-a-version). A `v*` tag cannot be moved or deleted once it is pushed. Change documentation in the same commit as the code it describes.

The index is `README.md` and `README.zh-TW.md`. Documents exist in `docs/en/` and `docs/zh-TW/`; change both. Architecture images are drawn from the `.yml` files in `docs/assets/`; edit the spec and redraw.
