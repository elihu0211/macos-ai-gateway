# Getting started

**English** · [繁體中文](../zh-TW/getting-started.md)

Send your first request to the gateway on your own Apple Silicon Mac, using the OCR service and the sample image in this repository, and create an API key in the Admin UI. The example uses `apple-vision`; `setup.sh` downloads every model (about 2.7 GB for the OCR service, and about 4.9 GB for the two MLX repositories) and checks the hashes of the OCR service's ones. For an always-on machine, see [Server deployment](deploy-server.md).

You need [Homebrew](https://brew.sh/), a Hugging Face account and three terminal tabs.

## 1. Install the tools

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

## 2. Get the code and set it up

First [get access to the models](deploy-server.md#5-get-access-to-the-models): accept the terms of the two SikaDeer models and store a token in the Keychain.

```bash
git clone https://github.com/elihu0211/macos-ai-gateway.git ~/macos-ai-gateway
```

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

The script installs dependencies from the lockfiles, downloads the models and checks the hashes of the OCR service's ones, stores secrets in the Keychain, creates the `litellm` database and ends with `Done.`

## 3. Start the OCR service (first tab)

```bash
cd ~/macos-ai-gateway && services/ocr/run.sh
```

It is ready when you see `Uvicorn running on http://127.0.0.1:8001`.

## 4. Start the gateway (second tab)

```bash
cd ~/macos-ai-gateway && gateway/run.sh
```

The log lists the models in `gateway/config.yaml`: `apple-vision`, `pp-ocr`, `auto-ocr`, `sikadeer-ocr`, `hybrid-ocr`, `redact`, `paddleocr-vl` and `uzhi-ocr`. Check it from the third tab:

```bash
curl -s http://127.0.0.1:4000/health/readiness
```

The reply contains `"status":"healthy"` and `"db":"connected"`.

## 5. Sign in to the Admin UI

```bash
open http://127.0.0.1:4000/ui
```

The user is `admin`. Read the password with:

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

## 6. Create a virtual key

1. Choose **Virtual Keys** on the left, then **Create New Key**.
2. Set **Key Name** to `tutorial` and **Models** to `apple-vision`.
3. Copy the key that starts with `sk-`. It is shown only once.

## 7. Recognize the sample image (third tab)

The sample is [`samples/hello.png`](../../samples/hello.png):

![A delivery note](../../samples/hello.png)

```bash
cd ~/macos-ai-gateway && read -rs "OCR_API_KEY?Virtual key: " && export OCR_API_KEY && echo
```

Paste the key and press Enter (nothing is shown), then:

```bash
uv run --project services/ocr --group client python services/ocr/client.py apple-vision samples/hello.png
```

Expected output:

```text
Delivery note No.2026-1219
Weight 230 kg, checked
覆核完成
```

This key only allows `apple-vision`. Put `hybrid-ocr` in the command instead and you get a 403.

## 8. Look at the log

Open **Logs** in the Admin UI. You see the model, status and duration of the request, but neither the image nor the recognized text.

## 9. Stop

Press `Ctrl+C` in both service tabs. The database and keys are kept; next time start from step 3.

## Next

- Try your own images. Response format and coordinates are in the [API reference](api.md).
- For handwriting, change the model to `hybrid-ocr` ([which one](ocr-models.md)).
- To serve others: [Server deployment](deploy-server.md).
