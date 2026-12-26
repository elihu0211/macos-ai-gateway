# OCR 規格書

[English](../en/ocr-spec.md) · **繁體中文**

給維護或評估 OCR 的人：它必須做到什麼、API 照什麼設計、和主流服務比取捨了什麼，以及還缺什麼。欄位見 [API](api.md) 與[文件 API](documents-api.md)，引擎怎麼選見[模型怎麼選](ocr-models.md)，辨識管線見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)。塗掉個資是另一個模型，見[去識別化規格書](redact-spec.md)。

## 範圍

辨識影像與整份文件上的文字，以繁體中文的印刷與手寫為主；回每一行的位置，需要時組成 Markdown、JSON 或欄位值，並標出沒把握的地方。

不做：

- **塗掉個資。** 它是獨立的 `redact` 模型，不是 OCR 的參數：兩者回的東西不同（文字與影像），失敗時的原則也不同（辨識可以帶著標記回傳，塗抹寧可整個失敗）。Google 同樣把 OCR（Vision、Document AI）和去識別化（Sensitive Data Protection）分成不同服務。
- **收網址或雲端儲存路徑。** 只收請求裡的內容。
- **用 API 訓練自訂模型。** 微調只有離線腳本，見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md#8-微調)。

## 需求

| # | 需求 | 怎麼做到 | 怎麼驗證 |
| :--- | :--- | :--- | :--- |
| O1 | 辨識全部在本機完成 | 推論服務只聽 `127.0.0.1`，不抓網址；模型只從設定檔載入，管理介面不能加 | [`gateway/config.yaml`](../../gateway/config.yaml) 的 `store_model_in_db: false` 與各服務的啟動位址 |
| O2 | 沒把握的字看得出來 | `hybrid-ocr` 兩個讀取器比對，分不出的寫成 `⟦甲\|乙⟧` 並列入待覆核；被印章壓到、被另一張紙蓋住、金額或日期對不上的行也列入，`pp-ocr` 亦同 | `tests/test_arbiter.py`、`tests/test_stamps.py`、`tests/test_regions.py`、`tests/test_checks.py`、[實測](ocr-evaluation.md) |
| O3 | 預設路徑不讓語言模型改寫整頁 | `hybrid-ocr` 只有中文為主的爭議行交給完整版，而且只用來確認 PP-OCRv6 的讀法；它寫的字不會進入結果。`auto-ocr` 升級後，以及 `paddleocr-vl`、`uzhi-ocr`、`sikadeer-ocr`、`kv`，會由模型生成整頁文字 | `tests/test_arbiter.py`、[實測](ocr-evaluation.md#第三讀只用來確認-pp-ocrv6) |
| O4 | 結果指得回頁面上的位置 | `apple-vision`、`pp-ocr`、`hybrid-ocr` 每行有框；後兩者另有多邊形與可選的逐字框。`auto-ocr` 前檢升級時 `lines` 是空的；後檢升級時保留 `pp-ocr` 的框，但整頁 `text` 已換成 VLM 的輸出。`paddleocr-vl` 與 `uzhi-ocr` 只回文字 | `tests/test_char_boxes.py` |
| O5 | 長文件不綁住呼叫端的連線 | 文件 API 立即回 `202`，背景逐頁讀 | `services/ocr/tests/test_documents_api.py` |
| O6 | 重送不重做 | `Idempotency-Key` | 同上 |
| O7 | 呼叫者彼此看不到對方的文件 | 工作掛在金鑰的使用者上（沒有使用者就掛在金鑰上），別人的一律 `404` | 同上 |
| O8 | 留存有期限、能刪、刪了有紀錄 | 到期自動刪、`DELETE`、簽章的刪除紀錄 | 同上 |
| O9 | 忙不過來時明確拒絕 | 佇列與請求內文記憶體有上限，滿了回 `429`；文件另有件數上限 | `tests/test_queueing.py`、`services/ocr/tests/test_memory_limits.py` |
| O10 | 壞檔案只影響它自己那一件 | 依內容認格式、限像素、PDF 在沙箱行程解析、逾時或記憶體超量就換掉工作行程 | `tests/test_pdf_sandbox.py`、`services/ocr/tests/test_image_formats.py` |
| O11 | 現成的 OpenAI 客戶端能直接用 | Chat Completions，金鑰與路由交給 LiteLLM | CI 的 install 工作 |
| O12 | 事後查得出結果是哪一版權重讀的 | 結果帶 [`model_versions`](api.md#模型版本)，值取自載入的檔案 | `services/ocr/tests/test_model_versions.py` |

## API 設計

### 三種呼叫

| | 影像或短文件 | 單張影像，OpenAI 格式 | 整份文件 |
| :--- | :--- | :--- | :--- |
| 端點 | `POST /v1/ocr` | `POST /v1/chat/completions` | `POST /v1/documents` |
| 輸入 | multipart 上傳，或 base64 的 `document` | base64 data URI，一次一張 | multipart 上傳一個檔案 |
| 結果 | 當下回 `document.v1` | 當下回傳文字或 JSON 字串 | 回 `202` 與工作 ID，再輪詢或收 SSE |
| 適合 | 新的呼叫端；預設 5 頁內 | 已經用 OpenAI SDK 的程式 | 多頁 PDF 與 TIFF，或不想掛著連線 |
| 留存 | PDF 與 TIFF 有暫存檔，請求結束就刪 | 不寫入磁碟 | 原始檔到工作結束，結果到期刪除（[資料留存](security.md)） |

文件工作的狀態：

```mermaid
---
config:
  look: neo
---
stateDiagram-v2
    [*] --> queued: 上傳，回 202
    queued --> processing: 開始拆頁
    processing --> queued: 拆頁出事，重試
    processing --> completed: 每一頁都讀到
    processing --> failed: 打不開、超過頁數或任一頁失敗
    completed --> [*]: DELETE 或到期
    failed --> [*]: DELETE 或到期
```

還在排隊或處理中的工作也可以 `DELETE`，超過時限同樣會刪除。

### 固定的約定

| 項目 | 做法 | 為什麼 |
| :--- | :--- | :--- |
| 推論格式 | OpenAI Chat Completions | 任何 OpenAI SDK 都能用，閘道原生支援 |
| `/v1/ocr` 的格式 | 請求用 Mistral OCR API 的，回應是 `document.v1` 加上該 API 的欄位 | 它是閘道內建的 OCR 路由，金鑰、模型限制、速率與用量都照常套用；現成的 SDK 也能用。Google、Azure、AWS 的格式閘道都不收 |
| 選引擎與輸出 | `model` 選引擎，`task` 選 `text`、`markdown`、`json`、`kv` | 引擎的取捨不同，交給呼叫端決定 |
| 錯誤 | OpenAI 的 `{"error": {…}}`，呼叫端依狀態碼判斷 | 閘道只轉得出這個格式，SDK 也只認這個；沒有採用 [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) Problem Details |
| 座標 | 像素 `[x0, y0, x1, y1]`，左上原點，附頁面寬高；`kv` 的欄位框是 0 到 999 的相對座標 | 直接能在影像上畫框 |
| 信心值 | 每行 0 到 1；不同引擎不能互比 | 各引擎的算法不同，`apple-vision` 只有三檔 |
| 模型版本 | 權重檔 SHA-256 的前 12 碼；`apple-vision` 是 macOS 版本 | 不用維護版本對照表，換成自己的權重也不會被報成官方版本 |

### 非同步與重送

| 項目 | 標準或主流 | 本專案 |
| :--- | :--- | :--- |
| 長工作 | 回 `202` 加狀態網址，或回一個 operation 資源（[AIP-151](https://google.aip.dev/151)） | `202` 加 `Location`，資源本身帶 `status`，另有 SSE |
| 輪詢間隔 | 服務給建議值（Azure 建議至少 2 秒，並逐次拉長） | 工作還沒結束的 `GET` 回 `Retry-After: 2` |
| 冪等鍵 | [IETF 草案](https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/)的 `Idempotency-Key` | 同名標頭 |
| 同鍵、同內容 | 回原本的結果 | 回原工作，加 `Idempotent-Replayed: true` |
| 同鍵、不同內容 | `422` | `422` |
| 第一次還沒做完就重送 | `409` | 建立工作是立刻完成的，回同一個工作 |
| 鍵 | 建議用 UUID，效期要公告 | 選填，最長 255 字元，效期與工作相同 |

草案還不是 RFC。

## 和主流服務的取捨

各家對一次請求與一個檔案的上限：

| 服務 | 當下回 | 非同步 | 頁碼 | 繁體中文 |
| :--- | :--- | :--- | :--- | :--- |
| 本專案（預設，可調） | 32 MB、5 頁 | 50 MB、200 頁 | `/v1/ocr` 從 0，文件 API 從 1 | 印刷與手寫 |
| [Google Document AI](https://docs.cloud.google.com/document-ai/docs/limits) | 40 MB、15 頁 | 1 GB、500 頁 | 從 1 | 文件沒寫手寫 |
| [Google Vision](https://docs.cloud.google.com/vision/quotas) | 影像 20 MB；PDF 5 頁 | 2,000 頁 | 從 1 | 文件沒寫手寫 |
| [Azure Document Intelligence](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/service-limits) | 沒有，一律非同步 | 500 MB、2,000 頁（S0） | 從 1 | 印刷；手寫只列簡體 |
| [AWS Textract](https://docs.aws.amazon.com/textract/latest/dg/limits-document.html) | 10 MB、1 頁 | 500 MB、3,000 頁，來源限 S3 | 不能選頁 | 印刷；手寫限英文 |
| [Mistral OCR](https://docs.mistral.ai/resources/known-limitations) | 50 MB、1,000 頁 | Batch API | 從 0 | 文件沒寫 |

| 主流做法 | 本專案 | 取捨 |
| :--- | :--- | :--- |
| 長文件走非同步工作（Google、Azure、AWS） | 文件 API | 採用，另外能用 SSE 收進度 |
| 結果寫到呼叫端的雲端儲存（Google、Textract 的 `OutputConfig`） | 結果留在伺服器，到期刪除 | 不採用：資料不離開本機 |
| 用網址指定輸入（Vision 的 `imageUri`、Azure 的 `urlSource`） | 只收請求裡的內容 | 不採用：會讓伺服器被指使去連外 |
| 區塊、段落、詞、字的階層（Vision、Document AI、Textract） | 以行為單位，逐字框可選 | 不做詞層：中文沒有詞界，兩讀仲裁以行為單位 |
| 輸出 Markdown（Mistral OCR） | `task=markdown`，`/v1/ocr` 的預設 | 採用；版面與表格由模型組合辨識出的行，不由語言模型改寫 |
| 信心值（各家） | 每行信心值 | 採用，`hybrid-ocr` 另附第二讀法 |
| 完成通知（Textract 的 SNS） | SSE | 不做 webhook：伺服器要能對外連線 |
| 手寫旗標（Azure 的 `isHandwritten`、Textract 的 `TextType`、Document AI 的 `styleInfo`） | 沒有 | 缺口 |
| 選頁（Vision、Document AI、Azure、Mistral 的 `pages` 類參數） | `/v1/ocr` 與文件 API 的 `pages` | 採用 |
| 影像品質分數（Document AI） | 每頁的 `quality`：分數、缺陷（字太小、模糊、太淡、太暗、雜訊、字被切掉）與各項量測 | 採用，不用模型量；太淡、太暗、字太小的頁面讀之前先修正（[實測](ocr-evaluation.md#影像品質)）。反光與整份文件被切掉沒有量 |
| 用說明文字或 schema 抽欄位（Mistral 的 `document_annotation`） | `/v1/ocr` 的 `document_annotation_format` | 採用 schema，值不由語言模型寫：用標籤對應頁面上讀到的欄位，每個值都指得回位置。說明文字（prompt）不採用 |
| 指定版本（Azure 的 `api-version`、Document AI 的 processor version、Vision 的 `model`） | 路徑 `/v1`，模型版本由部署固定 | 不能指定；結果帶 `model_versions`，查得出是哪一版讀的 |

## 上限與失敗

上限值在[設定](configuration.md#settingsenv)，各擋什麼見[安全問答](security.md#10-多人同時上傳大檔記憶體會爆嗎)。

| 情況 | 行為 |
| :--- | :--- |
| 佇列滿、放不下請求內文、未完成文件太多 | `429`。服務帶 `Retry-After`；Chat Completions 經閘道會改名（[API](api.md#錯誤)），文件 API 原樣到達 |
| 請求或檔案有問題 | `400`、`413`、`415`、`422`，不要重試 |
| 缺模型權重、工作行程被換掉 | `503` |
| 第三讀不能用，單張影像 | 照回雙讀結果，爭議行保留標記，`decoder` 寫明原因 |
| 第三讀不能用，文件 | 佇列滿就等，失敗就重讀那一頁；沒有權重或設定關閉時保留標記 |
| 文件的某一頁讀不了 | 整份 `failed`，讀完的頁仍可取 |

## 安全

| 風險 | 依據 | 現況 |
| :--- | :--- | :--- |
| 讀到別人的物件 | [OWASP API1](https://api-security.owasp.org/editions/2023/en/0x11-t10) | 依擁有者查詢，別人的回 `404` |
| 資源被耗盡 | OWASP API4 | 大小、像素、頁數、佇列、件數、時間、記憶體都有上限；文件上傳不受閘道的速率限制，只有件數上限 |
| 伺服器被指使去連外 | OWASP API7 | 不抓網址 |
| 管理設定把內容送出去 | 本專案安全問答 | 管理員仍能替團隊設定外部紀錄服務，內容會不會送出沒有實測；管理權限要限縮（[安全問答](security.md#8-litellm-會不會記下檔案或辨識結果)） |
| 偽裝的檔案型別 | [File Upload Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html) | 依檔頭認格式，不信 `Content-Type` |
| 檔名帶路徑 | 同上 | 存檔名由伺服器產生，原檔名只供顯示 |
| 未授權上傳 | 同上 | 收內容前先驗金鑰 |
| 惡意內容 | 同上 | PDF 在沙箱解析；圖片解碼沒有沙箱；**沒有防毒掃描與內容重建（CDR）** |

## 驗證

```bash
scripts/test.sh
```

服務在跑時，加 `--live` 再做一次健康檢查。辨識品質用自己的資料量：

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

現有的錯誤率（[實測](ocr-evaluation.md)）來自合成頁、合成手寫與公開文件，**沒有量過真實掃描件**。

## 待決定的事

下面都還沒做。

| 決定 | 建議 | 需要什麼 |
| :--- | :--- | :--- |
| 版本與淘汰政策 | `/v1` 內只加欄位、不改意義；淘汰時送 `Deprecation`（[RFC 9745](https://www.rfc-editor.org/rfc/rfc9745)）與 `Sunset`（[RFC 8594](https://www.rfc-editor.org/rfc/rfc8594)） | 先決定舊版支援多久 |
| 固定的錯誤代碼經閘道送達 | 服務與文件 API 已有固定的 `error.code`；`/v1/ocr` 與 Chat Completions 經閘道後只剩狀態碼 | LiteLLM 支援，或在閘道加一段轉換 |
| 手寫旗標 | 每行標手寫或印刷 | 分類器與評測資料 |
| 真實單據評測集 | 上線門檻用自己的文件量 | 虛構個資的樣本與標準答案 |
| 完成通知 | 暫不做；要做就照 [Standard Webhooks](https://github.com/standard-webhooks/standard-webhooks/blob/main/spec/standard-webhooks.md) 簽章 | 對外連線，以及 SSRF 防護 |
| 去識別化經閘道回 `document.v1` | 先不做；經閘道用 `redact` 模型 | LiteLLM 沒有對應的路由：[格式](document-format.md#尚未做) |

## 出處

主流服務的做法與上限查證於 2026-12-23，用之前請再看一次原文。

- Google：[Cloud Vision OCR](https://docs.cloud.google.com/vision/docs/ocr)、[Document AI process](https://docs.cloud.google.com/document-ai/docs/reference/rest/v1/projects.locations.processors/process)、[ProcessOptions](https://docs.cloud.google.com/document-ai/docs/reference/rest/v1/ProcessOptions)、[Enterprise Document OCR](https://docs.cloud.google.com/document-ai/docs/enterprise-document-ocr)
- Azure：[Document Intelligence 回應格式](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/concept/analyze-document-response)、[版本遷移](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/versioning/migration-guide-overview)、[Read 模型](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/read)、[支援的語言](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/language-support/ocr)
- AWS：[StartDocumentTextDetection](https://docs.aws.amazon.com/textract/latest/dg/API_StartDocumentTextDetection.html)、[Block](https://docs.aws.amazon.com/textract/latest/dg/API_Block.html)
- Mistral：[OCR API](https://docs.mistral.ai/api/endpoint/ocr)、[Document processing](https://docs.mistral.ai/studio/document-processing)
- LiteLLM：[`/ocr`](https://docs.litellm.ai/docs/ocr)
