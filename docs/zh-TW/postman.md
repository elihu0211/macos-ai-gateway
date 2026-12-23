# 用 Postman 呼叫

[English](../en/postman.md) · **繁體中文**

給要用 Postman 試這套 API 的人：匯入哪些檔案、怎麼設定，以及怎麼上傳一張圖並看懂結果。需要閘道的位址和一把金鑰；欄位的完整定義在 [API](api.md)。

## 匯入哪些檔案

集合一定要，環境檔依你在哪裡用選一份：

| 檔案 | 內容 | 什麼時候匯入 |
| :--- | :--- | :--- |
| [`macos-ai-gateway.postman_collection.json`](../postman/macos-ai-gateway.postman_collection.json) | 所有請求，附說明、檢查與範例回應 | 一定要 |
| [`server.postman_environment.json`](../postman/server.postman_environment.json) | 位址與金鑰的欄位，位址是範例 | 從其他機器連線 |
| [`local.postman_environment.json`](../postman/local.postman_environment.json) | 同上，位址是 `127.0.0.1` | Postman 就在伺服器上執行 |

只匯入環境檔不會有任何請求。

## 設定

1. 在 Postman 按 **Use resources or import**（v11 是側欄的 **Import**）→ **Import**，把集合與一份環境檔拖進去。沒有下載倉庫時，改貼這兩個網址，一次一個：

   ```text
   https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/docs/postman/macos-ai-gateway.postman_collection.json
   https://raw.githubusercontent.com/elihu0211/macos-ai-gateway/main/docs/postman/server.postman_environment.json
   ```

2. 在右上角的環境選單選用剛匯入的環境。
3. 打開這個環境，填兩個值：

   | 變數 | 填什麼 |
   | :--- | :--- |
   | `gateway` | 閘道的位址，不加 `/v1`。用 `local` 時不用改 |
   | `api_key` | 你的金鑰。還沒有就請管理員建立，見[連線與金鑰](api.md#連線與金鑰) |

   不要按 **Share**，按了會把值同步到 Postman 的雲端；想加密保存就按 **Secure** 放進 Local Vault。VS Code 擴充功能分成兩欄，填 Current value，不要填 Initial value。

4. 送「0. 確認連線」的兩個請求。兩個都是 200，位址和金鑰就都對了。

之後匯入新版的集合，不會動到環境裡的位址與金鑰。

## 上傳一張圖

1. 打開「1. OCR」的「直接選檔上傳」。
2. 在 **Body** 的 `file` 選檔：圖片、PDF 或多頁 TIFF，預設最多 5 頁。
3. 按 **Send**。辨識出的文字在 `pages[].lines`，每行有 `text`、`bbox`（位置）、`confidence`（信心值）與 `review`（要不要人工核對）。

要換引擎，改 `model` 的值；各引擎的差別見[模型怎麼選](ocr-models.md)。

## 取回表單欄位

| 你要 | 用哪個請求 | 要改什麼 |
| :--- | :--- | :--- |
| 表單上的每個欄位 | 上傳表單，取回所有欄位 | 只選檔 |
| 指定的欄位、名稱與型別 | 上傳表單，照 JSON Schema 取回欄位 | 選檔，並把 `title` 改成表單上的標籤 |

送出後看三個地方：

- **Visualize 分頁**：欄位對照表。
- **`document_annotation`**：給程式用的結果。它是 JSON 字串，要再解析一次。範例表單會得到：

  ```json
  {"name": "王小明", "phone": "0912-345-678", "address": "臺北市信義區松仁路100號7樓", "weight_kg": 230}
  ```

- **`warnings`**：找不到、型別不合或沒把握的欄位。沒有警告不代表一定正確，被印章蓋到的字尤其要人工核對。

Schema 的寫法與限制見[取回表單欄位](api.md#取回表單欄位)。

## 檢查漏蓋章

1. 在資料夾 1 打開「上傳表單，檢查漏蓋章」，選檔。
2. 把 `extra_body` 裡 `stamp_fields` 的名稱改成你的表單上的標籤。
3. 按 **Send**。**Visualize** 分頁列出每一欄是有章、沒有章還是無法確定；程式讀 `stamp_checks`。

只認紅章與藍章，見[規則與限制](api.md#檢查漏蓋章)。

## 其他請求

| 資料夾 | 用途 | 注意 |
| :--- | :--- | :--- |
| 2. OCR：Chat Completions | 用 OpenAI 相容的格式讀一張影像 | 不收 PDF |
| 3. 文件 API | 讀長文件 | 金鑰要有[文件 API 的權限](documents-api.md#1-讓金鑰可以用文件-api)。先送「1. 上傳」，`document_id` 會自動填入 |
| 4. 去識別化 | 把個資塗掉 | 重要的頁面要由人看過 |
| 5. 錯誤 | 看錯誤回應的樣子 | 本來就會得到 4xx |
| 6. 直連服務 | 除錯 | 只能在伺服器本機用 |

範例資料都是虛構的。

## 送不出去或結果不對

| 看到 | 原因 | 怎麼辦 |
| :--- | :--- | :--- |
| 連不到 `127.0.0.1` | 選到 `local` 環境，但 Postman 不在伺服器上 | 改選 `server` 環境 |
| 網址裡還有 `{{gateway}}` | 沒有選用環境或集合不完整 | 在右上角選用環境 |
| 找不到 `ai.example.com` | `gateway` 還是範例位址 | 改成你的位址 |
| 401 | 金鑰沒填或不對 | 檢查目前環境的 `api_key` |
| 403 | 這把金鑰不能用這個模型或文件 API | 換模型，或請管理員調整金鑰 |
| 404 | `gateway` 多加了 `/v1`，或該路徑沒有對外公開 | 去掉 `/v1` |
| 400，`document_annotation_format is not supported` | 伺服器版本比集合舊 | 請管理員[更新伺服器](operations.md#更新) |
| 找不到檔案 | `file` 還是範例路徑 | 在 **Body** 重新選檔 |

其他狀態碼見 [API 的錯誤說明](api.md#錯誤)。
