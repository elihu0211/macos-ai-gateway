# 去識別化 API

[English](../en/redact-api.md) · **繁體中文**

`redact` 模型收一張影像或一份 PDF，回傳把個資塗掉的同一份文件，以及一份「塗了什麼、在哪裡」的清單；清單不含個資的內容。它跑在 OCR 服務所在的同一台機器上，資料不會送到別處。給寫呼叫端程式的人；設定見[設定](configuration.md#去識別化服務)。

它是一組偵測器，不是保證。沒有標籤或固定格式的內容可能找不到；辨識也可能漏掉某一行。頁面重要時，要由人看過結果，[檢查結果](#檢查結果)說明怎麼讓這一步變快。

## 運作方式

1. **讀。** OCR 服務讀整頁並附上逐字框（預設 `pp-ocr`）；要塗印章或圖片時，再加上版面模型。PDF 會先轉成每頁一張圖。
2. **找。** 文字中的個資用規則與檢查碼找；不是文字的部分由版面模型與 Apple Vision 找。
3. **擦。** 每個框塗成純黑；用 `fill: "background"` 時，改成和周圍空白紙張看起來一樣。兩種都是在新影像中完成，新影像只由像素建成：沒有 EXIF、沒有 PNG 文字區塊、沒有 alpha 通道，原頁面的東西一樣都不會跟著出去。PDF 會用塗好的圖重組：文字層、表單欄位、註解與文件資訊都不在結果裡，否則壓在框底下的文字還會留在檔案中。

## 請求

與 OCR 同形：`POST /v1/chat/completions`，恰好一張影像或一份 PDF，以 base64 data URI 放在 `image_url`；PDF 是 `data:application/pdf;base64,...`，依內容辨認。其餘欄位在 OpenAI SDK 放 `extra_body`。

| 欄位 | 值 | 作用 |
| :--- | :--- | :--- |
| `model` | `redact` | |
| `entities` | [下表](#entities)的清單；預設全部；`[]` 為都不找 | 要找哪幾種文字 |
| `visual` | `seal`、`image`、`red_seal`、`faces`、`barcodes` 的清單；預設為空 | 另外要塗的非文字內容 |
| `ocr_model` | `pp-ocr`（預設）、`hybrid-ocr`、`apple-vision` | 誰來讀頁面。`apple-vision` 沒有逐字框，所以整行塗掉；它找不到印章與圖片。`entities` 與 `visual` 都空的請求會被拒絕 |
| `mask_review` | `true` 或 `false`（預設） | 只限 `hybrid-ocr`：把它標為待複核的行也塗掉，包括被印章壓到的行 |
| `pad` | 0 到 64，預設 4 | 每個框外加的像素 |
| `fill` | `black`（預設）、`#RRGGBB` 或 `background` | 框怎麼擦。`#RRGGBB` 塗成指定的單色，例如 `#FFFFFF`；顏色接近紙張或文字時，複核的人看不出哪裡塗過。`background` 會取樣框周圍的紙張，讓欄位看起來像沒填過。見[填補方式](#填補方式) |
| `dry_run` | `true` 或 `false`（預設） | 只找不塗：`image` 與 `pdf` 為 `null` |
| `dpi` | 72 到 300，預設 200（`REDACT_PDF_DPI`） | 只用於 PDF：頁面轉圖與辨識的解析度 |
| `stream` | 不支援 | `true` 回 400 |

影像格式為 PNG、JPEG、TIFF、WebP、BMP。請求上限 32 MB，影像或 PDF 單頁上限 5000 萬像素，PDF 上限 20 頁（[可調](configuration.md#去識別化服務)）。太大的頁面會被拒絕，不會縮小處理。只收內嵌的 data URI，服務不抓網址。直接呼叫服務的 `POST /v1/redact` 另收 [multipart 上傳](document-format.md#怎麼要求)。

### Entities

| 名稱 | 找什麼 | 靠什麼確認 |
| :--- | :--- | :--- |
| `tw_id` | 臺灣身分證字號，如 `A123456789` | 檢查碼 |
| `phone` | 手機（`0912-345-678`、`+886 912 345 678`）、市話（`02-2345-6789`、`(02) 2345 6789`）與免付費電話（`0800-123-456`） | libphonenumber，以及號碼的樣子 |
| `email` | 電子郵件地址 | 格式 |
| `card` | 13 到 19 位的卡號 | Luhn |
| `arc` | 居留證號：新式（`A800000014`）靠檢查碼；舊式（兩個字母加八位數字）靠「居留證號」等標籤 | 檢查碼，或標籤 |
| `passport` | 「護照號碼」等標籤後面 6 到 12 位的字母與數字 | 標籤 |
| `health_card` | 「健保卡號」等標籤後面的 12 位數字 | 標籤 |
| `account` | 「銀行帳號」「匯款帳號」「帳號」等標籤後面的數字 | 標籤 |
| `name` | 「姓名」「收件人」「收貨人」「聯絡人」「申請人」等標籤後面的 2 到 4 個字；另外是 Apple 裝置端模型找到、沒有標籤的姓名 | 標籤，或模型 |
| `address` | 臺灣的街道地址：路（路、街、大道）、以「號」結尾的門牌，以及前後寫出的部分，從縣市一路到樓層與室 | 格式：路名，接著是門牌與「號」 |

**規則。** 每一種找什麼，寫在 [`rules.toml`](../../services/redact/src/redaction/rules.toml)，不在程式碼裡。要加一種、一個標籤、一個欄位名稱或一個檢查，寫一個同樣格式的檔案，把 `REDACT_RULES_FILE` 指到它（[設定](configuration.md#去識別化服務)）；新增的種類在服務啟動後就會出現在 `entities`。它不能取代或刪掉內建的規則，用不了的規則會讓服務在啟動時停下來，而不是被略過。

全形數字與字母也會比對到。有標籤的值只塗值，標籤保持可讀。地址整段都塗，縣市與區也包含在內；標籤緊貼在地址前、中間沒有標點時，標籤的字可能一併被塗掉。只有區、或只有路名沒有門牌的，不算地址，會留著。

**表單。** 表單常把標籤放在一格、內容放在下一格，辨識結果就是兩行。只有標籤的一行，例如 `姓名：`，會取同一列右邊那一格的內容；在一排標題（姓名 電話 地址）裡，則取標題正下方的內容。標題不會被當成內容，標籤旁邊若是空格，也不會取下一個欄位。

**沒有標籤的姓名。** 要找 `name` 時，每一頁的文字也會交給 Apple 的裝置端模型（Foundation Models，需要 macOS 26 並開啟 Apple Intelligence），經由 `scripts/setup.sh` 編譯的輔助程式。模型在這台 Mac 上執行，不使用 Private Cloud Compute，每頁約多半秒。找到的姓名，在每一行出現的地方都塗掉；跨兩行的姓名會漏掉。回應的 `name_model` 說明模型有沒有看過。沒有看時（沒有模型、拒答、`REDACT_NAME_MODEL=false`），請求仍然成功、只用規則，所以要檢查這個欄位。頁面文字是製作頁面的人寫的，可能引導模型不回答：規則不受影響。系統更新可能換掉模型，用 `services/redact/evaluate_names.py` 重新量。

**刻意不動的。** 統一編號（統編）是公開的商業資訊，不是個資，所以會保留；公司名稱、金額、日期與合約條文也一樣。

### Visual

| 名稱 | 塗什麼 | 誰找的 |
| :--- | :--- | :--- |
| `seal` | 印章區塊 | 版面模型（`pp-ocr`、`hybrid-ocr`） |
| `image` | 所有圖片區塊，標誌與照片一視同仁 | 版面模型 |
| `red_seal` | 大小和印章差不多的紅色墨跡區塊，不論版面模型怎麼看它 | 只看顏色，用 OpenCV，在本機執行；不需要任何模型，所以 `apple-vision` 也能用 |
| `faces` | 人臉，外加臉大小五分之一的邊 | Apple Vision，在本機執行 |
| `barcodes` | 條碼與 QR Code；不讀內容 | Apple Vision，在本機執行 |

同一個物件可能被找到兩次，一次當 `image`、一次當 `barcodes`：只塗一次，兩邊都計數。沒有手寫簽名的偵測器。版面模型認不出的印章，例如單純的方形章，只要是紅色就會被 `red_seal` 抓到。`red_seal` 分不出印章與同樣大小的紅色標誌或紅字區塊，所以那些也會被塗掉；藍色或黑色的章它看不到。

### 填補方式

| 值 | 框變成 | 什麼時候用 |
| :--- | :--- | :--- |
| `black` | 純黑 | 之後由人看這一頁：黑色看得出哪裡拿掉了東西。Google DLP 的預設也是黑色 |
| `#RRGGBB` | 指定的單色 | 要配合文件樣式，或用顏色區分用途 |
| `background` | 周圍的紙張 | 結果接著要給 OCR 或其他程式讀，黑框會被當成表格或污漬 |

`background` 會取樣每個框周圍 8 個像素的邊，並排除所有正在擦的框與邊裡的墨跡（例如表格線），所以被擦的東西和旁邊的東西都不會被帶進來。平坦的紙張用它自己的顏色填；有底紋或漸層的紙張用 Telea inpainting，把底紋延伸過框。超過 20 萬像素的框直接填平。一頁大約十分之一秒。

兩種填法都會把框底下的像素換掉，而且新像素完全不是用它們做的。用 `background` 時，頁面上看不出哪裡拿掉過東西，所以需要有人複核時請留著 `findings`。

表格線不會被動到。服務在頁面上把表格線找出來：長、細、直的筆畫（紅色墨跡不算，所以印章的外框不是），比紙張暗 30 個亮度等級以上；比這更淡的線會被當成紙張。`pad` 加在文字框外的邊到表格線就停，不會蓋到線，也不會蓋到線另一邊的格子，所以值緊貼表格線時 `pad` 不必特地調小。文字框穿過一條兩端都超出框的線時，那條線在框裡面保留；開始與結束都在框裡面的線（例如劃過一個值的刪除線）跟著值一起擦掉。印章、圖片、人臉與條碼整塊擦掉，裡面的線也一樣。碰到表格線的字，最多在線上留下一段和線一樣粗的筆畫。

用 `background` 時，JPEG 壓縮在框外最多 4 個像素內留下的淡淡漣漪也會補成紙張，所以不會留下字的影子。只有在分得出它與紙張自己的顆粒（偏離超過 3 個標準差）、而且從框出發不用跨過墨跡就到得了的地方才會清：鄰格的邊和表格線不會被動到。

框的兩端如果比筆畫短一點，會往外加寬（最多 10 像素）把筆畫包進來；不會順著表格線拉長，遇到表格線就停。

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
  "ocr_model": "pp-ocr", "review": 0, "truncated": false, "name_model": true,
  "fill": "black", "dry_run": false, "seconds": 1.762
}
```

| 欄位 | 意義 |
| :--- | :--- |
| `image` | 影像的結果：塗完的頁面，一律是 PNG，大小與轉正後的輸入相同。PDF 與 `dry_run` 時為 `null` |
| `pdf` | PDF 的結果：塗完的文件，每頁一張圖，紙上大小與原頁相同。影像與 `dry_run` 時為 `null` |
| `findings[].type` | 一種 entity、一種 visual 名稱，或 `review`：被 `mask_review` 塗掉、且沒有已知種類個資的一行 |
| `findings[].source` | `text`、`layout`、`color`、`vision` 或 `review` |
| `findings[].page` | 只用於 PDF：第幾頁，從 1 起算 |
| `findings[].box` | `[x0, y0, x1, y1]`，從左上角起算的像素，是實際塗的範圍，含外加的邊。先依 EXIF 轉正，所以側拍的照片也是以正的方向量。PDF 是以 `dpi` 轉圖後那一頁的像素：乘以 72 ÷ `dpi` 得到點 |
| `counts` | 各種 `type` 的數量 |
| `width`、`height` | 影像的大小；PDF 為 `null` |
| `pages` | 只用於 PDF，否則為 `null`：每頁的 `page` 頁碼、以 `dpi` 計的 `width` 與 `height` 像素、`review` 與 `truncated` |
| `dpi` | 只用於 PDF：頁面轉圖的解析度 |
| `fill` | 實際用的填法：`black`、`#RRGGBB` 或 `background` |
| `review` | `hybrid-ocr` 仍標為待複核的行數，兩種引擎都包含[被印章壓到](ocr-models.md#印章壓到的字)的行：這些行可能剛好在個資的位置讀錯。PDF 為總數 |
| `truncated` | 辨識輸出過長，可能少了幾行。PDF 只要有一頁如此就是 true |
| `name_model` | `true`：模型看過全部文字找姓名。`false`：沒有看，只找到有標籤的姓名。`null`：沒有要求找姓名。PDF 只要有一頁沒看就是 `false`，`pages` 的每一頁另有自己的值。`/v1/redact` 以警告 `names_unchecked` 表示 |

PDF 回來的欄位相同，`image` 為 `null`、`pdf` 有值，再加上面的幾個欄位：

```json
{
  "image": null,
  "pdf": "data:application/pdf;base64,JVBERi0xLjQK...",
  "findings": [{"page": 1, "type": "tw_id", "source": "text", "box": [187, 160, 326, 190]}],
  "counts": {"tw_id": 1},
  "width": null, "height": null,
  "pages": [{"page": 1, "width": 1654, "height": 2339, "review": 0, "truncated": false, "name_model": true}],
  "dpi": 200,
  "ocr_model": "pp-ocr", "review": 0, "truncated": false, "name_model": true,
  "fill": "black", "dry_run": false, "seconds": 2.0
}
```

`usage` 的 token 數固定是 0。

## 檢查結果

沒有找到東西，不等於頁面是乾淨的。要信任一頁之前：

- `truncated: true`，或沒開 `mask_review` 而 `review` 大於 0：請人看一眼。
- `name_model: false`：沒有找「沒有標籤的姓名」。
- 把塗完的影像用 `dry_run: true` 再送一次，應該什麼都找不到。它用同一組偵測器，抓得到「框漏了一個字」，抓不到偵測器本來就不認得的資料種類。
- `findings` 告訴複核的人往哪裡看，而且不含任何值。

## 錯誤

OpenAI 的錯誤格式；依狀態碼判斷。

| 狀態碼 | 意義 | 怎麼辦 |
| :--- | :--- | :--- |
| 400 | 請求有誤：不認得的 `entities`、`visual` 或 `fill` 名稱、`apple-vision` 配印章、沒有影像或有兩張、影像無法解碼、PDF 已損壞或需要密碼 | 修正，不要重試 |
| 413 | 請求、影像或 PDF 單頁超過上限，或 PDF 頁數太多 | 改送少一點：把文件拆開 |
| 422 | 欄位型別不對 | 修正 |
| 429 | 佇列滿或排隊太久，或沒有記憶體可放請求內文 | 退避後重試 |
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
python3 services/redact/examples/redact.py contract.pdf contract.redacted.pdf
python3 services/redact/examples/redact.py scan.png --dry-run
```

## 它不做什麼

- **不保證找到每個姓名與地址。** 沒有標籤的姓名靠模型，可能漏掉，暱稱尤其容易；沒有模型時完全找不到（`name_model`）。沒有路名與門牌的地址，例如只寫到村的，也找不到。
- **長文件，與仍可選取文字的 PDF。** PDF 在請求內處理，最多 20 頁，回來的是圖片：沒有可選取的文字。更長的文件需要非同步的[文件 API](documents-api.md)，它目前還不做去識別化。
- **沒有模糊與馬賽克。** 它們常能部分還原。兩種填法（黑色與背景）都會把蓋住的像素銷毀。
- **還沒有白名單、黑名單與自訂規則。** 上面列的種類就是全部。
- **沒有簽名偵測器。** 適合本專案授權（Apache 2.0，不是 AGPL）的偵測器還沒選定與評測。

## 隱私

服務不記錄任何頁面與任何 finding；閘道只留用量與狀態（`store_prompts_in_spend_logs: false`）。OCR 服務走 `127.0.0.1`。人臉與條碼由 Apple Vision 在這個行程內找，不經過遠端服務。
