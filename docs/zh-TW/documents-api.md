# 文件 API：整份 PDF 的非同步辨識

[English](../en/documents-api.md) · **繁體中文**

給要送整份 PDF 或多張影像的呼叫端。上傳後立刻拿到工作 ID，伺服器在背景拆頁併發辨識，你查進度、取結果、刪除。單張影像或 5 頁內的文件用 [`/v1/ocr`](api.md#ocr-端點) 即可，那裡的頁碼從 0 起算，這裡從 1。前提：服務已依[伺服器部署](deploy-server.md)裝好，OCR 權重已下載。欄位級的完整定義見 [OpenAPI 規格](../openapi/documents.yaml)。

位址與其他端點相同：本機是 `http://127.0.0.1:4000`，其他機器用[對外公開](deploy-server.md#10-讓其他機器連入)的 `https://` 位址。

| 方法與路徑 | 作用 |
| :--- | :--- |
| `POST /v1/documents` | 上傳，回 `202` 與工作 ID |
| `GET /v1/documents/{id}` | 進度與各頁狀態 |
| `GET /v1/documents/{id}/events` | 以 SSE 推送進度 |
| `GET /v1/documents/{id}/result` | 取結果，`format=json`、`text`、`markdown` 或 `document.v1` |
| `DELETE /v1/documents/{id}` | 取消並刪除檔案與結果，回傳刪除紀錄 |
| `GET /v1/documents/{id}/deletion-record` | 不在了的文件的[簽章刪除紀錄](#刪除紀錄) |

## 從頭跑一次

用 repo 附的 `samples/hello.png` 走完上傳到刪除。前提：照[快速上手](getting-started.md)建好環境；指令都在 repo 根目錄執行。

**1. 啟動服務**，兩個終端機各跑一個：

```bash
services/ocr/run.sh
```

```bash
gateway/run.sh
```

**2. 開第三個終端機，建一把金鑰**（要做什麼見[下一節](#1-讓金鑰可以用文件-api)），把印出的值放進環境變數。以下指令都在同一個終端機執行：

```bash
scripts/documents-key.sh new my-app alice
```

```bash
export OCR_API_KEY=sk-換成剛印出的金鑰
```

**3. 上傳**，記下工作 ID：

```bash
ID=$(curl -sS http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -F file=@samples/hello.png -F model=pp-ocr | plutil -extract id raw -o - -) && echo "$ID"
```

**4. 等到做完**。印出 `completed` 或 `failed` 就停；印出別的或出錯，多半是金鑰或服務的問題，見[錯誤](#錯誤)：

```bash
while :; do
  STATUS=$(curl -sS http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY" | plutil -extract status raw -o - -)
  echo "$STATUS"
  case "$STATUS" in queued | processing) sleep 2 ;; *) break ;; esac
done
```

**5. 取結果**：

```bash
curl -sS "http://127.0.0.1:4000/v1/documents/$ID/result?format=text" -H "Authorization: Bearer $OCR_API_KEY"
```

`format=json`（不加 `format` 時的預設）的形狀如下，內容是示意、只列部分欄位：

```json
{"id": "doc_…", "object": "document.result", "status": "completed", "model": "pp-ocr", "task": "text",
 "error": null, "pages": [{"page": 1, "status": "completed", "text": "Delivery note No.2026-1219\n…"}], "review": []}
```

**6. 刪除**。不刪的話，結果在 24 小時後自動刪除：

```bash
curl -sS -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

## 1. 讓金鑰可以用文件 API

一般的虛擬金鑰不能用文件 API，要在金鑰的 `allowed_routes` 列出文件路徑。在伺服器上建一把新的（金鑰只印一次）：

```bash
scripts/documents-key.sh new my-app alice
```

或為既有金鑰加上權限（執行後貼上金鑰，輸入不顯示）：

```bash
scripts/documents-key.sh grant
```

- 腳本設定的清單是 `llm_api_routes`、`info_routes`、`/v1/documents`、`/v1/documents/*`。自己用 `/key/generate` 建金鑰時給同樣的值。
- 原本沒有路由清單的金鑰，授權後會**只能**用清單內的路徑。
- 主金鑰一律可用。
- 工作歸屬於金鑰的 `user_id`：同一使用者的金鑰互相看得到，沒有使用者的金鑰只看得到自己的工作。別人的工作回 `404`。
- 金鑰可用的模型限制照樣生效。

## 2. 上傳

```bash
curl -s http://127.0.0.1:4000/v1/documents -H "Authorization: Bearer $OCR_API_KEY" -H "Idempotency-Key: $(uuidgen)" -F file=@scan.pdf -F model=hybrid-ocr
```

| 欄位 | 值 | 預設 |
| :--- | :--- | :--- |
| `file` | PDF（不可加密碼）、PNG、JPEG、TIFF（可多頁）、WebP、BMP | 必填 |
| `model` | `hybrid-ocr`、`pp-ocr`、`sikadeer-ocr`、`apple-vision`、`auto-ocr`（[怎麼選](ocr-models.md)） | `hybrid-ocr` |
| `task` | `text`、`markdown`、`json`、`kv`；`apple-vision` 與 `auto-ocr` 只有 `text`，`pp-ocr` 不做 `kv`。`markdown`、`json` 在 `pp-ocr` 與 `hybrid-ocr` 是版面與表格模型組合辨識出的行 | `text` |
| `dpi` | PDF 頁面渲染解析度，72 到 300 | 200 |
| `pages` | 只讀這些頁，例如 `1-3,5`；頁碼維持原檔的。超出檔案頁數時工作 `failed` | 全部 |

回應是 `202`，`Location` 標頭指向工作，`Retry-After` 是多久後再問，內容是工作狀態：

```json
{"id": "doc_5785a2f700069d093cfe87c0", "object": "document", "status": "queued", "model": "hybrid-ocr",
 "task": "text", "filename": "scan.pdf", "bytes": 202394, "pages": {"total": null, "completed": 0, "failed": 0},
 "page_status": [], "review_lines": 0, "error": null, "created_at": 1797652000, "updated_at": 1797652000,
 "expires_at": 1797738400}
```

**重送不重做**：帶 `Idempotency-Key`（最長 255 字元）時，同一個鍵配同一份檔案與欄位會回原來那個工作，標頭多 `Idempotent-Replayed: true`；配不同內容回 `422`。鍵只在工作存在期間有效，各呼叫者互不影響。

## 3. 看進度

```bash
curl -sN http://127.0.0.1:4000/v1/documents/$ID/events -H "Authorization: Bearer $OCR_API_KEY"
```

| 事件 | 內容 |
| :--- | :--- |
| `page` | 一頁完成或失敗：`page`、`status`、`review_lines`、`error` |
| `progress` | 整體狀態與頁數有變化 |
| `done` | 最終的工作狀態，串流隨即結束 |
| `deleted` | 工作被刪除或到期 |

斷線後直接重連，已完成的頁會先重播一次。沒有事件時每 15 秒送一行 `: keepalive`。

也可以輪詢 `GET /v1/documents/{id}`。工作還沒結束時回應帶 `Retry-After`（秒，目前是 2），照它的間隔再問；結束後不帶。這個標頭經閘道原樣到達（以本專案鎖定的 LiteLLM 1.113.7 接替身服務實測，2026-12）。工作狀態是 `queued`、`processing`、`completed`、`failed`；任一頁失敗整份就是 `failed`，其他頁的結果仍可取。金鑰有 RPM 上限時，輪詢會計入並回 `429`，用 SSE 只算一次。

## 4. 取結果

```bash
curl -s "http://127.0.0.1:4000/v1/documents/$ID/result?format=markdown" -H "Authorization: Bearer $OCR_API_KEY"
```

| `format` | 內容 |
| :--- | :--- |
| `json`（預設） | `status`、`error`、逐頁結果 `pages[]`、待覆核清單 `review[]` |
| `text` | 純文字，頁與頁之間是換頁字元 `\f`；失敗的頁留空 |
| `markdown` | 每頁一節，附待覆核與失敗註記 |
| `document.v1` | [通用文件格式](document-format.md)，和 `/v1/ocr` 同一結構 |

工作還沒結束回 `409`；整份讀不了（檔案損壞、超過頁數）也回 `409` 並附原因。

`pages[]` 的每一項有 `page`、`status`、`error`、`text`、`width`、`height`，其餘欄位與 [Chat Completions 的回應](api.md#response_format-為-json_object-時)相同，另有：

| 欄位 | 意義 |
| :--- | :--- |
| `decoder` | `hybrid-ocr` 的爭議行怎麼處理：`used`（送了解碼器）、`not-needed`、`off`（設定關閉）、`absent`（沒有完整版權重） |
| `parse_status` | 結構化 `task` 的解析結果，`repaired` 表示拿掉了不完整的欄位，`invalid` 表示 `text` 不是合法結構 |
| `review` | 這一頁要人工看的處數 |

[`model_versions`](api.md#模型版本) 逐頁記：讀到一半時服務更新過的文件，各頁的版本可能不同。沒讀成的頁沒有這個欄位。

### 待覆核

`review[]` 列出每一處要人看的地方，不確定的字寫成 `⟦甲|乙⟧`；[被印章壓到](ocr-models.md#印章壓到的字)、被另一張紙蓋住或[金額日期對不上](document-format.md#核對的警告)的行整行列入，不一定有標記：

```json
{"page": 2, "line": 7, "text": "無機⟦懂泥|護藻⟧", "bbox": [458, 414, 790, 504]}
```

`sikadeer-ocr` 與 `kv` 沒有行框，`bbox` 是 `null`；讀取沒有正常結束的頁列一筆 `line: 0`。**清單是空的不代表全對**：[實測](ocr-evaluation.md)有自信但讀錯的情況很少，但重要欄位仍要抽驗。

## 5. 刪除

```bash
curl -s -X DELETE http://127.0.0.1:4000/v1/documents/$ID -H "Authorization: Bearer $OCR_API_KEY"
```

進行中的工作會停下，原始檔與結果一併刪除。`"deleted": true` 表示檔案已經不在資料夾裡，`record` 是這次刪除的簽章紀錄。

磁碟拒絕刪檔時回 `500`：結果已刪除、工作也查不到了，但原始檔還在。服務每分鐘再試一次；重送同一個 `DELETE`，回 `200` 或 `404` 就是刪掉了。紀錄要等檔案真的刪掉才有。

### 刪除紀錄

每份不在了的文件都留一筆紀錄，不論是呼叫端刪的還是到期刪的，保存 1825 天（`DOCUMENTS_RECORD_DAYS`）。刪掉之後隨時可以取：

```bash
curl -s http://127.0.0.1:4000/v1/documents/$ID/deletion-record -H "Authorization: Bearer $OCR_API_KEY" > record.json
```

```json
{"statement": "{\"bytes\":48213,…}", "signature": "-----BEGIN SSH SIGNATURE-----\n…", "key_id": "SHA256:…"}
```

`statement` 是被簽的原文，本身是 JSON：

| 欄位 | 內容 |
| :--- | :--- |
| `id` | 文件編號 |
| `sha256`、`bytes` | 原始檔的雜湊與大小；升級到有紀錄的版本之前收的文件，`sha256` 是 `null` |
| `reason` | `requested`（呼叫端要求）或 `expired`（到期） |
| `created_at`、`file_deleted_at`、`results_deleted_at` | Unix 時間：收件、原始檔已不在、結果刪除 |
| `covers`、`not_covered` | 這筆紀錄涵蓋與不涵蓋什麼 |

簽章內容不含檔名與呼叫者；伺服器在旁邊另存擁有者代號（金鑰的使用者 ID，沒有就是金鑰的雜湊），只用來讓送件的呼叫者才取得到。還沒刪的文件回 `409`。

**驗證**不需要連伺服器。公鑰 `record-key.pub` 要另外向管理員索取，不要從拿到紀錄的同一條管道拿。`jq` 是 macOS 15 起內建的：

```bash
jq -j .statement record.json > statement.json
```

```bash
jq -r .signature record.json > statement.sig
```

```bash
echo "documents $(cat record-key.pub)" > signers
```

```bash
ssh-keygen -Y verify -f signers -I documents -n deletion-record -s statement.sig < statement.json
```

看到 `Good "deletion-record" signature` 才算通過。

**它不是銷毀證明。** 簽章表示持有這台伺服器私鑰的人聲明過這段內容，而且之後沒被改過。它不能證明沒有備份、快照或人工複本，也不能證明 SSD 上的區塊已清除；時間是伺服器自己的時鐘。紀錄內容在刪除當下寫定，簽章是在取用時做的。

**管理員**用下面的指令取出公鑰交給呼叫端。私鑰 `record-key` 在同一個資料夾，服務第一次啟動時產生，不進 Time Machine；遺失時會產生新的一把，之後取的紀錄要用新公鑰驗。

```bash
cat "$HOME/Library/Application Support/macos-ai-gateway/documents/record-key.pub"
```

## 可執行的範例

| 檔案 | 需要 |
| :--- | :--- |
| [`services/ocr/examples/documents.py`](../../services/ocr/examples/documents.py) | Python 標準函式庫；含冪等鍵、SSE 重連、`429` 退避 |
| [`services/ocr/examples/documents.sh`](../../services/ocr/examples/documents.sh) | 只用 macOS 內建的 `curl` 與 `plutil` |

```bash
OCR_API_KEY=sk-... python3 services/ocr/examples/documents.py scan.pdf --format markdown
```

## 伺服器怎麼處理

- **排隊**：批次頁面等到有空的工作程序才進場，最多佔一個等待位置，不會把即時請求擠掉。完整版佇列滿時批次工作**等待**，不會跳過爭議行解碼。
- **公平**：多個呼叫者輪流，一份長文件不會擋住別人。
- **重試**：工作程序當掉、逾時或用太多記憶體，該頁再試 1 次；連續兩頁都這樣，就不再讀這份文件其餘的頁，已讀完的頁保留結果。其他未預期的錯誤最多試 3 次；檔案本身的問題不重試。
- **續跑**：服務重啟後接著做，已完成的頁不重讀。
- **保存**：原始檔在工作結束時刪除；結果保存 24 小時（自完成起算）後自動刪除，未完成超過時限也刪除。服務沒在跑時不會刪，下次啟動才補做。
- **紀錄**：刪除紀錄留在同一個資料庫，超過 `DOCUMENTS_RECORD_DAYS` 才清掉。
- **隱私**：檔案與結果只存在 OCR 服務自己的資料夾（[位置](configuration.md)），不寫進閘道資料庫與日誌。`scripts/backup.sh` 不備份它們，服務啟動時也把這個資料夾排除在 Time Machine 備份之外。上傳超過 1 MB 時，閘道與 OCR 服務在接收期間各有一份系統暫存檔。磁碟加密交給 FileVault。刪除是刪掉檔案，不是抹除 SSD 上的區塊。

## 限制

| 項目 | 預設 | 超過時 |
| :--- | :--- | :--- |
| 檔案大小 | 50 MB | `413` |
| 頁數 | 200 | 工作 `failed` |
| 每個呼叫者未完成的工作 | 10 | `429` 與 `Retry-After` |
| 全部未完成的工作 | 100 | `429` 與 `Retry-After` |

可調整，見[設定](configuration.md#settingsenv)。另外：

- 上傳（`POST`）不套用閘道的速率與預算限制，由上表的上限把關；查詢與刪除會套用 RPM 限制。
- 停用或撤銷的金鑰最多再有效 30 秒。
- 一台伺服器一份工作資料庫，不支援多台分攤。

## 錯誤

格式是 `{"error": {"message": "...", "type": "...", "code": "...", "retryable": false, "retry_after": null}}`，依 `code` 分支（[代碼表](document-format.md#錯誤)）。

| 狀態 | 意義 |
| :--- | :--- |
| 400 | 檔案是空的，或模型不支援該 `task` |
| 401 | 沒有金鑰、金鑰無效、停用或過期 |
| 403 | 金鑰沒有文件權限（見第 1 節），或不准用該模型 |
| 404 | 沒有這個工作（含別人的） |
| 409 | 還沒完成、整份讀不了，或還沒刪所以沒有紀錄 |
| 413 | 檔案太大 |
| 415 | 不是支援的格式 |
| 422 | 欄位值不合法，或 `Idempotency-Key` 配了不同的請求 |
| 429 | 未完成的工作太多，或超過金鑰的 RPM |
| 500 | 閘道連不到 OCR 服務；`DELETE` 時是原始檔還刪不掉 |
| 503 | 缺模型權重、閘道暫時無法確認金鑰，或紀錄暫時簽不了 |
