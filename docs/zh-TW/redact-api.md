# 去識別化 API

[English](../en/redact-api.md) · **繁體中文**

`redact` 模型收一張影像，回傳把個資塗掉的同一張影像，以及一份「塗了什麼、在哪裡」的清單；清單不含個資的內容。它跑在 OCR 服務所在的同一台機器上，資料不會送到別處。給寫呼叫端程式的人；設定見[設定](configuration.md#去識別化服務)。

它是一組偵測器，不是保證。沒有標籤或固定格式的內容，例如單獨出現的姓名、街道地址，它找不到；辨識也可能漏掉某一行。頁面重要時，要由人看過結果，[檢查結果](#檢查結果)說明怎麼讓這一步變快。

## 運作方式

1. **讀。** OCR 服務讀整頁並附上逐字框（預設 `pp-ocr`）；要塗印章或圖片時，再加上版面模型。
2. **找。** 文字中的個資用規則與檢查碼找；不是文字的部分由版面模型與 Apple Vision 找。
3. **塗。** 每個框在新影像中塗成純黑。新影像只由像素建成：沒有 EXIF、沒有 PNG 文字區塊、沒有 alpha 通道，原頁面的東西一樣都不會跟著出去。

## 請求

與 OCR 同形：`POST /v1/chat/completions`，恰好一張影像，以 base64 data URI 放在 `image_url`。其餘欄位在 OpenAI SDK 放 `extra_body`。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `redact` | |
| `entities` | [下表](#entities)的清單；預設全部；`[]` 為都不找 | 要找哪幾種文字 |
| `visual` | `seal`、`image`、`faces`、`barcodes` 的清單；預設為空 | 另外要塗的非文字內容 |
| `ocr_model` | `pp-ocr`（預設）、`hybrid-ocr`、`apple-vision` | 誰來讀頁面。`apple-vision` 沒有逐字框，所以整行塗掉；它找不到印章與圖片。`entities` 與 `visual` 都空的請求會被拒絕 |
| `mask_review` | `true` 或 `false`（預設） | 只限 `hybrid-ocr`：把它標為待複核的行也塗掉 |
| `pad` | 0 到 64，預設 4 | 每個框外加的像素 |
| `dry_run` | `true` 或 `false`（預設） | 只找不塗：`image` 為 `null` |
| `stream` | 不支援 | `true` 回 400 |

影像格式為 Pillow 可讀者（PNG、JPEG 等）。請求上限 32 MB，影像上限 5000 萬像素（[可調](configuration.md#去識別化服務)）。只收內嵌的 data URI，服務不抓網址。

### Entities

| 名稱 | 找什麼 | 靠什麼確認 |
| :--- | :--- | :--- |
| `tw_id` | 臺灣身分證字號，如 `A123456789` | 檢查碼 |
| `phone` | 手機（`0912-345-678`、`+886 912 345 678`）與市話（`02-2345-6789`） | 格式 |
| `email` | 電子郵件地址 | 格式 |
| `card` | 13 到 19 位的卡號 | Luhn |
| `account` | 「統編」「統一編號」「銀行帳號」「匯款帳號」「帳號」等標籤後面的數字 | 標籤 |
| `name` | 「姓名」「收件人」「收貨人」「聯絡人」「申請人」等標籤後面的 2 到 4 個字 | 標籤 |

全形數字與字母也會比對到。有標籤的值只塗值，標籤保持可讀。

### Visual

| 名稱 | 塗什麼 | 誰找的 |
| :--- | :--- | :--- |
| `seal` | 印章區塊 | 版面模型（`pp-ocr`、`hybrid-ocr`） |
| `image` | 所有圖片區塊，標誌與照片一視同仁 | 版面模型 |
| `faces` | 人臉，外加臉大小五分之一的邊 | Apple Vision，在本機執行 |
| `barcodes` | 條碼與 QR Code；不讀內容 | Apple Vision，在本機執行 |

同一個物件可能被找到兩次，一次當 `image`、一次當 `barcodes`：只塗一次，兩邊都計數。沒有手寫簽名的偵測器。版面模型認不出的印章，例如單純的方形章，會留在頁面上。

## 回應

標準的 `chat.completion`。`choices[0].message.content` 是一個 JSON 字串：

```json
{
  "image": "data:image/png;base64,iVBORw0KGgo...",
  "findings": [
    {"type": "name", "source": "text", "box": [155, 78, 290, 129]},
    {"type": "tw_id", "source": "text", "box": [273, 139, 517, 189]},
    {"type": "barcodes", "source": "vision", "box": [700, 429, 887, 618]}
  ],
  "counts": {"name": 1, "tw_id": 1, "barcodes": 1},
  "width": 1000, "height": 640,
  "ocr_model": "pp-ocr", "review": 0, "truncated": false,
  "dry_run": false, "seconds": 1.262
}
```

| 欄位 | 意義 |
| :--- | :--- |
| `image` | 塗完的頁面，一律是 PNG，大小與轉正後的輸入相同；`dry_run` 時為 `null` |
| `findings[].type` | 一種 entity、一種 visual 名稱，或 `review`：被 `mask_review` 塗掉、且沒有已知種類個資的一行 |
| `findings[].source` | `text`、`layout`、`vision` 或 `review` |
| `findings[].box` | `[x0, y0, x1, y1]`，從左上角起算的像素，是實際塗的範圍，含外加的邊。先依 EXIF 轉正，所以側拍的照片也是以正的方向量 |
| `counts` | 各種 `type` 的數量 |
| `review` | `hybrid-ocr` 仍標為待複核的行數：這些行可能剛好在個資的位置讀錯 |
| `truncated` | 辨識輸出過長，可能少了幾行 |

`usage` 的 token 數固定是 0。

## 檢查結果

沒有找到東西，不等於頁面是乾淨的。要信任一頁之前：

- `truncated: true`，或沒開 `mask_review` 而 `review` 大於 0：請人看一眼。
- 把塗完的影像用 `dry_run: true` 再送一次，應該什麼都找不到。它用同一組偵測器，抓得到「框漏了一個字」，抓不到偵測器本來就不認得的資料種類。
- `findings` 告訴複核的人往哪裡看，而且不含任何值。

## 錯誤

OpenAI 的錯誤格式；依狀態碼判斷。

| 狀態碼 | 意義 | 怎麼辦 |
| :--- | :--- | :--- |
| 400 | 請求有誤：不認得的 `entities` 或 `visual` 名稱、`apple-vision` 配印章、沒有影像或有兩張、影像無法解碼 | 修正，不要重試 |
| 413 | 請求或影像超過上限 | 改送較小的影像 |
| 422 | 欄位型別不對 | 修正 |
| 429 | 佇列滿 | 退避後重試 |
| 502 | OCR 服務沒有給出可用的辨識結果，或結果不屬於這張影像 | 重試；持續發生就通知維運 |
| 503 | OCR 服務或 Apple Vision 沒能做完它那一份，或工作程序被換掉 | 稍後重試 |

服務的原則是失敗就關上：偵測器跑不起來時回錯誤、不回影像，絕不回一張塗得比你要求的少的影像。

## 範例

### Python

```python
import base64
import json
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:4000/v1", api_key="sk-...", timeout=900)
with open("scan.png", "rb") as file:
    page = "data:image/png;base64," + base64.b64encode(file.read()).decode()

reply = client.chat.completions.create(
    model="redact",
    messages=[{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}],
    extra_body={"entities": ["tw_id", "phone", "email"], "visual": ["seal", "barcodes"]},
)
result = json.loads(reply.choices[0].message.content)
with open("scan.redacted.png", "wb") as file:
    file.write(base64.b64decode(result["image"].partition(",")[2]))
print(result["counts"])
```

### 命令列

只用標準函式庫，所以 macOS 內建的 Python 也能跑：

```bash
export OCR_API_KEY=sk-...
python3 services/redact/examples/redact.py scan.png scan.redacted.png --visual seal,faces,barcodes
python3 services/redact/examples/redact.py scan.png --dry-run
```

## 它不做什麼

- **沒有標籤的姓名與地址。** 那需要能讀懂文字的模型；這類繁體中文模型目前不夠好，等有評測集可以約束它時再加。
- **不收 PDF。** 先把每一頁轉成影像（見 [API](api.md#pdf) 的 PDF 範例）。
- **只有黑色。** 模糊與馬賽克常能部分還原，所以不提供。
- **還沒有白名單、黑名單與自訂規則。** 上面列的種類就是全部。
- **沒有簽名偵測器。** 適合本專案授權（Apache 2.0，不是 AGPL）的偵測器還沒選定與評測。

## 隱私

服務不記錄任何頁面與任何 finding；閘道只留用量與狀態（`store_prompts_in_spend_logs: false`）。OCR 服務走 `127.0.0.1`。人臉與條碼由 Apple Vision 在這個行程內找，不經過遠端服務。
