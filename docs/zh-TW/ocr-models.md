# OCR 模型怎麼選

[English](../en/ocr-models.md) · **繁體中文**

給要決定 `model` 填什麼的人。管線怎麼運作見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)，錯誤率數字在[OCR 實測](ocr-evaluation.md)，呼叫方式在 [API](api.md)。

| 模型 | 做法 | 適用 | 代價 |
| :--- | :--- | :--- | :--- |
| `hybrid-ocr` | 每行由 PP-OCRv6 與 SikaDeer-Flash 各讀一次，中文為主的爭議行交給 SikaDeer-OCR 第三讀 | **預設選它**：印刷、手寫、表單、混排 | 三個模型都要下載；拿不定的行以 `⟦甲\|乙⟧` 標記 |
| `pp-ocr` | 只用 PP-OCRv6 | 大量清晰印刷頁，求快 | 只讀一次，沒有第二個讀法可比對；只有[被紅章壓到](#紅章壓到的字)的行，以及 `document.v1` 裡信心值低的行，會標成待覆核 |
| `sikadeer-ocr` | 整張影像交給完整版 SikaDeer-OCR | 抽欄位、手寫便條 | 慢；純文字模式讀框線表單會漏掉大多數填寫值 |
| `apple-vision` | Apple Vision | 不想下載任何模型時的印刷頁 | 直書與手寫讀得差 |

整頁文件本身有文字層時，直接取字，不要送 OCR。

## `task`

| `task` | `hybrid-ocr` | `pp-ocr` | `sikadeer-ocr` |
| :--- | :--- | :--- | :--- |
| `text`（預設） | 雙讀管線 | 單讀 | 完整版讀整頁 |
| `markdown`、`json` | 雙讀的行＋版面與表格 | 單讀的行＋版面與表格 | 完整版讀整頁 |
| `kv` | 完整版讀整頁 | 回 400 | 完整版讀整頁 |

`apple-vision` 只做 `text`。

`sikadeer-ocr` 照[官方教學](https://github.com/OpenFormosa/sikadeer-ocr/blob/main/docs/tutorials/02-read.md)選（查證於 2026-12）：照片、筆記、單據用 `text`，印刷文件與書頁用 `markdown`。一行字的高度最好有 30 像素以上，長邊會縮到 1280 像素，所以整頁小字先裁出要讀的區域。`/v1/ocr` 不給 `task` 時是 `markdown`，讀單據要自己寫 `text`。

版面與表格由 PP-DocLayoutV3 找出標題、段落、表格與印章，有框線的表格照框線切格，沒有框線的交給 SLANet_plus；格子裡的字全部來自辨識出的行。整頁轉了 90、180、270 度會先轉正（`apple-vision` 以外都適用）；只有一兩行字的小圖不轉。

## 紅章壓到的字

`pp-ocr` 與 `hybrid-ocr` 先去掉壓在深色字上的紅章，再找一次被壓到的行：深色墨在章下的紅色通道仍然是深的。不用模型，只看顏色與形狀。[實測](ocr-evaluation.md#紅章壓到的字)中欄位讀對的從 3 % 變成 95 %。

- **章下的行一律要人看**（該行 `status` 是 `review`），信心值再高也一樣：章可能遮住筆畫。
- PP-OCRv6 讀章下某一行的信心值低於 0.7 時，把那行縮窄或弄糊一點再讀三次，取出現最多次的讀法；左右分得很開的「明」因此不會讀成「日明」。[幫助](ocr-evaluation.md#紅章壓到的字)不大，這一行仍要人看。
- 其他行不變：蓋在空白處的章、紅筆、紅色印刷都照原圖讀，座標也不變。
- 章本身的字仍在 `lines` 與全文裡，不會混進同一格的[欄位值](api.md#取回表單欄位)。
- `sikadeer-ocr` 與 `kv` 讀整頁原圖，沒有這一步。
- 要知道該蓋章的欄位有沒有漏蓋，用 [`stamp_fields`](api.md#檢查漏蓋章)。

## 語言模型用在哪裡

| 路徑 | 生成文字 |
| :--- | :--- |
| `apple-vision`、`pp-ocr` | 不會 |
| `hybrid-ocr` 兩邊讀法一致或分得出勝負的行 | 不會 |
| `hybrid-ocr` 中文為主的爭議行 | 會，但只看那一行，而且只用來確認：與 PP-OCRv6 的讀法相同才免標記，它寫的字不會進入結果 |
| `hybrid-ocr` 編號、數字為主的爭議行 | 不會，保留標記交給人 |
| `sikadeer-ocr`、`kv` | 會 |

完全不准生成時，把 `services/ocr/config/ocr_config.yaml` 的 `full.escalate` 設為 `false`：爭議行保留標記交給人看。

## 限制

| 限制 | 因應 |
| :--- | :--- |
| 連筆、字黏在一起的手寫錯誤率最高 | 人工覆核；用自己的資料[微調](../../services/ocr/docs/ARCHITECTURE.md#8-微調) |
| 偵測框漏掉的字不會出現 | 漏字不可接受時，另跑 `sikadeer-ocr` 比對 |
| [行距和字距差不多](ocr-evaluation.md#行距很窄的頁面)、又只有數字、代號或外文的段落，可能橫直讀反 | 人工覆核，或用 `sikadeer-ocr` 比對 |
| `text` 任務只輸出行與框，沒有欄位對應 | 用 `markdown`，表格與「標籤：內容」的行會變成[欄位](api.md#取回表單欄位)；其他版面用 `kv` |
| `kv` 仍可能漏值或錯字 | 重要欄位人工覆核 |
| 藍色、黑色或很淡的章，灰階掃描上的章，壓在紅筆字上的章：不會去掉，也不會因此標示覆核 | 用彩色掃描；重要欄位人工覆核 |
| 勾選框有沒有打勾不判讀；沒有框線的表格由模型推測欄位 | 重要欄位人工覆核 |
| Apple Vision 可能輸出簡體字，各模型都可能輸出異體字 | 繁中文件用 `pp-ocr` 或 `hybrid-ocr`（依 [`OCR_LANGUAGES`](configuration.md) 不輸出簡體字）；比對前做字形正規化 |
| 不支援注音與 HEIC | HEIC 先轉檔：`sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |

沒有覆核標記不代表讀對。寫進正式紀錄前，要有自己的校驗規則或人工覆核。
