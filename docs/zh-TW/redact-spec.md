# 去識別化規格書

[English](../en/redact-spec.md) · **繁體中文**

給維護或評估 `redact` 模型的人：它的範圍、必須做到什麼、怎麼建的、和主流設計比取捨了什麼，以及怎麼驗證。請求欄位見[去識別化 API](redact-api.md)，設定見[設定](configuration.md#去識別化服務)，整個閘道怎麼組起來見[架構](architecture.md)。

## 範圍

這裡的「去識別化」是**把影像或 PDF 上指定的內容擦掉**。它是去識別化的一種手段，不保證結果在法律上已經去識別化。

- [個資法施行細則第 17 條](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050022)所稱無從識別特定當事人，是指以代碼、匿名、隱藏部分資料或其他方式，無從辨識該特定個人。擦掉屬於「隱藏部分資料」，但算不算達到，要看**剩下的內容**能不能認出人。
- [個資法](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050021)的個人資料包含可以直接或間接識別個人的資料。沒列為偵測目標的內容、上下文與版面特徵，都可能是間接線索。
- [NIST SP 800-188](https://csrc.nist.gov/pubs/sp/800/188/final) 把去識別化定義為切斷資料和當事人的關聯，並指出只做遮蔽的工具未必足夠。

所以結果要不要人工複核、能不能當成已去識別化的資料使用，由用途決定，需要時請法務確認。

不做：文字或表格資料的代碼化、假名化與日期平移（Google 的 [`content:deidentify`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.content/deidentify) 做這類）；可還原的遮蔽；影片。

## 需求

| # | 需求 | 怎麼做到 | 怎麼驗證 |
| :--- | :--- | :--- | :--- |
| R1 | 找到的內容從像素中消失 | 每個框在新影像裡被擦掉：純黑，或周圍紙張的顏色與底紋（`fill`） | 把結果用 `dry_run` 再送一次，什麼都找不到 |
| R2 | 原件的其他東西都不跟著結果走 | 影像只由像素建成；PDF 用頁面圖片重組 | 沒有 EXIF、文字區塊、alpha；PDF 沒有文字層、表單欄位、註解與作者，在位元組中搜不到任何個資 |
| R3 | 回應與日誌都不含個資 | `findings` 只有類型與框；錯誤訊息不引用頁面內容 | 把機密值放進辨識結果，檢查回應與 traceback 都找不到的測試；真實執行後搜尋日誌 |
| R4 | 失敗時關閉 | 偵測器跑不起來就回錯誤、不回影像 | OCR 服務停掉時回 503，沒有輸出檔 |
| R5 | 資料不離開這台機器 | 全部在本機跑；唯一會呼叫的位址是 OCR 服務，預設在 loopback，除非 `REDACT_OCR_URL` 另設 | 程式碼沒有呼叫其他位址 |
| R6 | 有上限 | 限制請求大小、頁數、像素、佇列與工作時間 | 拒絕的情況在這裡測；佇列與卡住的 worker 換掉，由共用的 queueing 模組的測試涵蓋 |
| R7 | 和閘道其他部分長得一樣 | OpenAI 相容的 chat completions，由 LiteLLM 轉送 | CI 的 install 工作會經閘道送一次請求，它在 `main`、每週與手動觸發時跑，PR 不跑 |
| R8 | 不改程式就能多找一種資料 | `REDACT_RULES_FILE` 指到的規則接在內建規則後面，不能取代或刪掉內建的；用不了的規則讓服務在啟動時停下來 | 單元測試裡的規則檔測試 |

它是一組偵測器，不是保證：R1 只對偵測器找得到的內容成立，找不到的見 [API 參考](redact-api.md#它不做什麼)。

## 威脅模型

假設拿到結果檔的人，想把擦掉的內容找回來，或從檔案認出當事人。

| 手法 | 對策 | 剩下的風險 |
| :--- | :--- | :--- |
| 讀黑框底下的文字層、表單欄位、註解 | 結果只由像素重建 | 這條路已封住 |
| 讀 EXIF、作者等中繼資料 | 同上 | 這條路已封住 |
| 還原模糊或馬賽克 | 不用這兩種，像素整個換掉 | 這條路已封住 |
| 讀框外露出的筆畫 | 外加 `pad`，框的兩端再把碰到的墨跡包進來 | 伸出加寬上限的筆畫 |
| 從框的大小猜內容 | 沒有對策 | 框的長度透露大概的字數 |
| 從沒被找到的資料或上下文認出人 | 沒有完整的對策 | 偵測漏掉的、不在清單上的內容，要靠人複核 |
| 取得原檔 | 不在這個服務的範圍；服務本身不寫入磁碟 | 呼叫端保管原檔 |
| 用惡意檔案攻擊服務 | PDF 在沙箱解析、像素與頁數上限、逾時就換掉工作行程 | 圖片解碼沒有沙箱 |

## 架構

服務是和 OCR 服務分開的程序。它不帶任何模型：向 OCR 服務要一份辨識結果，在這份結果與像素裡找個資，然後擦掉。

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph caller["呼叫端"]
    direction LR
    APP["應用程式<br/>OpenAI SDK"]
    CLI["命令列<br/>examples/redact.py"]
  end
  subgraph gw["閘道 :4000"]
    direction LR
    LL["LiteLLM<br/>金鑰、路由、用量"]
  end
  subgraph red["去識別化服務 :8002，只在 loopback"]
    direction LR
    LANE["Lane<br/>收下，或回 429"] --> POOL["Worker 程序<br/>一次處理一頁"] --> ENG["redaction 套件<br/>找、規劃、擦、PDF"]
  end
  subgraph det["偵測器，在 worker 程序內"]
    direction LR
    RULE["rules.toml 的規則<br/>身分證、居留證、護照、健保卡、<br/>電話、Email、卡號、帳號、姓名、地址"]
    COL["OpenCV<br/>紅色印章、擦除"]
    VIS["Apple Vision<br/>人臉、條碼"]
    RULE ~~~ COL ~~~ VIS
  end
  subgraph ocr["OCR 服務 :8001"]
    direction LR
    RD["逐字框<br/>版面區塊：印章、圖片"]
  end
  caller --> gw
  gw --> red
  red -->|"程序內"| det
  red -->|"HTTP，loopback"| ocr
  style caller fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style red fill:transparent,stroke:#10b981,stroke-width:1.5px
  style det fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
  style ocr fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

頁面放在 worker 程序裡，不是執行緒，所以卡住的工作可以換掉，不用整個服務重啟。服務有自己的佇列；一波去識別化的請求只會經由 OCR 服務的佇列影響 OCR 的呼叫端，OCR 服務有自己的上限。

## 一頁，三個階段

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph input["1. 輸入"]
    direction LR
    URI["Data URI"] --> KIND{"開頭是<br/>%PDF- ？"}
    KIND -->|"否"| IMG["解碼影像<br/>套用 EXIF 方向"]
    KIND -->|"是"| PG["逐頁轉圖<br/>倍率 dpi ÷ 72"]
  end
  subgraph read["2. 讀與找"]
    direction LR
    OCR["OCR 服務<br/>文字行、逐字框、區塊"]
    TXT["文字規則<br/>對辨識結果"]
    LAY["版面區塊<br/>印章、圖片"]
    CLR["紅色墨跡<br/>對像素"]
    FV["人臉、條碼<br/>Apple Vision"]
    OCR --> TXT
    OCR --> LAY
    TXT ~~~ LAY ~~~ CLR ~~~ FV
  end
  subgraph paint["3. 擦"]
    direction LR
    BOX["框：外加 pad<br/>合併、計數"] --> FILL["塗黑，或補成周圍<br/>紙張，寫進新影像"] --> OUT["PNG，或用頁面圖片<br/>重組的 PDF"]
  end
  input --> read
  read --> paint
  style input fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style read fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style paint fill:transparent,stroke:#10b981,stroke-width:1.5px
```

PDF 從不原地修改。黑框底下的文字還會在，所以每一頁都先變成圖片、擦完，再把圖片組成新文件。頁面一頁接一頁處理，只留下做好的單頁 PDF，所以長文件不會以圖片的形式整份壓在記憶體裡。

```mermaid
---
config:
  look: neo
  sequence:
    actorMargin: 24
    width: 120
---
sequenceDiagram
  autonumber
  participant C as 呼叫端
  participant G as 閘道
  participant R as 去識別化服務
  participant O as OCR 服務
  C->>G: 去識別化請求，影像或 PDF
  G->>R: 轉送
  alt 佇列已滿
    R-->>G: 429
  else 已收下
    loop 每一頁
      R->>O: 頁面圖片
      O-->>R: 文字行、逐字框、區塊
      R->>R: 找、規劃、擦
    end
    alt OCR 或 Vision 沒能做完
      R-->>G: 503，沒有影像
    else 所有頁面完成
      R-->>G: 新影像或 PDF，不含內容的 findings
    end
  end
  G-->>C: 回應
```

## 偵測

| 種類 | 方法 | 靠什麼確認 | 已知漏掉的 |
| :--- | :--- | :--- | :--- |
| `tw_id` | 對文字比對樣式 | 檢查碼 | 辨識讀錯的字號 |
| `phone` | libphonenumber，加上一個樣式，抓長得像臺灣號碼的 | 臺灣號碼計畫裡真的有的號碼：手機、市話、免付費，有括號或分機也行 | 分在兩行的號碼 |
| `email` | 樣式 | 格式 | 分在兩行的地址 |
| `card` | 樣式 | Luhn，由 python-stdnum 算 | 通不過 Luhn 的號碼，例如讀錯的 |
| `account`、`name`、`passport`、`health_card`、`arc`（舊式） | 標籤後面的值，在同一行或在下一格 | 標籤 | 沒有標籤的值；有標籤但超過四個字的姓名 |
| `name` | 和規則並用的 Apple 裝置端模型 | 模型 | 暱稱或少見的名字；跨兩行的姓名 |
| `arc`（新式） | 樣式 | 檢查碼，第二碼是 8 或 9（身分證是 1 或 2） | 辨識讀錯的號碼 |
| `address` | 樣式 | 路名（路、街、大道），接著是以「號」結尾的門牌；寫出來的縣市、區、村里、段、巷、弄、樓、室也一併算入 | 沒有路名或沒有「號」的地址，例如只寫到村的 |
| `seal`、`image` | 版面模型的區塊 | 模型 | 模型沒有歸為印章或圖片的東西 |
| `red_seal` | 對像素找顏色 | 色相在純紅 16° 以內、飽和度夠，且是印章大小的緊密一塊 | 藍色與黑色的章，以及淡到不夠飽和的章；同樣大小的紅色標誌、紅字區塊或照片裡偏紅的部分也會被塗掉 |
| `faces`、`barcodes` | Apple Vision | 框架本身；條碼內容從不讀取 | Vision 偵測不到的 |

改偵測器時要注意的細節：

- **找什麼是資料。** 樣式、標籤、欄位名稱、地址用的字詞，以及身分證檢查碼的對照表，都在 [`rules.toml`](../../services/redact/src/redaction/rules.toml)；`detect.py` 只是讀它的引擎。`REDACT_RULES_FILE` 指到的檔案可以加規則、標籤與檢查，但不能取代或刪掉內建的。用不了的規則會讓服務在啟動時停下來，並說出是哪個檔案的哪一條。
- **文字先正規化。** NFKC 把全形數字與字母換成半形，每個換過的字元都記著原本的位置，所以框落在讀到的字上，不是落在換過的字串上。
- **框跟著字走。** 辨識結果的逐字框會差幾個像素。框沿著行加寬 `pad` 與字高某個比例中較大的那個，橫跨行的方向加 `pad`。行的方向從逐字框讀出，不看旗標，所以橫的、直的文字都塗得到。
- **表單的格子會配對。** 只有標籤的一行，取同一列右邊那一格的內容；在一排標題裡，取標題正下方的內容。標題不會被當成內容，標籤旁邊若是空格就什麼都不取，而公司的統一編號根本不找：它是公開資訊，會保留。
- **框會把突出來的墨跡包進來。** 框放好之後，兩端各自最多再加寬 10 像素，把碰到框的墨跡包進去（容許一個像素的空隙），遇到表格線就停。留在框外的一小截筆畫仍然讀得出來。
- **框遇到表格線就停。** [`rulings.py`](../../services/redact/src/redaction/rulings.py) 把頁面上的線找成長、細、直的筆畫：至少是頁面長邊的 3% 且不少於 24 像素長、粗度最多 0.4%、比紙張暗至少 30 個亮度等級，紅色墨跡不算。加在文字框外的邊到線就停（`fence`），所以框不會蓋到線，也不會蓋到線另一邊的格子；框兩端的加寬（snap）也不順著線走。文字框仍然穿過一條兩端都超出框的線時，那條線的像素保留（`protected`）；開始或結束在框裡面的線，算是被擦的東西的一部分。這只對文字做：條碼、印章或圖片的筆畫可能被當成線，那些整塊擦掉。比這更淡的線會被當成紙張，碰到線的字會在線上留下一段和線一樣粗的筆畫。
- **JPEG 的漣漪跟著框一起擦。** 用 `fill: background` 時，框外 4 個像素內、亮度偏離紙張超過 8 個等級以及 3 個顆粒標準差、但沒有到墨跡那麼多（40）的像素，如果從框出發不用跨過墨跡就到得了，也補成紙張。墨跡周圍 2 個像素與所有已知的表格線都不動。黑框不做這件事，因為黑框本來就要顯示它在哪裡。
- **地址整段都塗。** 緊貼在前面的標籤、中間沒有標點時，可能被一起取走：寧可多塗，不會少塗。
- **紅色用形狀也用顏色找。** 同一顆章的筆畫與外框跨過一小段空隙接起來，然後一塊要夠大（兩個方向都是）、不是細長的線、紅色墨跡夠多、也不是整頁的大半，才算。包在另一塊裡面的會被捨去。常數在 [`color.py`](../../services/redact/src/redaction/color.py) 開頭。

## 元件怎麼選

每個元件都是開源，授權是本專案（MIT）可以一起發佈的。這份規格的需求來源列了一組候選套件，我在 2026-12-21 對照 PyPI 與 Hugging Face 上的套件與模型資料檢查過授權，其中兩個不在需求所假設的授權下，所以不用。要加進來之前請再查一次。

| 模組 | 採用 | 授權 | 原因 |
| :--- | :--- | :--- | :--- |
| 讀取與塗影像 | Pillow | MIT-CMU | 本來就是相依套件；塗的動作只是填滿一個矩形 |
| 找顏色 | OpenCV（`opencv-python-headless`）、NumPy | Apache 2.0、BSD-3-Clause | 色相與連通區塊的業界標準；沒有顯示相關的函式庫 |
| 補成紙張的樣子 | 同一個 OpenCV：Telea inpainting（`INPAINT_TELEA`） | Apache 2.0 | 需求來源指定的做法。平坦的紙張用不到它，直接填中位數顏色更乾淨。Navier-Stokes 版本只差一個旗標，沒有比較過 |
| PDF 轉圖與組回 | pypdfium2 | BSD-3-Clause、Apache 2.0 | 轉頁面、組頁面，且不帶原檔的文字層與中繼資料 |
| 繁體中文 OCR | 閘道自己的 OCR 服務 | | 它已經跑 PP-OCR 並有逐字框與版面模型，再加 RapidOCR（Apache 2.0，同樣的模型轉成 ONNX）只會多一套要維護的執行環境，沒有好處。服務也提供 `apple-vision` 與 `hybrid-ocr` |
| 電話號碼 | `phonenumberslite`（Google 的 libphonenumber） | Apache 2.0 | 格式與真的存在的號碼，跟著它的版本更新；不含其他國家的資料 |
| 卡號檢查 | python-stdnum | LGPL-2.1-or-later | Luhn 檢查。只是匯入，沒有複製或修改，MIT 專案這樣用 LGPL 可以；維護者應該知道有這一項 |
| 臺灣身分證檢查 | `rules.toml` 裡的一張表 | | 沒找到維護中又有文件的個人號碼套件：python-stdnum 的臺灣模組只有公司統編，PyPI 上其他專案都是單一用途。這張表是資料，測試會把每個字母和官方的對照 |
| 其他固定格式個資 | Python `re`，樣式來自 `rules.toml` | 標準函式庫 | Email、有標籤的值與地址格式都能精確比對；一個樣式就是檔案裡的一段 |
| 人臉與條碼 | Apple Vision，經 PyObjC | macOS 內建；PyObjC 為 MIT | 在裝置上執行，沒有東西要發佈；條碼內容從不解碼 |
| 沒有標籤的姓名 | Apple 裝置端模型（Foundation Models） | 系統內建 | 不必把模型收進專案。CKIP Transformers 與 Hugging Face 上的 CKIP 模型是 GPL-3.0，不用；Apple 的 `NLTagger` 在假資料上 172 個姓名只找到 11 個 |
| 照片、手寫簽名 | **不用** | | Ultralytics YOLO 是 AGPL-3.0。Apache 2.0 或 MIT 授權的偵測器還沒選定與評測 |

## 和主流設計的對照

| 主流做法 | 本專案 | 取捨 |
| :--- | :--- | :--- |
| 一次呼叫回塗好的影像，可附框的座標（Google DLP 的 `image.redact` 與 `includeFindings`） | 回影像或 PDF，加上 `findings` | 採用；`findings` 不含內容 |
| 輸入限影像（DLP 的 `image.redact` 收 PNG、JPEG、BMP、SVG，多影格只處理第一格） | 影像與 PDF | 自己拆頁再重建 |
| 呼叫端指定要找的類型（DLP 的 `infoTypes`） | `entities`、`visual` | 採用 |
| 每個發現有可能性分數，可設門檻（DLP 的 `minLikelihood`） | 規則只有中或不中 | 缺口：不能用門檻在多塗和漏塗之間調整 |
| 固定格式、檢查碼、上下文詞並用（Presidio、DLP） | 樣式、檢查碼、欄位標籤 | 採用 |
| 用具名實體辨識找姓名（DLP 的 `PERSON_NAME`、Presidio） | Apple 裝置端模型和標籤規則並用 | 採用，限有這個模型的 Mac |
| 自訂偵測器與清單（DLP 的 custom infoTypes、Presidio 的 allow／deny list） | 啟動時載入的規則檔 | 部分採用：沒有請求層級的清單 |
| 臺灣專屬類型（DLP 清單查到身分證字號與護照） | 另有居留證、健保卡、帳號、臺灣電話與地址 | 為本地單據自建 |
| 輸出保留原文件結構（Azure 的文件 PII） | PDF 一律重建成圖片 | 不採用：寧可失去可選取的文字，也不留藏在底下的內容 |
| 雲端服務處理 | 全部在本機 | 不採用：資料不離開這台機器 |
| 明說不保證找得到全部（Presidio、DLP） | 同樣不保證 | 重要的頁面要人工複核 |

## 失敗模型與隱私

- **失敗時關閉。** OCR 服務或 Apple Vision 沒能做完就回 503（附 `Retry-After`），辨識結果不屬於這張影像就回 502，兩種情況都沒有影像。服務不會回一張比要求塗得少的影像。
- **回應不帶個資。** `findings` 只有類型、來源與框。OCR 客戶端的錯誤可能引用頁面上的一行，所以服務換成固定的一句話，並從 traceback 裡拿掉原始內容；那一段正是從 worker 程序傳過來的。
- **留存的東西不帶個資。** 不寫入磁碟，也不記錄頁面與 findings；閘道只留用量與狀態。
- **只收內嵌圖片。** 服務不抓網址。

## 驗證

```bash
uv run --locked --project services/redact python -m unittest discover -s services/redact/tests
python3 services/redact/smoke.py
```

單元測試不需要模型：辨識結果是假的，所以能在 CI 與 Mac 上的 `scripts/test.sh` 跑。涵蓋每個偵測器的正反例、塗的動作（含橫躺的文字與 EXIF 方向）、表格線保留與 JPEG 漣漪的清除、帶著刻意放進去的文字層與中繼資料的 PDF 往返、各種上限、錯誤對應，以及回應與 traceback 裡不出現機密值。煙霧測試需要服務在跑，送一張影像與一份 PDF。CI 的 install 工作會經閘道送一張影像與一份 PDF。

2026-12-21 在開發用的 Mac 上以真實模型檢查：

| 檢查 | 結果 |
| :--- | :--- |
| 一頁有姓名與三個地址，用 `pp-ocr` 讀 | 姓名與三個地址整段塗掉，標籤保持可讀，送貨單編號沒動；結果用 `dry_run` 再讀什麼都找不到；約一秒 |
| 產生的頁面：有表格，值寫在線下 2 到 3 個像素的地方（不經 OCR，辨識結果由字型算出），兩種填法、有無 JPEG 壓縮各擦一次 | 框穿過的線，被切掉的像素從約 305 降到 0；線另一邊的格子沒有被蓋到。JPEG 品質 75、`pad` 4 時，框外比沒有那個值的頁面偏離超過 12 個等級的像素從 25 降到 1（`pad` 為 0 時從 99 降到 25）。顆粒 8、品質 60 的紙張沒有變：漣漪小於顆粒，這是刻意的 |
| 一張 12 列、表格式的表單，紙張有顆粒與斜紋防偽底紋，另有一顆紅章：姓名、身分證字號、居留證、護照、健保卡、手機、Email、地址，用 `fill: background` 擦除 | 八種資料與印章都擦掉，每一格都像沒填過，底紋延續過去，表格線與標籤原封不動；公司統一編號、金額、日期都保留；結果再讀一次什麼都找不到。頁面上的照片版面模型沒有認出來，所以還在 |
| 一份兩頁、有文字層與作者的 PDF，內含姓名、身分證字號、電話、Email、帳號 | 全部塗掉；輸出兩頁，沒有文字層、沒有作者，位元組裡找不到任何個資；約三秒 |
| 轉 90° 的頁面，與帶 `/Rotate` 的 PDF 頁面 | 塗在對的位置，頁面大小不變 |
| 一顆方形與一顆圓形紅章 | 都被 `red_seal` 塗掉，用沒有版面模型的 `apple-vision` 也一樣。同一頁照片的一個偏紅角落也被塗掉了：就是上面寫的限制 |
| 21 頁、損壞的 PDF、OCR 服務停掉 | 413、400、503；每一種都沒有輸出檔 |
| 兩個服務的日誌 | 沒有任何測試用的值 |

找一頁的表格線，在 1240x1754 要 20 毫秒、1654x2339 要 32 毫秒、2480x3508 像素要 98 毫秒。下面那張 12 列的表單有底紋、漸層與印章（沒有 OCR 服務在跑，辨識結果由字型算出），結果和找表格線之前逐個像素相同：值離線都很遠。

擦除一整頁 A4（200 dpi）上十二個框花 0.14 秒，另加讀取的時間，讀取是一頁約兩秒裡的大部分。

還沒檢查的：手寫內容（手寫的姓名與簽名到底讀不讀得出來、找不找得到）；`hybrid-ocr`（模型需授權下載，那台機器上沒有）、真實照片裡的人臉，以及整整 20 頁的 PDF。經閘道送 PDF 由 CI 的 install 工作檢查（2026-12-22 在 `main` 通過）。

### 召回率

2026-12-26 在伺服器上開啟模型重量同一組頁面：`name` 的 recall 由 33.3 % 變成 100 %（72／72），框仍然全部落在個資上，該保留的欄位沒被碰到。只量文字的 `evaluate_names.py` 在 172 個姓名中找到 167 個，35 段沒有姓名的文字沒有誤塗。下表是之前只用規則的結果。

上面是功能檢查，不是偵測品質的數字。[Presidio 的評估方式](https://presidio.dataprivacystack.org/evaluation/)量 precision、recall 與 F-beta，認為個資偵測的 recall 比 precision 重要，建議 β＝2。`services/redact/evaluate.py` 照這個量法，在產生的頁面上量（`score` 需要 OCR 與去識別化服務在跑）：

```bash
uv run --locked --project services/redact python services/redact/evaluate.py generate --out var/redact-eval
uv run --locked --project services/redact python services/redact/evaluate.py score var/redact-eval/labels.jsonl
```

頁面是繁體中文、個資全部虛構：冒號欄位、表格、不寫標籤的句子三種版面，各有乾淨、掃描、低解析三種畫質，共 36 頁、432 個值。用 `dry_run` 跑完整流程（含 OCR），框蓋住一個值 99% 以上的筆畫才算找到。

2026-12-22 在開發用的 Mac 上的結果：

| 類型 | 值 | recall（`pp-ocr`） | F2（`pp-ocr`） | recall（`apple-vision`） |
| :--- | ---: | ---: | ---: | ---: |
| `card` | 36 | 100 % | 1.00 | 100 % |
| `email` | 36 | 100 % | 1.00 | 97.2 % |
| `phone` | 36 | 100 % | 1.00 | 100 % |
| `tw_id` | 36 | 100 % | 1.00 | 91.7 % |
| `arc` | 36 | 83.3 % | 0.86 | 83.3 % |
| `account` | 36 | 77.8 % | 0.81 | 77.8 % |
| `passport` | 36 | 72.2 % | 0.76 | 72.2 % |
| `health_card` | 36 | 66.7 % | 0.71 | 66.7 % |
| `address` | 72 | 50.0 % | 0.56 | 50.0 % |
| `name` | 72 | 33.3 % | 0.38 | 31.9 % |
| 全部 | 432 | 72.2 % | 0.76 | 71.1 % |

整體數字取決於難例放了多少，要看的是依情況拆開的結果（`pp-ocr`）：

| 情況 | 找到 |
| :--- | ---: |
| 值的前面是規則認得的標籤（冒號欄位或表格） | 240／240 |
| 沒有標籤，但有固定格式或檢查碼：身分證字號、新式居留證號、電話、Email、卡號、含路名的地址 | 66／66 |
| 沒有標籤，而規則靠標籤找：帳號、舊式居留證號、護照號碼、健保卡號 | 6／42，這 6 個是碰巧符合卡號或電話的格式 |
| 姓名寫在其他標籤後：負責人、承辦人、代表人、駕駛人、簽收人 | 0／24 |
| 句子裡的姓名 | 0／24 |
| 沒有路名的地址（鄉、村、號） | 0／36 |

沒有框是多塗的：每個框都落在個資上，216 個該保留的欄位（公司名稱、統一編號、金額、日期、訂單編號、重量）都沒被碰到。`apple-vision` 比 `pp-ocr` 多漏 5 個值，規則與頁面相同，差在讀取。

這些數字看得出規則缺哪裡，但**不是真實單據的召回率**：頁面是印刷體、劣化輕微，沒有手寫、印章壓字、照片或複雜版面。要量自己的文件，照 `evaluate.py` 開頭的格式寫 `labels.jsonl`。改規則或換模型時，recall 不能退步；門檻值等有真實頁面的評測集再定。

## 待決定的事

| 決定 | 需要什麼 |
| :--- | :--- |
| 沒有標籤的姓名：模型夠不夠 | 用真實版面與手寫的評測集量 Apple 模型；沒有模型的 Mac 仍是缺口 |
| 其他標籤後的姓名（負責人、承辦人等） | 在 `rules.toml` 的姓名規則加標籤，並確認標籤後不是姓名時（例如公司名稱）不會誤塗 |
| 沒有路名的地址 | 地址偵測支援鄉鎮、村里加門牌號 |
| 手寫簽名與照片 | 寬鬆授權的偵測器，以及含手寫與照片的評測頁面 |
| 白名單、黑名單、自訂規則 | 一個請求欄位，和存放它們的地方 |
| 超過頁數上限的文件 | 非同步的[文件 API](documents-api.md) 目前還不做去識別化 |
| 真實單據的評測集與門檻 | 版面與手寫接近實際文件的標註頁面；目前只量了產生的頁面，見[召回率](#召回率) |
| 可能性分數與門檻 | 每條規則給分數，請求可以設門檻 |
| 回應帶規則版本 | 內建與自訂規則檔的雜湊，複核時查得出用哪一版 |

## 出處

主流做法與法規查證於 2026-12-22，用之前請再看一次原文。

- [Google DLP：`image.redact`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.image/redact)
- [Google DLP：infoType 清單](https://docs.cloud.google.com/sensitive-data-protection/docs/infotypes-reference)
- [Google DLP：`content.deidentify`](https://docs.cloud.google.com/sensitive-data-protection/docs/reference/rest/v2/projects.content/deidentify)
- [Presidio：Image Redactor](https://presidio.dataprivacystack.org/image-redactor/)
- [Presidio：評估](https://presidio.dataprivacystack.org/evaluation/)
- [Azure：PII 偵測](https://learn.microsoft.com/en-us/azure/ai-services/language-service/personally-identifiable-information/overview)
- [NIST SP 800-188](https://csrc.nist.gov/pubs/sp/800/188/final)
- [個資法施行細則](https://law.moj.gov.tw/LawClass/LawAll.aspx?pcode=I0050022)
