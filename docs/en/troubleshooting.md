# Troubleshooting

**English** · [繁體中文](../zh-TW/troubleshooting.md)

Start from what you see. Messages from the scripts and the worker are in Traditional Chinese and are quoted as they appear. Logs are in `~/Library/Logs/macos-ocr-gateway/`: `worker.log`, `gateway.log`, `backup.log`.

## Install and start

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `錯誤：PostgreSQL 沒有在埠 5432 回應` (no reply on the port) | Not running, or on another port | `brew services start postgresql@18`; for another port set `PGPORT` in `settings.env` |
| `錯誤：launchd 服務讀不到 Documents、Desktop、Downloads` (launchd cannot read these) | macOS privacy protection | Move the project, for example to `~/macos-ocr-gateway`, and run `scripts/setup.sh` again |
| `service.sh install` prints `Bootstrap failed` | The account is not logged in to the desktop | Log in through Screen Sharing and run it again |
| `User interaction is not allowed` | The Keychain is locked in SSH | `security unlock-keychain` |
| `資料庫 litellm 已存在但 Keychain 沒有 LITELLM_SALT_KEY` (database exists, salt key missing) | Different account, or the item was deleted | Put the original value back as in [Move to another machine](operations.md#move-to-another-machine) |
| The gateway keeps restarting | It cannot reach the database at start | Start PostgreSQL; launchd retries |
| `/ui` returns 404 | A LiteLLM version without the Admin UI | Run `scripts/setup.sh` again with the locked versions |
| Services are gone after a reboot | Nobody has logged in | See [Server deployment](deploy-server.md#2-decide-how-to-recover-after-a-reboot) |

## Status codes

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| 400 `image_url 只接受 data:...` (data URIs only) | A URL was sent | Send a base64 data URI |
| 400 `影像無法解碼` (cannot decode image) | Unsupported format such as HEIC, or a broken file | `sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |
| 401 | Wrong or expired key | Check the virtual key in the Admin UI |
| 403 `not available for this API key` | The key may not use that model, or `model` is misspelled | Change the key's model list; the names are `apple-vision`, `sikadeer-ocr`, `hybrid-ocr` |
| 400 `Invalid model name passed in` | Misspelled `model` when calling with the master key | Fix the name |
| 429 `OCR 佇列已滿` (queue full) | More load than it can handle | Back off and retry, or lower concurrency; if it persists see [Tune concurrency](operations.md#tune-concurrency) |
| 503 `找不到模型資料夾` (model folder not found) | Weights not downloaded | [Download the weights](deploy-server.md#6-download-the-sikadeer-ocr-weights) and restart |
| 503 `模型程序異常結束` (a model process exited) | Usually out of memory | Lower `OCR_WORKERS` and retry |
| Every request is 503 and so is `/health/readiness` | The database is down | Start PostgreSQL; it recovers within seconds |

## Recognition results

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| Handwriting is read badly | `apple-vision` was used | Use `sikadeer-ocr` or `hybrid-ocr` |
| `hybrid-ocr` misses some text | Vision did not box it | Compare with `sikadeer-ocr` |
| `sikadeer-ocr` makes many errors on small text of a full page | Long edge resized to 1280 px | Use `hybrid-ocr`, or cut the page into tiles |
| Full-width punctuation becomes half-width | Model behaviour | Apply NFKC normalization before comparing |
| Simplified or variant characters appear | Apple Vision behaviour | Use one of the SikaDeer models |
| `finish_reason` is `length` | The model output repeated or ran too long | Review that page by hand |

## Updates

| Symptom | Cause | Fix |
| :--- | :--- | :--- |
| `錯誤：工作目錄有本機變更` (local changes) | A tracked file was edited on the server | Look with `git status`; move machine settings to `settings.env`, commit other changes from a development machine |
| `錯誤：遠端歷史與本機分岔` (histories diverged) | Local commits, or rewritten remote history | Resolve by hand |
| `套用失敗，退回` (apply failed, rolling back) | The new version does not start | Read the logs, fix and push, then update again |
