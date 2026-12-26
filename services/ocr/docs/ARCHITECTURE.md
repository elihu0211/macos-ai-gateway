# 繁體中文雙讀 OCR 系統架構

給要部署、調整或微調這套系統的人。它在 Apple Silicon 上以 CPU 讀繁體中文印刷與手寫文件：每一行由兩個 CTC 辨識器各讀一次，只有兩邊喊不定的行才交給語言模型解碼器當第三讀。服務介面與安裝見 [OCR models](../../../docs/zh-TW/ocr-models.md) 與 [Getting started](../../../docs/zh-TW/getting-started.md)。

## 1. 選定的架構與依據

同一批 113 張合成測試圖（手寫、直書、字型、整頁、相連字、低解析度、混排、表單、蓋章），量測於 M4 Pro（2026-12）：

| 架構 | 平均 CER | 表單／蓋章欄位（各 36） | 免覆核行（其中讀錯） |
| --- | ---: | ---: | ---: |
| Apple Vision | 27.97 % | 30／23 | 無逐行標記 |
| PP-OCRv6 單讀 | 5.65 % | 33／27 | 無逐行標記 |
| SikaDeer-Flash 官方管線（傳統切行） | 18.98 % | 30／23 | 無逐行標記 |
| 完整版 SikaDeer-OCR 讀整頁 | 3.99 % | **7／2** | 無逐行標記 |
| 整頁分流（雙讀，難頁整頁改用完整版） | 3.78 % | 35／28 | 64 %（0 %） |
| 雙讀（完全不用語言模型） | 5.03 % | 35／28 | 64 %（0 %） |
| **雙讀＋爭議行由解碼器第三讀（採用）** | **4.14 %** | **36／30** | **77 %（0 %）** |

- 偵測沿用 PP-OCRv6：Flash 官方管線（傳統切行、單讀）在手寫上的錯誤率是 38 %。
- 完整版讀整頁的平均錯誤率最低一檔，但純文字模式讀表單只對得上 7 個欄位值。
- 逐行升級保留每一行的框與覆核標記。

表中是離線比較的結果。採用的架構接成服務後量得 4.21 %、36／30、78 %（0 %），解碼器只看 352 行中的 66 行（19 %）。以上量測時爭議行全部送第三讀，附和任一讀法就定案；現行只送中文為主的行，與 PP-OCRv6 相同才定案，近期量測見 [OCR 實測](../../../docs/zh-TW/ocr-evaluation.md)。

這些數字只能拿來排序架構，不能當成你的文件上的準確率，理由見〈限制〉。用自己的資料重量：

```bash
services/ocr/.venv/bin/python services/ocr/src/evaluate.py labels.jsonl --full-page
```

### 與原始規格不同處

| 規格 | 實作 | 原因 |
| --- | --- | --- |
| 零 LLM | 兩個主讀取器零 LLM；爭議行交給完整版解碼器；`full.escalate: false` 可整個關閉 | 覆核行從 36 % 降到 23 %，且沒有多出錯讀 |
| 移除 `markdown`／`json`／`kv` | 保留：`markdown`、`json` 用版面與表格模型組合辨識出的行，`kv` 走完整版整頁 | 版面與表格不需要語言模型，且完整版輸出的 Markdown 沒有表格結構（[實測](../../../docs/zh-TW/ocr-evaluation.md#表格與方向markdown)）；欄位抽取仍需要語言模型 |
| 爭議行都第三讀 | 只送中文為主的行 | 生成式模型在編號與數字上會改字，沒有標記的錯行因此變多（[實測](../../../docs/zh-TW/ocr-evaluation.md#第三讀只看中文行)） |
| 第三讀附和任一讀法就定案，都不同時採用第三讀 | 只有與 PP-OCRv6 相同才定案，第三讀的文字不進結果 | 只附和 Flash 時六成的行有錯；都不同時，第三讀離標準答案比雙讀結果更遠（[實測](../../../docs/zh-TW/ocr-evaluation.md#第三讀只用來確認-pp-ocrv6)） |
| 兩讀都用高度 48 px | PP-OCRv6 固定 48；Flash 保留裁切原高（`b_height: 0`） | 壓到 48 時出現免覆核卻讀錯的行 |
| 自適應二值化與去噪 | 有實作，預設關閉 | 見下表 |
| 一頁當成一張紙，只有正的與直書的行 | 先分開疊放的單據與便利貼，由下往上的側躺行轉正 | 真實單據常疊著掃、貼便利貼；原本兩張的字會接成一行，側躺字讀成亂碼 |
| 只辨識，不看內容對不對 | 用規則核對金額與日期，不一致就待覆核 | 兩讀可能讀成同一個錯字，算式與大寫金額是獨立的第三個依據；只警告、不改值 |
| （規格沒有） | 色階拉滿、小字看近或放大、依找到的行轉正，預設開啟；每頁回報影像品質 | 太淡或太暗的頁面原本一行都找不到，行高 10 像素的頁面不放大時錯字是兩倍，長頁上的小字縮小後找不到行，斜放 20 度以上的翻拍比掃描多錯 26 個百分點（[實測](../../../docs/zh-TW/ocr-evaluation.md#影像品質)） |

前處理各步驟的平均 CER（%，整頁、混排、手寫與字型圖，雙讀）：

| 設定 | 原圖 | 旋轉 6° | 單側陰影 | 高斯雜訊 |
| --- | ---: | ---: | ---: | ---: |
| 不處理／只做傾斜校正 | 0.66 | 0.71 | 0.81 | 0.71 |
| 加中值濾波 | 0.81 | 0.76 | 0.76 | 0.66 |
| 加 NL-means | 0.86 | 0.61 | 0.81 | 0.66 |
| 加自適應二值化 | 1.21 | 0.96 | 0.86 | 97.93 |

二值化在雜訊圖上會毀掉整頁；去噪互有勝負；偵測框本身可旋轉，所以 6 度的傾斜校正量不出差異（仍開著，供閱讀順序使用）。斜得更多的翻拍就不同了：行讀得出來，順序是亂的，要照偵測到的行轉正（[實測](../../../docs/zh-TW/ocr-evaluation.md#影像品質)）。

## 2. 端到端資料流

```mermaid
---
config:
  look: neo
---
flowchart TB
  IMG["影像"]
  subgraph prep["前處理"]
    direction LR
    X["pixels.py<br/>任何影像 → RGB 8 位元"] --> O["orientation.py<br/>整頁轉正"] --> P["pipeline/preprocess/<br/>可插拔前處理管線：色階、解析度、傾斜校正<br/>字太小就看近或放大<br/>斜放的頁面依行轉正"] --> G["regions.py<br/>分開單據與便利貼"] --> D["detector.py<br/>各區找行框、透視拉正"] --> S["stamps.py<br/>去掉壓在字上的紅章，藍章下的行標出"] --> UP["dual_read_engine.py<br/>側躺行轉正"]
  end
  subgraph read["逐行雙讀：CTC、不生成文字"]
    direction LR
    A["Reader A<br/>PP-OCRv6 rec<br/>CPU，可選 CoreML GPU"] --> ARB{{"arbiter.py"}}
    B["Reader B<br/>SikaDeer-Flash<br/>CPU，可選 MPS BF16"] --> ARB
  end
  T["完整版解碼器（GPU）<br/>只看這行裁圖"]
  OUT["文字與覆核標記<br/>每行框、信心度、讀法<br/>quality.py：這一頁好不好讀"]
  ST["structure.py<br/>逐張單據組合版面與表格"]
  CK["checks.py<br/>核對金額與日期"]
  FULL["完整版（GPU）<br/>轉正後讀整頁"]
  IMG -->|"pp-ocr、hybrid-ocr"| prep
  IMG -->|"kv、sikadeer-ocr"| FULL
  prep --> read
  read -->|"定案或不送第三讀"| OUT
  read -->|"中文爭議行"| T
  T --> OUT
  OUT -->|"markdown、json"| ST
  ST --> CK
  style prep fill:transparent,stroke:#64748b,stroke-width:1.5px
  style read fill:transparent,stroke:#3b82f6,stroke-width:1.5px
```

影像先變成管線讀的頁面（`pixels.py`）：透明的部分鋪上紙色，白字就鋪黑；超過 8 位元的灰階依實際用到的位元數降到 8 位元；EXIF 方向先套用。Pillow 自己的 `convert("RGB")` 會把透明底的黑字變成全黑、把 16 位元的掃描變成全白。只用到 256 階中一小段的頁面（褪色的影本、光線不足的照片）先把色階拉滿（`full_range`，Apple Vision 讀的頁面也是），偵測模型看到的行高中位數低於 12 像素的頁面再偵測一次（`enlarge_below`）：大頁面改照原尺寸分塊看，已經照原尺寸看的頁面放大；偵測到的行還斜 3 度以上的頁面，照行的角度再轉正一次（`deskew`），斜放著拍的紙因此讀得出順序；每頁量出的[影像品質](../../../docs/zh-TW/ocr-evaluation.md#影像品質)放在結果的 `quality`，量的是原圖，門檻依讀這一頁的引擎而定。整頁方向只有 0／90／180／270 四種，偵測到的文字框不足 3 個就不轉；分類模型沒把握時，改看有文字的範圍再問一次。壓在上面的單據與便利貼先分開，各區分開偵測，一行字不會跨過兩張紙。去噪與二值化有實作、預設關閉。有紅章壓在行上時，去掉章後再偵測一次，只換掉被壓到的行；藍章不去掉，章下的行仍標出（[做法與實測](../../../docs/zh-TW/ocr-models.md#印章壓到的字)）。行距窄到框縱橫黏成一片時，把頁面壓窄再偵測一次，只換掉那一片；`direction.py` 再把讀到的字照橫、直各接一次，用 macOS 內建的斷詞看哪個方向成詞，方向錯的行重新裁、重新讀；每張單據與便利貼各自判斷，側躺行不參與（[做法與實測](../../../docs/zh-TW/ocr-evaluation.md#行距很窄的頁面)）。每一行都先由兩個不生成文字的辨識器讀過，語言模型只碰中文爭議行與欄位抽取，Markdown 與 JSON 的每個字都來自辨識出的行。分開單據與便利貼、核對金額與日期都沒有開關，也不用語言模型。

### 服務行程

```mermaid
---
config:
  look: neo
---
flowchart LR
    gw["LiteLLM<br/>:4000"] --> api["worker.py :8001<br/>HTTP、排隊<br/>仲裁收尾"]
    subgraph pools["行程池"]
        direction TB
        f["fast ×4：CPU<br/>Apple Vision、PP-OCRv6<br/>版面與表格"] ~~~ d["dual ×2：CPU<br/>偵測＋兩個讀取器"] ~~~ u["full ×1：GPU（mps）<br/>SikaDeer-OCR"]
    end
    api --> pools
  style pools fill:transparent,stroke:#2a7de1,stroke-width:1.5px
```

`OCR_COREML=true` 時，`fast` 與 `dual` 把偵測、Reader A（CoreML）與 Reader B（SikaDeer-Flash，PyTorch MPS BF16）交給同一個持有 GPU 模型的推論行程（第 6 節），各工作行程保留 CPU ONNX session 作為退路。三個行程池讓快的工作不必排在慢的後面。`full` 佇列滿或行程當掉時，`hybrid-ocr` 不回錯誤，直接回雙讀結果並保留覆核標記。

## 3. 模型與權重拆解

### 3.1 從完整版剔除解碼器

```mermaid
---
config:
  look: neo
---
flowchart TB
    subgraph full["SikaDeer-OCR 12.2 億參數"]
        direction LR
        enc["encoder.*<br/>8,700 萬"] ~~~ ctc["ctc.*<br/>800 萬"] ~~~ proj["projector.*<br/>700 萬"] ~~~ llm["llm.*（Barbet）<br/>11.2 億"]
    end
    subgraph flash["SikaDeer-Flash-OCR 9,500 萬參數"]
        direction LR
        enc2["encoder.*"] ~~~ ctc2["ctc.*"]
    end
    full -->|"只取 encoder.* 與 ctc.*"| flash
  style full fill:transparent,stroke:#888888,stroke-width:1.5px
  style flash fill:transparent,stroke:#2a7de1,stroke-width:1.5px
```

Flash 的權重就是完整版的 `encoder.*` 與 `ctc.*`，沒有投影層與 Barbet。`dual` 行程只載入 Flash，任何情況都不讀 `llm.*` 或 `projector.*`。

| 模型 | 角色 | 參數 | 檔案 | 執行環境 |
| --- | --- | ---: | --- | --- |
| PP-OCRv6 medium det | 偵測 | 1,550 萬 | ONNX 62 MB | ONNX Runtime CoreML GPU（預設開啟，`OCR_COREML=false` 改用 CPU） |
| PP-OCRv6 medium rec | Reader A | 1,900 萬 | ONNX 77 MB | ONNX Runtime CoreML GPU（預設開啟，`OCR_COREML=false` 改用 CPU） |
| SikaDeer-Flash-OCR | Reader B | 9,500 萬 | int8 ONNX 130 MB（或 safetensors / FP32 380 MB） | ONNX Runtime CPU（`OCR_COREML=true` 可走單一推論行程的 PyTorch MPS BF16） |
| SikaDeer-OCR | 第三讀、欄位抽取 | 12.2 億 | 2.3 GB | PyTorch GPU（`mps`），沒有時用 CPU |
| PP-LCNet_x1_0_doc_ori | 整頁方向 | — | ONNX 7 MB | ONNX Runtime CPU |
| PP-DocLayoutV3 | 版面區塊 | — | ONNX 128 MB | ONNX Runtime CPU |
| SLANet_plus | 無框線表格的格子 | — | ONNX 8 MB | ONNX Runtime CPU |

授權：PP-OCRv6 與兩個 SikaDeer 模型都是 Apache 2.0；SikaDeer 兩個模型在 Hugging Face 要先填表同意可接受使用政策。

### 3.2 張量維度

PP-OCRv6 偵測：

```
image  [1, 3, H, W]        長邊 ≤ 2048（要看得更大的頁面分塊）、邊長為 32 的倍數、ImageNet 正規化
  └─▶ LCNetV4 + RepLKFPN
prob   [1, 1, H, W]        每個像素是文字的機率
  └─▶ 門檻 0.2 → 輪廓 → 框分數 ≥ 0.45 → unclip 1.4 → 四點多邊形
```

Reader A（PP-OCRv6 辨識）：

```
line   [B, 3, 48, W]       高固定 48、寬依長寬比、值域 [-1, 1]
  └─▶ LCNetV4 + LightSVTR
序列   T = W / 8
  └─▶ 詞表投影
probs  [B, T, 18710]       18,708 個字元＋blank＋空格
  └─▶ greedy CTC：取 argmax → 合併重複 → 去掉 blank；每字取最高機率
```

每行的輸入寬度只由自己決定：縮放後的寬度，不足 320 補到 320（官方前處理的寬度）。補白的多寡會改變讀法，所以不補到同批最寬的一行；PaddleX 與舊版那樣做，同一行會因為同頁的其他行而讀出不同的字。在 CPU 上一次呼叫只讀一行（`a_batch: 1`）、用一條執行緒，同時進行 `reader_a_threads` 次呼叫：這個模型把幾行放進同一批時，每行花的時間約是單獨讀的 5 倍（[量測](../../../docs/zh-TW/architecture.md#推論完整版用-gpu其餘用-cpu)）。`a_batch` 大於 1 時，只有寬度相同的行才同批。

Reader B（SikaDeer-Flash）：

```
image  [1, 3, H, W]        短邊 ≥ 48、長邊 ≤ 1280、面積 ≤ 768×768、白底補到 32 的倍數
  └─▶ ConvNeXt stem（64/128/256）＋12 層 Transformer（768 維）
feats  [1, H/16, W/16, 768]
  └─▶ CTC 頭：沿短軸平均 → [W/16, 768]
  └─▶ 線性層每欄展開 2 個 frame → [W/8, 512] → LayerNorm、GELU
logp   [1, T = W/8, 13245]  13,244 個字元＋blank（直書時沿另一軸，T = H/8）
  └─▶ greedy CTC，同上
```

第三讀（完整版）：同一個編碼器的特徵 → projector → Barbet 1B（Mamba2＋attention）逐字生成，直到結束符號。達到長度上限或重複迴圈的輸出會丟棄。

超寬的行（寬度超過高度的 40 倍，Flash 為 25 倍）在墨跡最少的欄切段分讀再接回，避免被縮到筆畫糊掉。

## 4. 雙讀仲裁

```mermaid
---
config:
  look: neo
---
stateDiagram-v2
    [*] --> Align
    state "字元對齊（Levenshtein）" as Align
    state "一致 agreed" as Agreed
    state "比分" as Score
    state "已定案 resolved" as Resolved
    state "爭議 review" as Review
    state "解碼器第三讀" as Third
    state "標記 ⟦甲|乙⟧" as Marked

    Align --> Agreed: 全部相同
    Align --> Score: 有差異片段
    Score --> Resolved: 分差 ≥ 0.2 且勝方信心 ≥ 0.9
    Score --> Review: 分不出，或只有一邊讀到字
    Review --> Third: 中文行、有模型、佇列有位
    Review --> Marked: 否則
    Third --> Resolved: 等於 A（PP-OCRv6）
    Third --> Marked: 其他（保留雙讀標記）
    Agreed --> [*]
    Resolved --> [*]
    Marked --> [*]
```

只有「兩讀一致」、「分得出勝負」或「第三讀與 PP-OCRv6 相同」才不標記。

| 規則 | 內容 |
| --- | --- |
| 相同的定義 | NFKC 正規化後相同即一致（全形半形、空格不算差異） |
| 片段信心 | 片段內最低的逐字 CTC softmax 機率 |
| 比分 | 信心＋0.2 × 常用字占比；含簡體專用字再減 1.0 |
| 常用字表 | `config/tw_common_chars.txt`：Big5 常用字區 5,401 字（源自教育部常用字，非 4,808 字標準表本身） |
| 只有一邊讀到 | 一律爭議，沒有可比較的對象 |
| 第三讀 | 與 PP-OCRv6 相同才定案；含禁字，或只要繁體時含簡體字，不採計，也不回傳它的文字 |

輸出標記：雙讀爭議是 `重量2⟦3|8⟧0公斤`（左 PP-OCRv6、右 Flash）。第三讀的文字只放在 `readings.sikadeer_decoder`。

## 5. 目錄結構與模組職責

```
services/ocr/
├── config/
│   ├── ocr_config.yaml          模型路徑、行程與執行緒、門檻
│   └── tw_common_chars.txt      繁體常用字
├── docs/ARCHITECTURE.md         本文件
├── src/
│   ├── config.py                讀設定；不認得的鍵直接報錯
│   ├── pipeline/
│   │   ├── pixels.py            任何影像模式 → 直立、RGB、8 位元、鋪在紙上的頁面
│   │   ├── orientation.py       整頁方向
│   │   ├── preprocess/          可插拔前處理管線（色階、轉正、解析度、小字看近或放大、依行轉正、去噪、二值化、品質閘門；座標可換回原圖）
│   │   ├── quality.py           影像品質：字太小、模糊、太淡、太暗、雜訊、字被切掉
│   │   ├── regions.py           把頁面分成單據與便利貼，各區分開偵測
│   │   ├── sheets.py            找出壓在別張上面的單據
│   │   ├── notes.py             找出便利貼
│   │   ├── detector.py          偵測（大頁面可分塊看）、透視拉正、空白過濾、超寬切段
│   │   ├── stamps.py            找出壓在深色字上的紅章與藍章；紅章去掉墨並換掉被壓到的行，藍章下的行標出。也找出頁面上的每個章
│   │   ├── reread.py            章下沒把握的行換個寬度再讀，取多數
│   │   ├── direction.py         行距和字距差不多時，用詞決定橫排或直排
│   │   ├── layout.py            閱讀順序：逐張單據，便利貼最後
│   │   ├── structure.py         版面區塊、表格格子、Markdown
│   │   ├── form_fields.py       表單欄位：表格的標籤與右邊那格、「標籤：內容」的行
│   │   ├── stamp_check.py       指定的欄位有沒有蓋章
│   │   ├── labels.py            呼叫端給的標籤與頁面上的標籤是不是同一個
│   │   ├── checks.py            核對金額與日期（只用標準函式庫）
│   │   ├── arbiter.py           對齊、比分、第三讀（只用標準函式庫）
│   │   └── dual_read_engine.py  主控管線
│   ├── recognizers/
│   │   ├── base.py              逐字信心度與 CTC 解碼
│   │   ├── ppocr_v6_reader.py   Reader A
│   │   ├── sikadeer_flash_reader.py  Reader B（ONNX 或 PyTorch）
│   │   └── sikadeer_full_reader.py   第三讀、欄位抽取與整頁讀取
│   ├── trainer_ctc.py           CTC 微調
│   └── evaluate.py              用自己的資料比較架構；`--quality` 對照影像品質與錯誤率
├── worker.py                    HTTP 介面與行程池
├── mistral.py                   /v1/ocr 的請求與回應，格式同 Mistral OCR API
├── annotation.py                照呼叫端的 JSON Schema 把欄位填成一個物件
├── jobs.py                      各行程池執行的工作
├── vision.py                    影像解碼與 Apple Vision（綁 CPU）
├── fetch.sh                     下載固定版本的模型並核對雜湊
└── run.sh
```

不經服務直接用管線：

```python
from config import load_config
from pipeline.dual_read_engine import DualReadEngine
from recognizers.sikadeer_full_reader import SikaDeerFullReader

config = load_config()
full = SikaDeerFullReader(config.models.sikadeer_full, config.full.device, config.full.threads)
result = DualReadEngine(config, full.read_lines).read(rgb)
```

`rgb` 是 `uint8` 的 H×W×3 陣列；`PYTHONPATH` 要含 `services/ocr/src` 與 `lib`。第二個參數省略就是完全不用語言模型。

## 6. Mac 48 GB 的 CPU 執行緒與記憶體

### 行程與執行緒

| 行程池 | 行程數（預設） | 每行程執行緒 | 依據 |
| --- | --- | --- | --- |
| fast | GPU 預設依核心與記憶體計算（M5 Max 48 GB：`8`） | 偵測 4、A 4（GPU 模式下 `rec_batch: 4`） | 短工作，多行程提高吞吐 |
| dual | GPU 模式下每 3 核心 1 個（M5 Max 48 GB：`6`） | 偵測 4、A 4、B 4（GPU 推論合併上限 `MERGE_LINES: 64`） | 偵測與兩讀皆走 GPU 推論行程，釋放 CPU 核心 |
| full | ≥ 48 GB 自動為 `2`（`OCR_FULL_WORKERS` 可覆寫），其餘為 `1` | PyTorch 8（CPU 備援） | 48 GB 統一記憶體可同時駐留兩份 MPS 完整版（`kv` / `sikadeer-ocr` 併發）；等待中的爭議行併批上限 `OCR_BATCH_LINES: 64` |

核心不含節能核心，行程數另受記憶體限制；`fast` 與 `dual` 共用核心，誰有工作給誰，見[架構文件](../../../docs/zh-TW/architecture.md#兩個行程池共用核心)。

單一行程中，三組執行緒各設 1、2、4 時，每張圖 0.67、0.40、0.28 秒。18 核的 M5 Max 上，9＋4 個行程各改用 2 條執行緒沒有更快；關掉 ONNX Runtime 的 KleidiAI（`mlas.disable_kleidiai`）時 `pp-ocr` 慢約 12 %，Flash 讀出的文字也會不同，所以保持開啟（查證於 2026-12）。

### ONNX Runtime 與 PyTorch 設定

```python
options = onnxruntime.SessionOptions()
options.intra_op_num_threads = threads
options.inter_op_num_threads = 1
options.execution_mode = onnxruntime.ExecutionMode.ORT_SEQUENTIAL
options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
options.enable_cpu_mem_arena = False
options.add_session_config_entry("session.intra_op.allow_spinning", "0")
session = onnxruntime.InferenceSession(path, options, providers=["CPUExecutionProvider"])
```

- `allow_spinning = 0`：多行程並存時，閒置執行緒不可空轉占核心。
- `enable_cpu_mem_arena = False`：ONNX Runtime 不留用過的記憶體。macOS 的 malloc 自己也會留，而且算在程序的用量裡，所以 `worker.py` 替工作程序設 `MallocLargeCache=0`。
- 偵測、Reader A 與 Reader B（SikaDeer-Flash）預設在 GPU 上跑（針對 Mac Studio M5 Max 48 GB 伺服器調校，`OCR_COREML=false` 可關閉；`det_shapes: []` 讓偵測留在 CPU）：**一個推論行程**（`pipeline/inference.py`）持有全部 CoreML session 與 Flash MPS 模型，每個 session 與 Flash 各自一條執行緒（互不阻塞），工作行程只做前後處理。Flash 直接讀取 `models/sikadeer-flash-ocr/model.safetensors`，不存在時自動沿用 `models/sikadeer-ocr/model.safetensors` 的 `encoder.*` 與 `ctc.*` 權重（免額外下載），以 PyTorch MPS BF16 推論並於每次呼叫後釋放快取；等候中的多個小型 Flash 請求會自動合併進單次 forward pass（`read_together`，上限 64 行，各自套用自己的 `banned` 遮罩；大面積裁切仍單獨執行）；偵測輸入、文字行與 Flash 批次皆經共享記憶體送過去，控制訊息走 Unix socket（金鑰是行程家族的 `authkey`）。文字行與 Flash 在推論端取每格的最大類別與機率才送回（原始機率太大）。已經在等同一寬度的辨識請求併進同幾次推論，不為了湊批而等待（上限 `MERGE_LINES: 64` 行，CoreML `rec_batch: 4`）。`ModelFormat=MLProgram`、`MLComputeUnits=CPUAndGPU`，用 `add_free_dimension_override_by_name` 把自由維度固定成清單裡的形狀，每個形狀一個 session、一個 `ModelCacheDirectory`（`var/coreml/<模型指紋>-<形狀>`；ONNX Runtime 的快取鍵不含固定的維度，不能共用），建完才寫 `.complete`，被中斷的資料夾下次清掉重建。輸入補到容得下它的最小形狀（偵測與讀取器都補 0，Reader A 一次讀 `rec_batch` 行，只有落在同一個形狀的行才同批），輸出再切回原大小。推論行程死掉由服務重啟（退避到 60 秒），單次推論超過 120 秒自行退出。沒有形狀容得下、session 建不起來、MPS 不可用或缺權重、執行失敗、推論行程不在、`OCR_COREML=false` 都走工作行程自己的 CPU session。工作行程的共享記憶體由推論端讀它的那個執行緒在請求處理完後才關閉：numpy 陣列擋不住關閉，提早關會讓推論行程 segfault。在 M4 Pro 本機驗證（2026-12-24）：`samples/hello.png` 單圖 `DualReadEngine` 326.3 ms（CPU 380.8 ms），輸出相同；16 行 batch 合成測試 Flash MPS BF16 為 70.8 ms（ONNX CPU 174.9 ms）。48 GB Mac Studio M5 Max 建議在 `settings.env` 設定 `OCR_COREML=true`。
- **多頁 PDF、批次吞吐與 `kv` 延遲最佳化**（M4 Pro 實測，2026-12-24）：
  - **單檔沙盒 PDF 重用快取**（`documents/render.py` `_PdfCache`）：每個工作行程快取一個已開啟的沙盒 `pdf.Document`（鍵為 `(path, mtime_ns, size, max_pixels)`，閒置 15 秒關閉、發生例外立刻丟棄重建、`atexit` 清理），保留每檔沙盒隔離與記憶體／逾時上限。10 頁 200 DPI 合成 PDF 渲染由 595.1 ms（59.5 ms/頁）降至 **148.4 ms（14.8 ms/頁，4.01×）**。
  - **單次解碼 `pp-ocr`＋版面／表格**（`jobs.pp_ocr_described`）：`markdown`／`json` 只渲染並解碼頁面一次，免除二次 `jobs.describe` 讀圖。
  - **非同步 `dual` 排程器**：`Scheduler` 的 `dual` runner 由 `WORKERS["dual"] + 1` 提高為 `WORKERS["dual"] * 2`，讓已完成第一讀的頁面在等候 `full` 第三讀或 `fast` 版面組合時，不致讓 `dual` 工作行程空轉。`first_pass` 若側躺／方向校正後無新增裁切行，也跳過空的二次 `reader_b.read` 呼叫。
  - **並行快速 `kv` 路徑**：`jobs.orientation()` 改傳入 `config.coreml` 共用 GPU 偵測；有 `ppocr` 時，`kv` 同步並發 `full`（`jobs.read_kv_fast`，只跑一次 `llm_read("kv")`）與 `fast`（`jobs.pp_ocr_lines`），再以純標準函式庫 `verify_kv_lines` 核對欄位（免在 HTTP 行程匯入 `torch`，`fast` 過載或失敗自動退回 `read_kv_checked`）。6 欄位合成表單實測：M4 Pro 舊路徑 4,000.6 ms → 新路徑 **3,075.7 ms（1.30×，`pp_ocr_lines` 86.3 ms、`verify` 0.09 ms）**；**Mac Studio M5 Max 48 GB**（`115ea8e`，`fast × 8 / dual × 6 / full × 2`）實測：`kv` 單張 **1.76 s** / 併發 `c=2` **49.1 張/分**、`pp-ocr` A4 **466.1 頁/分**、`hybrid-ocr` A4 **196.4 頁/分**（單頁 `0.58 s`）、5 頁 PDF **1.77 s**、總 `phys_footprint` **20.91 → 22.19 GB（0.00M swap）**。
  - **原生 Swift + `libpdfium.dylib` PDF 沙盒**（`lib/aigw/pdfchild.swift`）：在進入 `sandbox_init` 前 `dlopen` 既有的 `libpdfium.dylib`（找不到自動退回 `PDFKit`，無編譯檔時退回 `pdfchild.py`），以 `vImageConvert_BGRA8888toRGB888` 輸出。10 頁 200 DPI 合成 PDF 實測（逐像素差 `0`）：M5 Max 48 GB（`6a6fe16`）冷開 `49.2 → 20.5 ms/頁`（**2.40×**），重用 `12.8 → 7.8 ms/頁`（**1.63×**，總計 **6.28×**）；M4 Pro 冷開 `68.2 → 25.5 ms/頁`（2.67×），重用 `16.6 → 9.3 ms/頁`（1.79×）。
  - **紅章 ROI 局部重偵測**（`stamps.separate(..., roi=True)`）：當頁面無疊放單據／便利貼且紅章與其壓到的行框合計面積 `< 55%` 頁面時，去紅章後僅裁 ROI 局部重偵測並映射回整頁座標。A4 蓋章頁實測（M4 Pro）：`1,080.7 → 190.4 ms`（**5.67×**，保留全部 24 行）。
- 不用神經網路引擎：ONNX Runtime 保留 FP32，Core ML 不在其上跑 FP32（FP16 的 Reader A 更快也更省記憶體，但要多一個相依套件、試跑時卡住過一次，尚未採用；偵測沒有變快；Core AI 也試過，快不到 5 %）。同一個 session 內執行緒不增加吞吐（4 緒 204 行／秒，4 個 session 400，3 個行程約 820），所以靠增加行程擴充。
- `OMP_NUM_THREADS` 不需要設：PyTorch 的執行緒數由 `full.threads` 以 `torch.set_num_threads` 指定。
- 完整版預設 `device: auto`：有 `mps` 時用 BF16，逐行 0.24 秒、整頁 1.9 秒；在 CPU 用 FP32（BF16 在 CPU 上慢約 5 倍），逐行 0.70 秒、整頁 5.2 秒。

### 記憶體與速度

併發負載下各行程的記憶體峰值：

| 行程 | 峰值 |
| --- | ---: |
| full ×1 | CPU 6.4 GB，另一次 6.6 GB；GPU（`mps`）4.9 GB |
| dual | 各 2.4 GB；允許的最大頁面 2.9 GB |
| fast（含 `markdown`） | 各 2.1 GB；允許的最大頁面 2.7 GB |

開啟 Core ML（預設開啟，`OCR_COREML=false` 可關閉）時，推論行程峰值 8.9 GB，每個 `fast` 行程 1.5 GB（關閉時 1.9 GB）；用 `footprint` 量，RSS 看不到 GPU 記憶體。速度與四種設定的比較見[架構](../../../docs/zh-TW/architecture.md#推論完整版用-gpu其餘用-cpu)。表中是關閉時的數字：`dual` 與 `fast` 量測於 48 GB 的 M5 Max，讀 152 張手機翻拍與掃描；`full` 與本段其餘數字量測於 24 GB 的 M4 Pro（8 效能＋4 節能核心）。記憶體花在哪裡、全部加起來多少，見[架構](../../../docs/zh-TW/architecture.md#記憶體按峰值配)。

| 工作 | 耗時 |
| --- | --- |
| `hybrid-ocr` 單張測試圖 | 中位數 0.25 秒，平均 0.6 秒，最長 6 秒 |
| `hybrid-ocr` 整頁 A4，併發 | 每分鐘約 46 頁 |
| 完整版 `kv` 抽一張表單 | 約 14 秒 |

## 7. 限制

- **手寫樣本是合成的**：由公開字集的單字拼成，沒有真實連筆。最接近的「相連字」類，錯誤率仍有 27 %。Flash 官方也說明它不適合手寫照片。
- **門檻是在同一批測試圖上選的**，換文件類型要重新驗證。
- **第三讀會生成文字**：它可能寫出「應該是什麼」而不是「紙上是什麼」。所以它只用來確認 PP-OCRv6 的讀法，但兩者同錯仍可能發生：實測中這樣定案的行有 19 % 含錯字或錯標點。
- **兩讀一致不代表正確**：免覆核行在測試圖上沒有錯讀，但只有約 80 行的樣本，真實錯誤率的上限約 4 %。
- 公文、合約、醫療與法律文件仍需人工校對。

## 8. 微調

資料是一行一張的裁切圖，清單每行一筆：

```json
{"image": "crops/0001.png", "text": "第一條　本法所稱", "vertical": false}
```

SikaDeer-Flash 的 CTC 頭（預設只訓練 760 萬參數的頭部，`--part top`／`all` 放寬）：

```bash
FETCH_TRAINING=1 services/ocr/fetch.sh
```

```bash
services/ocr/.venv/bin/python services/ocr/src/trainer_ctc.py sikadeer --train train.jsonl --valid valid.jsonl --out models/my-flash
```

訓練完把 `models.sikadeer` 指向輸出資料夾、`recognizer.b_backend` 改 `torch`。

PP-OCRv6 的 ONNX 檔不能訓練。同一支程式可把資料轉成 PaddleOCR 的標註檔並列出訓練指令（這一段未實際訓練驗證）：

```bash
services/ocr/.venv/bin/python services/ocr/src/trainer_ctc.py ppocr --train train.jsonl --valid valid.jsonl --out runs/ppocr
```
