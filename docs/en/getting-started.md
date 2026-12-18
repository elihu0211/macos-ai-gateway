# Getting started

**English** · [繁體中文](../zh-TW/getting-started.md)

Run your first recognition on your own Apple Silicon Mac with the sample image in this repository, and create an API key in the Admin UI. This uses `apple-vision` only, so there are no model weights to download. To run it as an always-on server, see [Server deployment](deploy-server.md).

You need [Homebrew](https://brew.sh/) and three terminal tabs. The scripts print their messages in Traditional Chinese; this page says what each one means.

## 1. Install the tools

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

## 2. Get the code and set it up

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

The last block of output starts with `完成。` (done). Along the way the script installs dependencies from the lockfiles, stores secrets in the Keychain and creates the `litellm` database.

## 3. Start the worker (first tab)

```bash
cd ~/macos-ocr-gateway && scripts/run-worker.sh
```

It is ready when you see `Uvicorn running on http://127.0.0.1:8001`.

## 4. Start the gateway (second tab)

```bash
cd ~/macos-ocr-gateway && scripts/run-gateway.sh
```

The log is one JSON object per line and lists `apple-vision`, `sikadeer-ocr` and `hybrid-ocr`. Check it from the third tab:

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

![Two lines of Traditional Chinese](../../samples/hello.png)

```bash
cd ~/macos-ocr-gateway && read -rs "OCR_API_KEY?Virtual key: " && export OCR_API_KEY && echo
```

Paste the key and press Enter (nothing is shown), then:

```bash
uv run --group client python client.py apple-vision samples/hello.png
```

Expected output:

```text
台北市信義區清運紀錄
重量230公斤 覆核完成
```

This key only allows `apple-vision`. Put `hybrid-ocr` in the command instead and you get a 403.

## 8. Look at the log

Open **Logs** in the Admin UI. You see the model, status and duration of the request, but neither the image nor the recognized text.

## 9. Stop

Press `Ctrl+C` in both service tabs. The database and keys are kept; next time start from step 3.

## Next

- Try your own images. Response format and coordinates are in the [API reference](api.md).
- For handwriting, [download the weights](deploy-server.md#6-download-the-sikadeer-ocr-weights), restart the worker, then use `sikadeer-ocr` or `hybrid-ocr` ([which one](models.md)).
- To serve others: [Server deployment](deploy-server.md).
