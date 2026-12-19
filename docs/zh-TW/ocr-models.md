# OCR 模型怎麼選

[English](../en/ocr-models.md) · **繁體中文**

給要決定 `model` 填什麼的人。管線怎麼運作見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)，錯誤率數字在[OCR 實測](ocr-evaluation.md)，呼叫方式在 [API](api.md)。

| 模型 | 做法 | 適用 | 代價 |
| :--- | :--- | :--- | :--- |
| `hybrid-ocr` | 每行由 PP-OCRv6 與 SikaDeer-Flash 各讀一次，爭議行交給 SikaDeer-OCR 第三讀 | **預設選它**：印刷、手寫、表單、混排 | 三個模型都要下載；拿不定的行以 `⟦甲\|乙⟧` 標記 |
| `pp-ocr` | 只用 PP-OCRv6 | 大量清晰印刷頁，求快 | 沒有覆核標記 |
| `sikadeer-ocr` | 整張影像交給完整版 SikaDeer-OCR | 抽欄位、轉 Markdown 或 JSON、手寫便條 | 慢；純文字模式讀框線表單會漏掉大多數填寫值 |
| `apple-vision` | Apple Vision | 不想下載任何模型時的印刷頁 | 直書與手寫讀得差 |

整頁文件本身有文字層時，直接取字，不要送 OCR。

## `task`

| `task` | `hybrid-ocr` | `sikadeer-ocr` | 其他 |
| :--- | :--- | :--- | :--- |
| `text`（預設） | 雙讀管線 | 整頁讀 | 可用 |
| `markdown`、`json`、`kv` | 轉給完整版整頁處理 | 同左 | 回 400 |

## 語言模型用在哪裡

| 路徑 | 生成文字 |
| :--- | :--- |
| `apple-vision`、`pp-ocr` | 不會 |
| `hybrid-ocr` 兩邊讀法一致或分得出勝負的行 | 不會 |
| `hybrid-ocr` 爭議行 | 會，但只看那一行，且附和其中一個 CTC 讀法才免標記 |
| `sikadeer-ocr`、`markdown`／`json`／`kv` | 會 |

完全不准生成時，把 `services/ocr/config/ocr_config.yaml` 的 `full.escalate` 設為 `false`：爭議行保留標記交給人看。

## 限制

| 限制 | 因應 |
| :--- | :--- |
| 連筆、字黏在一起的手寫錯誤率最高 | 人工覆核；用自己的資料[微調](../../services/ocr/docs/ARCHITECTURE.md#8-微調) |
| 偵測框漏掉的字不會出現 | 漏字不可接受時，另跑 `sikadeer-ocr` 比對 |
| 只輸出行與框，`text` 任務沒有欄位對應 | 用 `kv`，或依 `lines[].bbox` 自行對欄位 |
| `json`、`markdown`、`kv` 仍可能漏值或錯字 | 重要欄位人工覆核 |
| 印章、勾選框、表格結構不處理 | 另做版面分析 |
| Apple Vision 可能輸出簡體字，各模型都可能輸出異體字 | 繁中文件用 `pp-ocr` 或 `hybrid-ocr`（依 [`OCR_LANGUAGES`](configuration.md) 不輸出簡體字）；比對前做字形正規化 |
| 不支援注音與 HEIC | HEIC 先轉檔：`sips -s format jpeg IMG_0001.heic --out IMG_0001.jpg` |

沒有覆核標記不代表讀對。寫進正式紀錄前，要有自己的校驗規則或人工覆核。
