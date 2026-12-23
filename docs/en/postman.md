# Call the API from Postman

**English** · [繁體中文](../zh-TW/postman.md)

For anyone trying this API in Postman: which files to import, how to set them up, and how to upload an image and read the result. You need the gateway's address and a key. Every field is defined in the [API reference](api.md). The names and descriptions inside the collection are in Chinese; this page gives them with a translation.

## Which files to import

The collection always, and one environment, depending on where you work:

| File | Contents | Import it |
| :--- | :--- | :--- |
| [`macos-ai-gateway.postman_collection.json`](../postman/macos-ai-gateway.postman_collection.json) | Every request, with explanations, checks and example answers | Always |
| [`server.postman_environment.json`](../postman/server.postman_environment.json) | Fields for the address and the key, with an example address | To connect from another machine |
| [`local.postman_environment.json`](../postman/local.postman_environment.json) | The same, with `127.0.0.1` as the address | When Postman runs on the server itself |

An environment alone brings no requests.

## Set up

1. In Postman click **Use resources or import** (v11: **Import** in the sidebar), then **Import**, and drop in the collection and one environment. Without a copy of the repository, paste these two addresses instead, one at a time:

   ```text
   https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/docs/postman/macos-ai-gateway.postman_collection.json
   https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/docs/postman/server.postman_environment.json
   ```

2. Select the imported environment at the top right.
3. Open that environment and fill in two values:

   | Variable | Value |
   | :--- | :--- |
   | `gateway` | The gateway's address, without `/v1`. Leave it as it is with `local` |
   | `api_key` | Your key. If you have none, ask the administrator for one, see [Address and key](api.md#address-and-key) |

   Do not click **Share**, which syncs the value to Postman's cloud. To keep it encrypted, click **Secure** and choose the Local Vault. The VS Code extension has two columns: use Current value, not Initial value.

4. Send the two requests of folder 0 (確認連線, check the connection). When both answer 200, the address and the key are right.

Importing a newer collection later leaves the address and the key in the environment alone.

## Upload an image

1. In folder 1 (OCR), open 直接選檔上傳 (upload a file).
2. In **Body**, pick the file under `file`: an image, a PDF or a multi-page TIFF, up to 5 pages by default.
3. Click **Send**. The recognised text is in `pages[].lines`; each line has `text`, `bbox` (position), `confidence` and `review` (whether a person should check it).

To use another engine, change the value of `model`; [Choosing a model](ocr-models.md) compares them.

## Get the fields of a form

| You want | Request | What to change |
| :--- | :--- | :--- |
| Every field on the form | 上傳表單，取回所有欄位 (upload a form, all fields) | Pick the file |
| Certain fields, with your names and types | 上傳表單，照 JSON Schema 取回欄位 (upload a form, fields of a JSON Schema) | Pick the file, and change each `title` to the label on your form |

Then look in three places:

- **The Visualize tab**: a table of the fields.
- **`document_annotation`**: the result for programs. It is a JSON string, so parse it once more. The sample form gives:

  ```json
  {"name": "王小明", "phone": "0912-345-678", "address": "臺北市信義區松仁路100號7樓", "weight_kg": 230}
  ```

- **`warnings`**: fields that were not found, have the wrong type or are doubtful. No warning does not prove a value right; check text under a stamp by eye in particular.

How to write the schema, and its limits: [Fields of a form](api.md#fields-of-a-form).

## Check for missing stamps

1. In folder 1, open 上傳表單，檢查漏蓋章 (upload a form, missing stamps) and pick the file.
2. In `extra_body`, change the names in `stamp_fields` to the labels on your form.
3. Click **Send**. The **Visualize** tab lists each place as stamped, missing or not certain; for programs the same is in `stamp_checks`.

Red and blue stamps count, black ones do not: [rules and limits](api.md#missing-stamps).

## The other requests

| Folder | Use | Note |
| :--- | :--- | :--- |
| 2. OCR：Chat Completions | Read one image in the OpenAI-compatible format | Takes no PDF |
| 3. 文件 API (Documents API) | Read long documents | The key needs [access to the Documents API](documents-api.md#1-let-a-key-use-the-documents-api). Send the upload first; it fills in `document_id` |
| 4. 去識別化 (de-identification) | Paint out personal data | Have a person check pages that matter |
| 5. 錯誤 (errors) | See what error answers look like | These answer 4xx on purpose |
| 6. 直連服務 (direct calls) | Debugging | On the server itself only |

All sample data is invented.

## When it fails

| You see | Cause | What to do |
| :--- | :--- | :--- |
| Cannot connect to `127.0.0.1` | The `local` environment is selected, but Postman is not on the server | Select the `server` environment |
| `{{gateway}}` still in the address | No environment is selected, or the collection is incomplete | Select the environment at the top right |
| `ai.example.com` not found | `gateway` is still the example | Change it to your address |
| 401 | The key is missing or wrong | Check `api_key` in the selected environment |
| 403 | The key may not use this model or the Documents API | Use another model, or ask the administrator to change the key |
| 404 | `gateway` ends in `/v1`, or the path is not public | Remove `/v1` |
| 400, `document_annotation_format is not supported` | The server is older than the collection | Ask the administrator to [update the server](operations.md#update) |
| The file is not found | `file` is still the sample path | Pick the file again in **Body** |

Other status codes: [errors in the API reference](api.md#errors).
