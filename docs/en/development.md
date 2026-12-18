# Development

**English** · [繁體中文](../zh-TW/development.md)

For people changing this project. The component-to-file map is in [Architecture](architecture.md#components). Work on a development machine; the server only runs `scripts/update.sh`.

## Run in the foreground

After setting up with [Getting started](getting-started.md), use one terminal tab each:

```bash
scripts/run-worker.sh
```

```bash
scripts/run-gateway.sh
```

Restart the worker after changing Python code. To test recognition alone, skip the gateway:

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --group client python client.py apple-vision samples/hello.png
```

## Test concurrency without the real weights

The SikaDeer-OCR repository has a tool that builds a tiny model with random weights. It has the real structure and produces gibberish, which is enough to exercise queueing, 429 and process recovery. From the project folder:

```bash
git clone https://github.com/OpenFormosa/sikadeer-ocr /tmp/sikadeer-src
```

```bash
git -C /tmp/sikadeer-src checkout efee55f0efcf879573e4a2f77547783ec98de104
```

```bash
uv run python /tmp/sikadeer-src/tests/make_tiny_release.py /tmp/sikadeer-tiny
```

```bash
SIKADEER_MODEL_DIR=/tmp/sikadeer-tiny OCR_WORKERS=3 OCR_QUEUE=2 scripts/run-worker.sh
```

More than 5 simultaneous `sikadeer-ocr` requests should produce 429s. Kill one model process with `kill -9`: the next request gets 503 and the one after that succeeds. Values in `settings.env` override the ones on the command line.

## What to check after a change

There is no automated test suite. Check by hand according to what changed:

| Changed | Check |
| :--- | :--- |
| `worker.py`, `engine.py` | One image through each model; for concurrency changes also the section above |
| Reading order, box merging, cropping | Re-measure the [evaluation](evaluation.md) numbers on images with known answers |
| `litellm_config.yaml`, `gateway/` | `scripts/run-gateway.sh` starts, a virtual key works, `/ui` signs in |
| `scripts/` | `bash -n` for syntax, then run the script |

## Upgrade LiteLLM

1.82.7, 1.82.8 and 1.107.0 are [malicious releases](https://github.com/advisories/GHSA-92x9-889m-jgmw). Read the [security advisories](https://github.com/BerriAI/litellm/security/advisories) (checked 2026-12), change the version in `gateway/pyproject.toml`, then relock:

```bash
uv lock --project gateway
```

```bash
scripts/backup.sh && scripts/setup.sh
```

`setup.sh` rejects versions that ship without the Admin UI. Database migrations run when the gateway starts; once it starts cleanly, commit and push.

## Upgrade SikaDeer-OCR

The library version is `rev` in `pyproject.toml`; the weights version is `--revision` in the [download command](deploy-server.md#6-download-the-sikadeer-ocr-weights). They are pinned separately. `barbet/` in the weights repository contains code that runs on load, so read the diff before changing it. Then relock:

```bash
uv lock
```

Re-measure the [evaluation](evaluation.md) after changing versions.

## Add a recognition engine

1. Add its name to `MODELS` in `worker.py`, write the function and route to it in `chat_completions`.
2. Return a dict with at least `text`. Send GPU work through `infer()` so it shares the queue.
3. Add an entry to `model_list` in `litellm_config.yaml`.
4. Update the [API reference](api.md) and [Choosing a model](models.md).

## Ship to the server

Commit and push to `main`, then run `scripts/update.sh` on the server. Change documentation in the same commit as the code it describes.

The index is `README.md` and `README.zh-TW.md`. Documents exist in `docs/en/` and `docs/zh-TW/`; change both. Architecture images are drawn from the `.yml` files in `docs/assets/`; edit the spec and redraw.
