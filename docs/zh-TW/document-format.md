# 通用文件格式 `document.v1`

[English](../en/document-format.md) · **繁體中文**

給要決定或實作回應格式的人：OCR、整份文件與去識別化共用一個結果結構。**目前實作到哪裡：** 閘道的 `POST /v1/ocr`、文件 API 的 `format=document.v1`，以及直連去識別化服務的 `POST /v1/redact`，都回這個結構。`writing` 與偵測分數仍是提案。

## 目標

- 呼叫端只寫一次解析程式，單張影像、整份文件與去識別化都適用。
- 版面、座標、爭議與失敗是資料欄位，不用從字串裡剖析。
- 不破壞現有呼叫端：用新的路徑或 `format` 才拿到這個結構，原有端點的回應不變。

## 怎麼要求

| 端點 | 服務 | 狀態 |
| :--- | :--- | :--- |
| `POST /v1/ocr` | 閘道 `:4000`，要金鑰；用法見 [API](api.md#ocr-端點) | 已實作 |
| `POST /v1/ocr` | 直連 OCR 服務 `127.0.0.1:8001` | 已實作 |
| `POST /v1/ocr` | 直連 MLX OCR 服務 `127.0.0.1:8004`（`paddleocr-vl`、`uzhi-ocr`） | 已實作，但回應是 `{pages:[{index, markdown}], model, seconds}`，不是 `document.v1` |
| `POST /v1/redact` | 直連去識別化服務 `127.0.0.1:8002` | 已實作；經閘道用 [`redact` 模型](redact-api.md) |
| `GET /v1/documents/{id}/result?format=document.v1` | [文件 API](documents-api.md)，經閘道 | 已實作 |

經閘道的 `/v1/ocr` 收的是另一種寫法（`document`、`extra_body`、頁碼從 0 起算），回應多出 Mistral 格式的欄位，見 [API](api.md#ocr-端點)。

**直連服務**時，請求是一個 JSON 物件，檔案放 `file`（base64 data URI），其餘欄位和 [OCR](api.md#請求) 與[去識別化](redact-api.md#請求)的請求相同，都放在最外層；`task` 預設 `text`。未知模型回 404，格式錯誤回 422。

```json
{"file": "data:image/png;base64,…", "model": "pp-ocr", "task": "markdown"}
```

兩個端點也收 `multipart/form-data`：`file` 欄位直接選檔，其他欄位同上；`redact` 的 `entities` 與 `visual` 可以重複給，或用逗號分隔。

```bash
curl -s http://127.0.0.1:8001/v1/ocr -F file=@scan.pdf -F model=pp-ocr -F pages=1-3
curl -s http://127.0.0.1:8002/v1/redact -F file=@scan.png -F entities=tw_id,phone -F 'fill=#FFFFFF'
```

`/v1/ocr` 收圖片、PDF 與多頁 TIFF，一次最多讀 `OCR_SYNC_MAX_PAGES`（[5](configuration.md#settingsenv)）頁，每頁一筆 `pages[]`：

| 欄位 | 內容 |
| :--- | :--- |
| `pages` | 要讀哪幾頁，例如 `1-3,5`；不給是全部。回應的 `page` 是原檔頁碼，`source.page_count` 是原檔頁數 |
| `dpi` | PDF 渲染解析度，72 到 300，預設 200 |

超過頁數回 `413`：用 `pages` 分批，或整份交給[文件 API](documents-api.md)。PDF 與 TIFF 在請求期間有一份暫存檔，結束就刪。任何一頁讀不成，整個請求就回錯誤。

每種呼叫的範例都在 [Postman 集合](../postman/)。

回應本體就是下面的物件，欄位定義另有 [JSON Schema](../document.v1.schema.json)。`/v1/chat/completions` 的回應內容不變。

## 結構

```json
{
  "schema": "document.v1",
  "id": "doc_5785a2f700069d093cfe87c0",
  "status": "completed",
  "model": "hybrid-ocr",
  "source": {"media_type": "application/pdf", "sha256": "9f2c…", "page_count": 1},
  "pages": [{
    "page": 1, "status": "ok", "width": 1654, "height": 2339, "rotation": 0,
    "quality": {"score": 1.0, "defects": [], "text_height": 38.0, "blur": 0.0, "contrast": 0.82,
                "brightness": 0.97, "noise": 0.004, "cut_off": 0.0},
    "text": "清運重量 230 公斤",
    "markdown": "清運重量 230 公斤",
    "lines": [{
      "id": "p1-l1", "text": "清運重量 230 公斤", "confidence": 0.93, "status": "review", "review": true,
      "bbox": [37, 142, 544, 199],
      "polygon": [[37, 142], [544, 142], [544, 199], [37, 199]],
      "writing": null
    }],
    "blocks": [{"id": "p1-b1", "type": "text", "bbox": [37, 142, 544, 199], "line_ids": ["p1-l1"], "html": null}],
    "fields": [],
    "model_versions": {"pp_ocrv6_rec": "sha256:9c09abf0957f"},
    "error": null
  }],
  "review": [{
    "page": 1, "line_id": "p1-l1", "reason": "readers_disagree",
    "alternatives": [{"text": "230", "source": "pp_ocrv6"}, {"text": "280", "source": "sikadeer_flash"}]
  }],
  "redactions": [],
  "output": null,
  "warnings": []
}
```

### 最上層

| 欄位 | 內容 |
| :--- | :--- |
| `schema` | 固定 `document.v1` |
| `model` | 讀取的引擎，或 `redact` |
| `id` | 文件工作的 ID；`/v1/ocr` 與 `/v1/redact` 是 `null` |
| `status` | `completed` 或 `failed`。文件工作任一頁失敗是 `failed`，其他頁照常給；`/v1/ocr` 與 `/v1/redact` 直接回錯誤 |
| `source` | 原始檔的格式、SHA-256 與頁數 |
| `pages` | 逐頁結果 |
| `review` | 要人看的地方 |
| `redactions` | 塗掉的地方，見[去識別化](#去識別化) |
| `output` | 產生的檔案：`{media_type, data}`，`data` 是 data URI；只有去識別化有 |
| `warnings` | `{page, code}`，例如 `truncated`、`decoder_busy`，沒有作用的選項 `ignored_<選項>`，或[核對的警告](#核對的警告)。`annotation_…` 另有 `field` 與 `labels`，見[取回表單欄位](api.md#取回表單欄位)；`fields_unreadable` 表示 `task=kv` 的輸出無法解析 |
| `stamps`、`stamp_checks` | 要求 `stamp_fields` 時才有：找到的每個紅章與藍章（顏色在 `color`），與每個欄位有沒有章，見[檢查漏蓋章](api.md#檢查漏蓋章)。要人看的項目在該筆標 `review`，不會重複列在最上層的 `review` |

### 頁

| 欄位 | 內容 |
| :--- | :--- |
| `page`、`status`、`error` | 頁碼（從 1 起算）、`ok` 或 `failed`、失敗時的[錯誤物件](#錯誤) |
| `width`、`height`、`rotation` | 原圖像素大小；整頁轉正時逆時針轉的度數 |
| `quality` | 這一頁好不好讀，見[影像品質](#影像品質)；空白頁、失敗的頁、`sikadeer-ocr`、`kv` 與去識別化是 `null` |
| `text` | 依[閱讀順序](api.md#閱讀順序)的純文字，不含 `⟦…⟧` 標記 |
| `markdown` | `task=markdown` 時才有，否則 `null`；經閘道的 `/v1/ocr` 一定有值，其他 `task` 是純文字 |
| `lines` | 每行的 `id`、`text`、`confidence`、[`status`](#行的-status)、`review`、`bbox`、`polygon`、`writing`；要求 `char_boxes` 時另有 `chars` |
| `blocks` | 版面區塊：`id`、`type`、`bbox`、`line_ids`，表格另有 `html`。`task` 是 `markdown` 或 `json` 時才有 |
| `fields` | 表單欄位：`key`、`value`、`confidence`、`bbox`、`review`。`task` 是 `markdown`、`json` 時由表格與「標籤：內容」的行組成，`kv` 時由完整模型找，沒有信心值 |
| `model_versions` | 見[模型版本](api.md#模型版本) |

### 影像品質

`pages[].quality` 是對原圖量的，不用模型；量的是有字的地方，所以清楚的文字旁邊有一張模糊的照片，仍算清楚的一頁。用途是在採用結果前先知道這一頁該不該重掃或重拍：

| 欄位 | 內容 |
| :--- | :--- |
| `score` | 0 到 1，取下面各項中最差的一項：清楚但太暗的頁不算半好 |
| `defects` | 把分數拉到 0.5 以下的缺陷：`text_too_small`（字太小）、`blurry`（模糊）、`faint`（字太淡）、`dark`（太暗）、`noisy`（雜訊）、`text_cut_off`（字被影像邊緣切掉） |
| `text_height` | 行高的中位數，像素 |
| `blur` | 邊緣被模糊拉寬的量，以行高為 1；清楚的頁是 0 |
| `contrast`、`brightness` | 字與紙的對比、紙的亮度（深底淺字時是字的亮度），整個色階為 1 |
| `noise` | 雜訊的標準差，以對比為 1 |
| `cut_off` | 字一路寫到影像邊緣的行所占的比例 |

沒有找到任何一行的頁面改量整頁，`text_height`、`blur`、`cut_off` 是 `null`；頁面上什麼都沒有時整個 `quality` 是 `null`，暗到什麼都分不出來的頁面則是 `dark`、0 分。分數與缺陷依讀這一頁的引擎評等：`apple-vision` 的行框比較高，也比較怕小字、模糊與雜訊；色階拉滿（`preprocess.full_range`）關掉時，太淡與太暗改用頁面照原樣讀的門檻。各項的門檻怎麼定、哪些缺陷讀之前會先修正，見 [OCR 實測](ocr-evaluation.md#影像品質)。反光沒有量。

## 規則

| 規則 | 理由 |
| :--- | :--- |
| `lines`、`blocks`、`fields` 平放，用 ID 互相指 | 不用走深層巢狀，新增一層不破壞舊程式 |
| 座標一律原圖像素 `[x0, y0, x1, y1]`，左上原點 | 只有一種單位；要 0 到 1 的比例就除以寬高。`kv` 現在的 0 到 999 座標要換算 |
| `confidence` 是 0 到 1，引擎給不出就是 `null` | 不放假精確的數字；不同引擎不能互比 |
| 引擎沒有行框時（`sikadeer-ocr`），`lines` 與 `blocks` 是空陣列，`text` 照給 | 不編造位置 |
| `writing` 是 `printed`、`handwritten` 或 `null` | 目前沒有分類器，一律 `null` |
| 沒有值的欄位給 `null` 或空陣列，不省略；`chars` 與 `sheet` 例外 | 呼叫端不用分辨缺欄位和空值 |

### 爭議與覆核

`text` 不帶標記，讀起來就是一般文字。爭議行的文字取仲裁選的讀法，該行 `review` 為 `true`，`review[]` 列出每個讀取器的整行讀法。

`review[].reason` 說明為什麼要看：

| `reason` | 意思 |
| :--- | :--- |
| `readers_disagree` | 讀取器的結果不同，`alternatives` 是各自的讀法 |
| `low_confidence` | `pp-ocr` 或 `hybrid-ocr` 對這行的 `confidence` 低於 0.5，`alternatives` 是空的。[門檻怎麼來的](ocr-evaluation.md#低信心的行) |
| `under_stamp` | [印章壓在這行上](ocr-models.md#印章壓到的字)，信心值再高也要看。`hybrid-ocr` 的 `alternatives` 是各自的讀法，可能相同；`pp-ocr` 的是空的 |
| `cut_off` | [另一張紙蓋住這行的一部分](ocr-models.md#疊在一起的單據與便利貼)，讀到的不是整行 |
| `amounts_…`、`amount_in_words_differs`、`sheet_…` | 這行的數字與別處不一致，見[核對的警告](#核對的警告) |

表單欄位的信心值低於 0.5 時，`fields[].review` 也是 `true`。`apple-vision` 的信心值是另一種刻度，不套用這個門檻。

**這改變了沒把握的字怎麼被看到。** 現在的 `⟦甲|乙⟧` 留在文字裡，只讀 `text` 的呼叫端也看得到（[OCR 規格書](ocr-spec.md#需求) O2）；`document.v1` 要看 `review` 才知道。因此：

- `review` 不是空的時，`text` 不能當成已確認的內容。
- 沒有行的爭議（`kv`、整頁讀取沒有正常結束）用 `line_id: null`。

### 核對的警告

`task` 是 `markdown` 或 `json` 時，`warnings` 列出[金額與日期核對](ocr-models.md#金額與日期核對)的結果：`{page, code, labels}`，`labels` 是相關的標籤或讀到的內容。相關的行 `review` 為 `true`，`review[].reason` 是同一個代碼。

| `code` | 不一致的是 |
| :--- | :--- |
| `amounts_do_not_multiply` | 數量 × 單價與該列金額 |
| `amounts_do_not_add_up` | 明細加總與合計 |
| `amount_in_words_differs` | 總計的國字大寫與阿拉伯數字 |
| `sheet_amounts_differ` | 疊在一起的單據之間，實付或實收的金額與另一張的總計 |
| `sheet_dates_differ` | 疊在一起的單據之間的日期 |

### 疊在一起的單據

頁面上有一張壓著另一張時，`lines[]`、`blocks[]`、`fields[]` 另有 `sheet`：1 是最下面那張，上面的從 2 起。沒有疊放的頁面不給這個欄位。便利貼是 `type: "note"` 的區塊。

### 行的 `status`

`lines[].status` 說兩個讀取器對這一行的關係，值與 Chat Completions 的 [`lines[].status`](api.md#回應) 相同。只有 `hybrid-ocr` 有兩個讀取器，其他引擎一律是 `null`，`pp-ocr` 被印章壓到的行也是（在 Chat Completions 是 `review`）。

| `status` | 意思 |
| :--- | :--- |
| `agreed` | 兩個讀取器讀得相同；空白與全形半形的差異不算不同 |
| `resolved` | 讀得不同，已經定案：靠比分，或第三讀與 PP-OCRv6 相同 |
| `review` | 讀得不同，沒有定案；或[印章壓在這行上](ocr-models.md#印章壓到的字)，或另一張紙蓋住它，這時兩讀可能相同。該行的 `review` 一定是 `true` |

- **要不要人看，仍以 `review` 為準。** `status` 不取代它：信心值低於 0.5 的行可以是 `agreed`，而 `review` 是 `true`。
- **`agreed` 不等於正確。** 兩個讀取器可能讀成同一個錯字。
- **`resolved` 也可能有錯，而且這個欄位分不出是哪一種定案。** 第三讀與 PP-OCRv6 相同的，實測 272 行中有 19 % 整行有錯（[實測](ocr-evaluation.md#第三讀只用來確認-pp-ocrv6)）；靠比分定案的沒有量測數字。

### 去識別化

`redact` 回同一個結構，但只有位置：

- `pages[]` 只有 `page`、`status`、`width`、`height`、`model_versions`、`error` 有值；`text`、`markdown` 是 `null`，`lines`、`blocks`、`fields` 是空陣列。
- `redactions[]` 是 `{page, type, source, bbox}`，不含被塗掉的內容。
- `output` 是塗好的影像或 PDF；`dry_run` 時是 `null`。
- 任何一頁失敗就整個請求失敗，不回部分結果（[失敗時關閉](redact-spec.md#失敗模型與隱私)）。

### 錯誤

```json
{"error": {"type": "rate_limit_error", "code": "queue_full", "message": "…",
           "retryable": true, "retry_after": 2}}
```

`code` 是不變的字串，呼叫端依它分支，不比對 `message`。兩個服務的所有錯誤都是這個格式，`type` 是 `invalid_request_error`（4xx）或 `server_error`（5xx）。間隔同時放在內容與 `Retry-After` 標頭。經閘道的 `/v1/ocr` 與 Chat Completions 用閘道自己的[錯誤格式](api.md#錯誤)，這個 `code` 只出現在 `message` 的文字裡；文件 API 原樣到達。

| `code` | 狀態 | `retryable` |
| :--- | :--- | :--- |
| `invalid_request` | 400、422 | 否 |
| `unauthenticated`、`permission_denied`、`not_found`、`conflict` | 401、403、404、409 | 否 |
| `too_large` | 413 | 否 |
| `unsupported_media` | 415 | 否 |
| `queue_full` | 429 | 是 |
| `internal` | 500 | 否 |
| `unavailable` | 502、503 | 是 |
| `page_failed` | 文件結果裡讀不成的頁 | 否 |

## 相容性

`document.v1` 內只加欄位，不改意義；要改意義就出 `document.v2`。呼叫端忽略不認得的欄位。

## 取自哪些做法

| 做法 | 來源 |
| :--- | :--- |
| 平放的陣列與參照 | Azure Document Intelligence、Amazon Textract |
| 固定的錯誤代碼 | Google [AIP-193](https://google.aip.dev/193) 的 `reason`、Azure 的 `code` |
| 手寫旗標 | Azure 的 `isHandwritten`、Textract 的 `TextType` |
| 每頁的品質分數與缺陷名稱 | Google Document AI 的 `imageQualityScores` |
| 結構和 Markdown 並給；經閘道時的請求格式 | Mistral OCR |
| 逐頁狀態、第二讀法、權重雜湊、不回個資 | 本專案現有設計 |

不採用：

- **網址或雲端儲存路徑送檔：** 伺服器會被指使去連外，資料也會離開本機。
- **webhook：** 需要對外連線，SSE 已經夠用。
- **詞層階層：** 中文沒有詞界。

## 尚未做

| 項目 | 前提 |
| :--- | :--- |
| 閘道 `:4000` 的 `/v1/redact` | LiteLLM 沒有對應的路由。用轉送路由就要自己驗金鑰，也套不到模型的速率限制與用量；`redact` 模型已經能經閘道使用，所以先不做 |
| `writing` 的值、去識別化的偵測分數 | 模型與評測資料 |

## 待決定

| 問題 | 影響 |
| :--- | :--- |
| 是否另給帶標記的文字 | 保留現在「只讀文字也看得到爭議」的性質，代價是多一個欄位。`markdown` 目前仍帶標記 |
