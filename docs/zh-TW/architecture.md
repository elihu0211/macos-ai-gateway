# 架構

給要維護或評估本閘道的人：元件怎麼接、請求怎麼走、為什麼這樣設計。各語言（Go、Rust、Swift、C++、Python）的最佳責任邊界與漸進重構路線見[各語言架構分工](language-architecture.md)；安裝步驟見[伺服器部署](deploy-server.md)，請求欄位見 [API](api.md)，設定值見[設定](configuration.md)。

## 完整流程

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph entry["入口"]
    direction LR
    C["呼叫端<br/>影像或 PDF"] --> CD["Caddy :4000<br/>邊緣分流、封鎖 /api/*"] --> BF["Bifrost (Go) :4001<br/>金鑰、ACL、CEL 路由"] --> W["OCR 服務 :8001<br/>拆頁、排隊"]
  end
  subgraph prep["前處理：pp-ocr、hybrid-ocr、auto-ocr"]
    direction LR
    O["整頁轉正：PP-LCNet<br/>翻拍的頁面攤平：UVDoc"] --> P["色階、解析度、傾斜<br/>字太小就看近或放大<br/>斜放的頁面依行轉正"] --> Q["分開疊放的<br/>單據與便利貼"] --> D["各區找行框<br/>PP-OCRv6 det"] --> K["去紅章、標出藍章<br/>側躺行轉正"]
  end
  subgraph read["每一行"]
    direction LR
    A["PP-OCRv6"] --> R{{"逐字仲裁"}}
    B["SikaDeer-Flash<br/>hybrid-ocr 才有"] --> R
  end
  T["第三讀<br/>SikaDeer-OCR<br/>只看這一行"]
  MK["標 ⟦…⟧<br/>人工覆核"]
  LINES["行文字與框"]
  S["逐張組合版面與表格<br/>PP-DocLayoutV3<br/>框線或 SLANet_plus"]
  CH["核對金額與日期<br/>規則，只警告"]
  INV["發票與收據的欄位、品項<br/>規則與 QR Code"]
  FULL["整頁轉正後<br/>SikaDeer-OCR<br/>讀整頁"]
  AV["Apple Vision"]
  VL["paddleocr-vl :8004 讀轉正後的整頁<br/>沒有完整回答就用 pp-ocr"]
  RES["回應"]
  entry --> prep --> read
  read -->|"一致或分得出"| LINES
  read -->|"中文爭議行"| T
  read -->|"編號、數字爭議行"| MK
  T -->|"與 PP-OCRv6 相同"| LINES
  T -->|"其他"| MK
  MK --> LINES
  LINES -->|"text"| RES
  LINES -->|"markdown、json"| S
  S --> CH --> RES
  LINES -->|"像發票或收據的頁"| INV --> RES
  entry -->|"sikadeer-ocr、kv"| FULL
  entry -->|"apple-vision"| AV
  FULL --> RES
  AV --> RES
  entry -->|"auto-ocr 模糊傳真頁"| VL
  LINES -->|"auto-ocr 難讀的頁"| VL
  VL -->|"整頁文字"| RES
  style entry fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style prep fill:transparent,stroke:#64748b,stroke-width:1.5px
  style read fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

每一行由兩個不生成文字的讀取器各讀一次，語言模型只看中文爭議行與整頁欄位抽取。`pp-ocr` 只有 PP-OCRv6 一讀，不仲裁，只有被印章壓到、被另一張紙蓋住，或數字對不上的行標示覆核。前處理的步驟每次都跑，沒有開關。`auto-ocr` 照 `pp-ocr` 讀，模糊傳真頁與讀不好的頁另把整頁交給 `paddleocr-vl`，條件與退回方式見[雙階段路由](#分層前處理編譯過的運算與多租戶公平佇列)。模組對照與仲裁規則見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)。

## 閘道與金鑰驗證架構（Bifrost + Caddy）

閘道由兩個本機程序組成（由 `gateway/bifrost/run.sh` 共同管理生命週期，無需 PostgreSQL 或 Python 代理層）：
- **Caddy 邊緣分流（`127.0.0.1:4000`）**：負責唯一公開介面、`/v1/documents/*`（含 tus 分段續傳）直通串流、標頭注入與封鎖管理端點。
- **Bifrost Go 閘道（`127.0.0.1:4001`）**：負責虛擬金鑰驗證、模型存取控制（ACL）、CEL 免前綴模型路由、斷線中止上游與零內文落盤（`disable_content_logging: true`）。

### 請求分流與標頭注入

```mermaid
flowchart LR
  CLI["呼叫端"] -->|"HTTP :4000"| CADDY["Caddy 邊緣分流 :4000"]
  CADDY -->|"/health/liveliness<br/>/health/readiness"| BFH["Bifrost /health :4001"]
  CADDY -->|"/v1/documents/*<br/>含 tus 上傳<br/>加 X-Gateway-Route: documents"| OCR["OCR 服務 :8001"]
  CADDY -->|"/v1/chat/completions<br/>/v1/models<br/>注入 x-bf-passthrough-extra-params<br/>x-bf-eh-* · 舊版 sk- 轉 sk-bf-"| BF["Bifrost :4001"]
  CADDY -->|"/api/* 與未列路徑"| DENY["404 Not Found"]
  BF -->|"model == pp-ocr / hybrid-ocr / ..."| OCR
  BF -->|"model == redact"| RED["去識別化服務 :8002"]
  BF -->|"model == paddleocr-vl / uzhi-ocr"| MLX["MLX OCR 服務 :8004"]
```

### 金鑰來源、ACL 與 `/v1/documents` 身分反查

```mermaid
sequenceDiagram
  autonumber
  participant KC as macOS Keychain<br/>(LITELLM_MASTER_KEY)
  participant KF as BIFROST_KEYS_FILE<br/>(0600 JSON)
  participant R as gateway/bifrost/render.py
  participant C as Caddy :4000
  participant B as Bifrost :4001
  participant O as OCR /v1/documents :8001

  Note over KC,R: 啟動時由 render.py 產生 var/bifrost/config.json (0600) 與 Caddyfile
  KC->>R: 讀主金鑰（全模型權限）
  KF->>R: 讀多把租戶金鑰與各自 models 白名單
  R->>B: 寫入 virtual_keys（強制 disable_content_logging）與 8 條 CEL routing_rules

  Note over C,B: 情境 A：Chat Completions（/v1/chat/completions）
  C->>C: 若 Bearer 非 sk-bf- 開頭，自動轉為 x-bf-vk: sk-bf-&lt;key&gt;
  C->>B: 轉送請求＋x-bf-passthrough-extra-params＋x-bf-eh-* 租戶標頭
  B->>B: 驗證虛擬金鑰（無效 401）與模型白名單（越權 403）
  B->>O: 依 CEL 規則路由至 local-ocr / local-redact / local-mlx-ocr

  Note over C,O: 情境 B：文件 API（/v1/documents 與 tus 續傳）
  C->>O: 原樣串流（不落暫存檔），附加 X-Gateway-Route: documents
  O->>C: identity.py 持同一金鑰反查 GET /v1/models（快取 30 秒）
  C->>B: 驗證金鑰並回傳該金鑰可用模型清單
  O->>O: 剝離 local-*/ 前綴，比對模型權限並以 key:&lt;sha256&gt; 隔離文件擁有權
```

- **金鑰前綴相容邏輯**：Bifrost 原生只辨識 `sk-bf-` 開頭的虛擬金鑰。`render.py` 會在載入時自動為非 `sk-bf-` 開頭的舊金鑰補上前綴，Caddy 同時透過 RE2 安全規則將無 `sk-bf-` 前綴的 `Authorization: Bearer <token>` 映射為 `x-bf-vk: sk-bf-<token>`，因此新舊金鑰與 OpenAI SDK 呼叫端皆零修改通行。
- **防外洩雙重鎖死**：Bifrost 未設管理帳號時本身即以 `403` 拒絕所有 `/api/*` 變更，Caddy 端再把 `/api/*` 直接回 `404`；所有 provider 均為 `127.0.0.1` 無金鑰自訂實例，不存在對外雲端模型。

## 辨識怎麼切換

切換分三層：呼叫端的 `model` 決定走哪條路，`task` 決定要不要版面模型或完整版，最後只有 `hybrid-ocr`（逐行）與 `auto-ocr`（整頁）會在讀的中途改變做法。沒有任何一層依「混合版面」或「中日韓掃描」分流。

### 依 model 與 task

```mermaid
flowchart TB
    R["請求"] --> E{"端點"}
    E -->|"/v1/documents"| D["model 省略時 hybrid-ocr<br/>不提供兩個 MLX 模型"]
    E -->|"/v1/chat/completions"| M{"model"}
    D --> M
    M -->|"apple-vision"| AV["Apple Vision<br/>markdown、json 只在 Chat Completions"]
    M -->|"auto-ocr"| AU["只做 text<br/>見下方升級圖"]
    M -->|"paddleocr-vl、uzhi-ocr"| V["MLX 服務 :8004<br/>整頁生成"]
    M -->|"redact"| RD["去識別化服務 :8002<br/>用 ocr_model 讀，預設 pp-ocr"]
    M -->|"sikadeer-ocr"| F["full 池：SikaDeer-OCR 讀整頁"]
    M -->|"pp-ocr、hybrid-ocr"| T{"task"}
    RD --> T
    T -->|"text"| P["pp-ocr：fast 池單讀<br/>hybrid-ocr：dual 池雙讀"]
    T -->|"markdown、json"| S["同上的行＋版面與表格模型"]
    T -->|"kv，限 hybrid-ocr"| F
    V -->|"重複回 422、超時回 408"| X["不回傳半篇文字"]
```

`hybrid-ocr` 沒有版面與表格模型的檔案時，`markdown` 與 `json` 改由 full 池讀整頁；`pp-ocr` 不做 `kv`。

### hybrid-ocr：逐行裁定

```mermaid
flowchart TB
    I["頁面"] --> PRE["轉正、攤平翻拍、分開疊放的單據"]
    PRE --> DET["PP-OCRv6 找行"]
    DET --> A["讀者 A：PP-OCRv6"]
    DET --> B["讀者 B：SikaDeer-Flash"]
    A --> ARB{"仲裁"}
    B --> ARB
    ARB -->|"一致或可裁定"| OK["採用"]
    ARB -->|"爭議且中文占一半以上"| G["SikaDeer-OCR 第三讀"]
    ARB -->|"其他爭議"| RV["標 ⟦甲|乙⟧ 給人看"]
    G -->|"與讀者 A 相同"| OK
    G -->|"不同"| RV
```

第三讀只能確認讀者 A，不會寫進新文字。被印章或另一張紙蓋住的行，一律交給人看。

### auto-ocr：整頁升級

```mermaid
flowchart TB
    I["頁面"] --> PRE{"模糊傳真？"}
    PRE -->|"是"| VL1["PaddleOCR-VL"]
    PRE -->|"否"| PP["pp-ocr"]
    VL1 -->|"有完整回答"| OUT["回傳模型文字，沒有行框"]
    VL1 -->|"失敗"| PP
    PP --> POST{"品質差、模糊、<br/>直書過半或低信心字 10 %？"}
    POST -->|"否"| KEEP["回傳 pp-ocr 的結果"]
    POST -->|"是"| VL2["PaddleOCR-VL<br/>讀前已失敗過就不再試"]
    VL2 -->|"有完整回答"| OUT2["換成模型文字"]
    VL2 -->|"失敗"| KEEP
```

失敗指連不上、超過 120 秒、被截斷、空白，或被[失控防護](ocr-models.md)擋下。門檻在 [`router.py`](../../services/ocr/src/pipeline/router.py)。

## 元件

```mermaid
---
config:
  look: neo
---
flowchart TB
  C["應用程式<br/>OpenAI SDK、上傳程式"]
  A["管理者瀏覽器"]
  E["Cloudflare Tunnel、WireGuard<br/>或內部 HTTPS（Caddy）<br/>選用，加密"]
  subgraph gw["閘道：LiteLLM Proxy，4000 埠"]
    direction LR
    L["驗金鑰與模型權限<br/>記用量"] ~~~ U["管理介面"]
  end
  subgraph sv["模型服務，只聽本機"]
    direction LR
    R2["去識別化 :8002<br/>規則、OpenCV、Apple Vision"] <-->|"要辨識結果<br/>task=redact 逐頁"| W["OCR :8001<br/>HTTP、佇列、OCR 引擎"] -->|"auto-ocr 難頁"| MX["MLX OCR :8004<br/>paddleocr-vl、uzhi-ocr"]
  end
  D[("PostgreSQL<br/>金鑰、模型、用量")]
  H["呼叫端的接收端<br/>選用"]
  C --> E --> gw
  A --> gw
  gw --> sv
  gw --> D
  sv -.->|"文件完成的 webhook"| H
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style sv fill:transparent,stroke:#10b981,stroke-width:1.5px
```

只有閘道面向呼叫端。服務靠只聽本機保護；只有[文件 API](documents-api.md)另外自己向閘道確認金鑰。服務主動對外送的只有 [webhook](documents-api.md#webhook)：只送到管理員登記的網址，不含辨識文字。

OCR 服務裡面分三個行程池：

```mermaid
---
config:
  look: neo
---
flowchart LR
  W["HTTP、上限、佇列"]
  W -->|"apple-vision、pp-ocr、auto-ocr"| F["fast × N<br/>Apple Vision、PP-OCRv6<br/>版面、表格、核對"]
  W -->|"hybrid-ocr"| R["dual × N<br/>前處理、PP-OCRv6＋SikaDeer-Flash"]
  W -->|"中文爭議行、sikadeer-ocr、kv"| U1["full × N<br/>SikaDeer-OCR<br/>≥48 GB 為 2"]
```

| 元件 | 做什麼 | 不做什麼 | 倉庫位置 |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | 金鑰、權限、用量、管理介面、對外統一的錯誤格式 | 推論 | `gateway/` |
| 服務前端 | HTTP、大小上限、入場控管、佇列、看管工作程序 | 辨識 | `services/ocr/worker.py`、`lib/aigw/queueing.py` |
| `fast` 行程 | 解碼影像、Apple Vision、PP-OCRv6、版面與表格組合 | HTTP | `services/ocr/jobs.py`、`vision.py` |
| `dual` 行程 | 前處理、偵測、兩個 CTC 讀取器、仲裁 | HTTP、語言模型 | `services/ocr/src/pipeline/` |
| `full` 行程 | 爭議行第三讀、`kv` 與 `sikadeer-ocr` | HTTP | `services/ocr/src/recognizers/sikadeer_full_reader.py`、`barbet_speed.py` |
| 去識別化服務 | 在辨識結果中找出個資並塗掉；用 Apple Vision 找人臉與條碼 | 讀頁面：它向本機的 OCR 服務要辨識結果。同一套規則也由 OCR 服務直接使用（`redact_entities`）。`task=redact` 的文件由 OCR 服務逐頁交給它塗 | `services/redact/` |
| MLX OCR 服務 | `paddleocr-vl` 與 `uzhi-ocr` 生成整頁文字；`auto-ocr` 升級時呼叫 `paddleocr-vl` | 行框、雙讀、文件 API | `services/mlx-ocr/` |
| 分段續傳 | tus 1.0：驗金鑰與擁有者，片段交給 `tusd` 存在記憶體磁碟，到齊後建立文件工作 | 驗 tus 以外的協定、把明文寫到 SSD | `gateway/uploads_route.py`、`services/ocr/documents/uploads.py` |
| 文件工作 | 整份 PDF 的拆頁、排程、重試、續跑與到期刪除，完成時送 webhook；狀態存服務自己的 SQLite；內容以每份文件的金鑰加密 | 把內容寫進閘道資料庫 | `services/ocr/documents/` |
| PostgreSQL | 閘道的狀態 | 輸入與結果（從不寫入） | `scripts/setup.sh`、`scripts/backup.sh` |

```text
config/           所有設定與預設值，腳本與服務都讀這一份
gateway/          LiteLLM 設定與啟動腳本
services/<name>/  一個模型服務一個資料夾：程式、相依、埠號、冒煙測試
lib/aigw/         各服務共用的排隊元件
clients/python/   給應用程式的 OCR 介面客戶端：型別化結果、重試（只用標準函式庫）
scripts/          建置、常駐服務、更新、備份
deploy/           入口的設定與範本
```

## 套件清單

直接相依的套件與系統元件。確切版本在各服務的 `uv.lock`，這裡不抄版本；模型與權重見 [OCR 設計文件](../../services/ocr/docs/ARCHITECTURE.md#3-模型與權重拆解)。

| 套件 | 用在 | 做什麼 | 授權 |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy（`litellm[proxy,extra-proxy]`） | 閘道 | 金鑰、路由、用量、管理介面 | MIT；`enterprise/` 部分另有授權 |
| Prisma Client Python | 閘道 | LiteLLM 的 PostgreSQL 用戶端 | Apache-2.0 |
| FastAPI、Uvicorn、Pydantic | OCR、去識別化、MLX OCR | HTTP 介面與參數驗證 | MIT、BSD-3-Clause、MIT |
| cryptography | OCR | 文件的 AES-256-GCM 加密 | Apache-2.0 或 BSD-3-Clause |
| NumPy、OpenCV（`opencv-python-headless`） | OCR、去識別化 | 張量、影像前處理、輪廓、擦除 | BSD-3-Clause 等、Apache-2.0 |
| Pillow | OCR、去識別化、MLX OCR | 影像解碼與編碼 | MIT-CMU |
| mlx-vlm | MLX OCR | 在 Apple Silicon 上跑 PaddleOCR-VL 與 Uzhi-OCR | MIT |
| pypdfium2 | OCR、去識別化 | PDF 轉圖與組回 | BSD-3-Clause、Apache-2.0 |
| PyObjC（Vision、Quartz） | OCR、去識別化 | 呼叫 Apple Vision | MIT |
| ONNX Runtime | OCR | 跑 ONNX 模型；CPU 與 Core ML provider | MIT |
| PyTorch、Transformers、safetensors | OCR | 完整版模型（GPU 或 CPU）與 Flash 的備用路徑 | BSD 類、Apache-2.0、Apache-2.0 |
| sikadeer-ocr、sikadeer-flash-ocr | OCR | 兩個模型的程式（git 固定 commit） | Apache-2.0 |
| python-multipart、PyYAML | OCR | 文件上傳、設定檔 | Apache-2.0、MIT |
| phonenumberslite | 去識別化 | 電話號碼 | Apache-2.0 |
| python-stdnum | 去識別化 | 卡號的 Luhn 檢查 | LGPL-2.1-or-later |
| PostgreSQL 18、uv、Node.js | 系統（Homebrew） | 閘道的資料庫、Python 環境、Prisma | PostgreSQL License、MIT 或 Apache-2.0、MIT |
| cloudflared | 系統（選用） | 其他機器連入的入口（Cloudflare Tunnel） | Apache-2.0 |
| Caddy | 系統（選用） | 內部網路的 HTTPS 入口與內部 CA | Apache-2.0 |
| wireproxy | 系統（選用） | 其他機器連入的入口（WireGuard，在使用者空間執行） | ISC |

`clients/python` 只用標準函式庫。

## 伺服器上的部署

```mermaid
---
config:
  look: neo
---
flowchart TB
  R["GitHub 倉庫<br/>程式、設定、lockfile"]
  subgraph lan["呼叫端"]
    C["應用程式"]
    A["管理者，走 SSH tunnel"]
  end
  subgraph srv["Mac 伺服器，使用者已登入"]
    subgraph ld["launchd LaunchAgents"]
      P["cloudflared，選用<br/>Cloudflare Tunnel"]
      V["wireguard，選用<br/>wireproxy"]
      N["lan，選用<br/>Caddy 內部 HTTPS"]
      G["gateway"]
      S["每個服務一個<br/>ocr、redact、mlx-ocr"]
      B["backup<br/>每天 03:30"]
      U["update，選用<br/>每天 04:30"]
      Y["registry<br/>每天 06:30"]
    end
    DB[("PostgreSQL<br/>brew services")]
    K["登入 Keychain<br/>五筆密鑰"]
    F["models/、logs/、backups/、var/registry.db"]
    H["GPU（Metal）<br/>Neural Engine"]
  end
  R -->|"update.sh 拉取：由你執行，或 update 工作"| srv
  C -->|"HTTPS，經 Cloudflare"| P
  C -->|"WireGuard"| V
  C -->|"HTTPS，內部網路"| N
  P --> G
  V --> G
  N --> G
  A -->|"4000 埠 /ui"| G
  G --> S
  G --> DB
  B --> DB
  Y -->|"下載財政部稅籍資料"| F
  G --> K
  S --> F
  S --> H
  style lan fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style srv fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style ld fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
```

機器上的東西分三類：git 來的（可重建）、密鑰（Keychain）、資料（PostgreSQL、權重、備份）。

## 一個 `hybrid-ocr` 請求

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
  participant L as 閘道
  participant S as OCR 服務
  participant D as dual 行程
  participant F as full 行程
  participant A as fast 行程
  C->>L: 影像與虛擬金鑰
  L->>L: 驗金鑰與權限
  L->>S: 轉送
  alt 佇列有位置
    S->>D: 影像
    D->>D: 轉正、分開單據<br/>去章、側躺行轉正
    D-->>S: 雙讀、仲裁結果<br/>爭議行裁圖
    opt 有中文爭議行且 full 有位
      S->>F: 裁圖併批
      F-->>S: 第三讀
    end
    opt markdown、json
      S->>A: 影像與辨識出的行
      A-->>S: 版面、表格、欄位<br/>金額與日期核對
    end
    S-->>L: 依閱讀順序的結果
    L-->>C: OpenAI 格式回應
  else 佇列已滿
    S-->>L: 429
    L-->>C: 429
    Note over C: SDK 退避後重送
  end
```

閘道只記狀態與耗時，不記內容。資料庫連不到時驗金鑰失敗，閘道回 503，不會放行。

## 設計取捨

OCR 管線為什麼這樣分工見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)，模型怎麼選見[模型怎麼選](ocr-models.md)。

### 排隊

- **先入場再做事。** 請求在解碼任何像素之前就要拿到位置，過載時立刻回 429，不做事後要丟掉的工。
- **三個行程池。** 快的工作、雙讀、完整版分開排隊，慢的解碼不擋印刷頁。`full` 滿了或行程當掉時，`hybrid-ocr` 回雙讀結果並保留標記，不回錯誤。
- **一個工作者一個程序。** 當掉、卡住（`OCR_JOB_TIMEOUT`）或用太多記憶體，只損失一個工作；該程序換新，HTTP 服務照常回應。啟動時載入模型失敗的程序也會換新，最多兩次、一次一個。
- **MB 數也有上限。** 佇列只數件數，但 1.9 KB 的 PDF 就能讓一個程序用到 700 MB，等待中的 119 件請求也可能每件 32 MB。所以服務每秒讀 10 次工作中程序的記憶體，超過上限就換掉；請求內文則在讀取之前先預留記憶體。讀的是 `phys_footprint`，它包含 GPU 記憶體，常駐大小（RSS）不含。`RLIMIT_AS` 試過兩種惡意 PDF，只擋得住一種（查證於 2026-12）。
- **呼叫端走了就不做。** 呼叫端斷線時，閘道結束它對服務的呼叫（`cancel_on_disconnect`），服務把還在排隊的工作丟掉。已經在讀的頁面會讀完。
- **併批。** 同時在等的爭議行併成一次解碼呼叫，上限 `OCR_BATCH_LINES`，同尺寸的裁圖共用一批。
- **不冷卻。** LiteLLM 預設把失敗的後端暫停一段時間。這裡每個模型只有一個後端，暫停等於全部拒絕。

### 讀檔案只有文件 API

`gateway/config.yaml` 每個模型一筆，供 Chat Completions 使用；讀影像與 PDF 檔走 `/v1/documents`，由閘道轉送到 OCR 服務。LiteLLM 內建的 `/v1/ocr` 與 `/ocr` 由 `gateway/api_contract.py` 一律回 404。

### 用程序，不用執行緒

Apple Vision 在一個程序內一次只跑一個辨識，加執行緒沒有用，加程序才有（M4 Pro、8 個效能核心、合成頁面、只量 Vision，查證於 2026-12）：

| Vision 程序數 | 1 | 2 | 4 | 6 | 8 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 每分鐘頁數 | 210 | 390 | 700 | 960 | 1160 |

每個程序約 0.5 GB。

### 兩個行程池共用核心

`fast` 與 `dual` 各自備有足以用滿整台機器的程序：每 2 個核心一個、每 4 個核心一個，節能核心不算。一件工作就算占用這麼多核心，有空才開始，先到先做。所以只有一種工作時可以用到整台機器，兩種一起來時也不會同時開太多。每一組隨時都能跑一件，小圖不必等另一組的長頁面做完。核心只是計數，不是綁定，執行緒由 macOS 安排。`full` 在 GPU 上計算，不列入。

不同 `fast` + `dual` 程序數的每分鐘頁數，18 核、48 GB 的 M5 Max（40 張手機翻拍與掃描，同時 8 到 24 件請求，查證於 2026-12）：

| 程序數 | 3 + 1 | 6 + 3 | 9 + 4 |
| :--- | ---: | ---: | ---: |
| 只有 `apple-vision` | 490 | 870 | 1200 |
| 只有 `pp-ocr` | 41 | 56 | 54 |
| 只有 `hybrid-ocr` | 15 | 28 | 29 |
| `pp-ocr` + `hybrid-ocr` 一起 | 34 + 10 | 31 + 12 | 37 + 10 |
| 整個服務的記憶體峰值，後三種負載 | 9.6 GB | 15.5 GB | 19.4 GB |

第一欄是公式只算 6 個最快的核心時得到的數字。`pp-ocr` 與 `hybrid-ocr` 在三種設定下讀出的文字相同。一次只送一頁時，每頁的時間沒變：`pp-ocr` 5 秒、`hybrid-ocr` 9 秒。兩種一起來時增加不多，因為 3 + 1 個程序已經讓 18 個核心中的 14 個在忙。同樣 9 + 4 個程序但不共用核心時，峰值是 22 GB 而不是 18 GB，速度差不多（每個程序 2 條執行緒）。

### 像素直接交給 Vision

把照片編碼成 PNG 再交給 Vision，花的時間比辨識還多。改把解碼後的像素包成 `CGImage`：1200 萬像素照片從 0.89 秒降到 0.33 秒，結果完全相同（查證於 2026-12）。

### 推論：完整版用 GPU，其餘用 CPU

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph dflt["Apple GPU：預設"]
    FULL["SikaDeer-OCR 完整版<br/>PyTorch mps<br/>full.device: auto"]
  end
  subgraph opt["Apple GPU：一個推論行程，OCR_COREML=true（預設開啟）"]
    direction LR
    DET["PP-OCRv6 偵測<br/>Core ML，3 種頁面大小"] ~~~ REC["PP-OCRv6 辨識<br/>Core ML，一次 4 行、6 種寬度"] ~~~ FLASH["SikaDeer-Flash 辨識<br/>PyTorch MPS BF16，共用權重"]
  end
  subgraph cpu["CPU"]
    direction LR
    ORT["ONNX Runtime<br/>偵測、兩個 CTC 讀取器<br/>版面、表格、轉正"] ~~~ CV["OpenCV 與規則<br/>分開單據、去章<br/>金額與日期核對"] ~~~ AV["Apple Vision 辨識<br/>指定 CPU"] ~~~ RD["去識別化<br/>規則、OpenCV"]
  end
  subgraph sys["由 macOS 決定裝置"]
    FV["Apple Vision<br/>人臉、條碼"]
  end
  dflt ~~~ opt ~~~ cpu ~~~ sys
  style dflt fill:transparent,stroke:#10b981,stroke-width:1.5px
  style opt fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
  style cpu fill:transparent,stroke:#64748b,stroke-width:1.5px
  style sys fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
```

偵測與兩個 CTC 讀取器用 ONNX Runtime 的 `CPUExecutionProvider`，Apple Vision 指定 CPU 運算裝置（改指定 GPU 或 Neural Engine，在 60 張產生的頁面上速度與文字都沒有變，查證於 2026-12）。完整版用 PyTorch 在 GPU 上執行（`full.device: auto`）：爭議行每行約 0.24 秒，CPU 是 0.7 秒（查證於 2026-12）。準確度與 CPU 相當：50 行與 4 張整頁共錯 362 字，CPU 是 363 字，都是產生的頁面（查證於 2026-12）。`full.device: cpu` 可以改用 CPU。

在 CPU 上，讀取器 A 一次呼叫只讀一行、只用一條執行緒，同時進行的呼叫數是 `reader_a_threads`，和讀取器 B 一樣。PP-OCRv6 的辨識模型把幾行放進同一批時，每行花的時間約是單獨讀的 5 倍，而一行太小，分給 4 條執行緒也只快 2 倍：8 行寬 320 的行，一批 8 行、4 條執行緒要 230 毫秒，8 次單行呼叫、4 次同時進行是 66 毫秒；40 行是 1,150 對 306 毫秒（M4 Pro，查證於 2026-12）。讀出的結果相同：MDPBench 繁體的 152 張整頁與翻拍裡，[斜放而被轉正](ocr-evaluation.md#影像品質)的 18 張以外，134 張的文字與行框沒有一張不同，6,525 行中有 8 行的信心值不同，最多差 0.001。新舊接著各跑一次，兩個程序同時跑，機器上還有別的工作（兩次的負載都在 11 到 17）：這 134 張每張從 6.6 秒降到 3.6 秒；轉正的 18 張整個偵測重做一次，從 6.6 秒變成 6.9 秒；152 張合計從 6.6 秒降到 4.0 秒。`hybrid-ocr` 的第一段（其中 68 張）沒轉正的 57 張從 5.6 秒降到 4.0 秒，文字與行框同樣沒有不同；轉正的 11 張從 5.6 秒變成 6.6 秒。四個程序同時跑（其中 36 張，加入轉正與找疊放單據之前量的）從 5.9 秒降到 4.4 秒。`recognizer.a_batch` 可以改回一批幾行；GPU 的路徑不變：開著 Core ML 新舊各讀 15 張，文字、行框與信心值都相同。[兩個行程池共用核心](#兩個行程池共用核心)那張表與下面 GPU 的兩張表是改動前在伺服器上量的，還沒有重量。

整頁方向檢查會先找出這一頁的行框再判斷（行斜 3 度以上時，分類器看的是照行轉平後的文字區域；讀取的頁面不變。分類器說要轉時，PP-OCRv6 再把幾行正反各讀一次，反方向明顯讀得比較好就改採反方向），接下來的讀取沿用同一份結果：偵測器記住上一頁的 SHA-256 與找到的行框，像素相同就不再看，省下一次約 1.1 秒的偵測。認為頁面轉了方向時，會把頁面轉正後再偵測一次來確認，讀取沿用這一次；之後又縮放或轉正傾斜的頁面像素不同，要重新偵測。像素只記指紋，不留著。偵測器與讀取器 A 的輸入正規化改用查表（`cv2.LUT`），每頁從約 65 毫秒降到 11 毫秒，算出的數字逐位元相同。

PP-OCRv6 的偵測與辨識（讀取器 A）與 SikaDeer-Flash（讀取器 B）皆在 GPU 上執行，**預設開啟**（針對 Mac Studio M5 Max 48 GB 伺服器調校，`OCR_COREML=false` 可強制走 CPU）。**一個推論行程持有全部的 Core ML session 與 Flash MPS 模型**，`fast` 與 `dual` 行程把準備好的頁面與文字行經共享記憶體交給它（`rec_batch: 4`、`MERGE_LINES: 64`、`OCR_BATCH_LINES: 64`、`OCR_BODY_BUDGET_MB: 4096`、`DOCUMENTS_MAX_ACTIVE_JOBS: 20`、`GATEWAY_MAX_REQUESTS: 128`）。M5 Max 48 GB 的預設行程配置為 `fast × 8`、`dual × 6`（GPU 模式下每 worker 僅計 3 核心）、`full × 2`（`OCR_FULL_WORKERS`，≥ 48 GB 自動為 2；`/v1/documents` 排程器 runner 為 `8 / 12 / 4`）。PP-OCRv6 透過 ONNX Runtime 的 `CoreMLExecutionProvider` 執行，SikaDeer-Flash 透過 PyTorch `mps` BF16 執行（優先讀 `models/sikadeer-flash-ocr/model.safetensors`，不存在時自動取用 `models/sikadeer-ocr/model.safetensors` 的 `encoder.*` 與 `ctc.*`，免額外下載權重，並在獨立執行緒中運作以免被偵測阻塞；等候中的多個小型 Flash 請求會合併進單次 forward pass，各自套用自己的 `banned` 遮罩）。不論有多少行程在用，Core ML 部分約占 9 GB；如果每個行程各有自己的 session，光是讀取器 A 就讓每個 `fast` 行程從 1.9 GB 變成 3.5 GB。每個 session 有自己的執行緒，偵測一頁時不會擋住別人的文字行：每分鐘 280 頁，全部共用一個執行緒時是 243 頁（3 個 `fast` 行程、產生的頁面）。`det_shapes: []` 讓偵測留在 CPU：推論行程只占 2 GB，但每個工作中的 `fast` 行程變多，有 9 個時整個服務並沒有比較省。另針對多頁 PDF 非同步批次與 `kv` 延遲：每個工作行程快取一個已開啟的沙盒 PDF 解析器（閒置 15 秒關閉、錯誤立刻捨棄）；`pp-ocr` 搭版面／表格合併為單次解碼（`pp_ocr_described`）；`/v1/documents` 的 `dual` runner 增為 `WORKERS["dual"] * 2`、`full` runner 為 `WORKERS["full"] * 2`；`kv` 改為 `full`（`read_kv_fast`＋GPU 方向偵測）與 `fast`（`pp_ocr_lines`）並行，再以純標準函式庫 `verify_kv_lines` 核對欄位（`fast` 失敗自動退回 `read_kv_checked`）。下方兩張 M5 Max 實測表為 Flash GPU 化與預設值上調之前的基線數據，於伺服器部署後以 `bench.py` 重測。

用 `pp-ocr` 讀 152 張頁面與手機翻拍，同時 8 件，18 核、48 GB 的 M5 Max，未載入完整版（查證於 2026-12）：

| 在 GPU 上的部分 | `fast` 行程數 | 每分鐘頁數 | 整個服務的記憶體峰值 | 錯字率 |
| :--- | ---: | ---: | ---: | ---: |
| 沒有 | 9 | 67 | 12.9 GB | 39.9 % |
| 讀取器 A，每個行程各有 session | 6 | 127 | 20.4 GB | 39.6 % |
| 讀取器 A，一個推論行程 | 9 | 135 | 16.2 GB | 39.6 % |
| 偵測與讀取器 A，一個推論行程 | 9 | 304 | 15.4 GB | 39.7 % |

這組頁面很難，從單純的印刷頁面錯 7 % 到混合版面的翻拍錯 60 %；四種設定在每一類的差距都在 2 個百分點以內。這四列的速度量於 v1.1.0 之前，中間兩列在 v1.0.0 之前不久。

在安裝好的 v1.1.0 服務上，先關、再開 `OCR_COREML` 各跑一次：完整版已載入、9 個 `fast` 與 4 個 `dual` 行程，MDPBench 繁體頁面直接送給 OCR 服務（查證於 2026-12）：

| 負載 | CPU | GPU |
| :--- | ---: | ---: |
| `pp-ocr`，一次一頁（26 張），中位數 | 2.62 秒 | 0.75 秒 |
| `hybrid-ocr`，一次一頁（13 張），中位數 | 4.07 秒 | 3.24 秒 |
| `pp-ocr`，同時 16 件（152 張），每分鐘頁數 | 65 | 235 |
| `hybrid-ocr`，同時 8 件（38 張），每分鐘頁數 | 30 | 50 |
| 錯字率，`pp-ocr` 同時 16 件 | 37.4 % | 37.1 % |
| 錯字率，`hybrid-ocr` 同時 8 件 | 43.6 % | 43.6 % |
| 以上全程整個服務的記憶體峰值 | 20.7 GB | 21.9 GB |

`hybrid-ocr` 在上述基線量測時快得少，因為當時第二個讀取器（SikaDeer-Flash）仍在 CPU；現已隨 `OCR_COREML=true`（預設開啟）一併交由推論行程以 MPS BF16 執行（MPS 不可用、缺權重或失敗時自動退回 CPU ONNX）。

#### Mac Studio M5 Max 48 GB 實測基準（`115ea8e`，2026-12-24，合成測試頁）

部署 PR #64 + PR #65 後直接對 OCR 服務（`127.0.0.1:8001`）量測（`fast × 8`、`dual × 6`、`full × 2`、`rec_batch: 4`、`MERGE_LINES: 64`、`OCR_COREML=true`；24 行繁體中文 A4 頁 `1654×2339`、6 欄位中文表單 `900×500`、5 頁 200 DPI PDF）：

| 負載 | 併發 / 總量 | 結果 | 吞吐量 / 耗時 | `p50` | `p95` |
| :--- | :---: | :---: | :---: | :---: | :---: |
| `pp-ocr` A4 中文整頁 | `c=1` / `n=4` | `4/4` | 150.1 頁/分 | 0.40 s | 0.41 s |
| `pp-ocr` A4 中文整頁 | `c=16` / `n=32` | `32/32` | **466.1 頁/分** | 1.62 s | 2.75 s |
| `hybrid-ocr` A4 中文整頁 | `c=1` / `n=4` | `4/4` | 101.9 頁/分 | **0.58 s** | 0.61 s |
| `hybrid-ocr` A4 中文整頁 | `c=12` / `n=24` | `24/24` | **196.4 頁/分** | 3.15 s | 4.13 s |
| `kv` 表單抽取（6 欄位） | `c=1` / `n=2` | `2/2` | 34.4 張/分 | **1.76 s** | 1.76 s |
| `kv` 表單抽取（6 欄位） | `c=2` / `n=4` | `4/4` | **49.1 張/分** | 2.45 s | 2.46 s |
| 5 頁 200 DPI PDF（`pp-ocr` `markdown`） | 整份 | `5/5` | **1.77 s（0.35 s/頁）** | — | — |

`phys_footprint`（18 個 OCR 行程合計）：待機 **20.91 GB**（推論行程 `9.90 GB`、`full × 2` 各 `3.50 GB`）→ 壓測後 **22.19 GB**（推論行程 `9.97 GB`、`full × 2` 各 `3.51 GB`），**Swap 0.00M**（48 GB 仍留 ~25.8 GB 餘裕）。原生 `lib/aigw/pdfchild.swift` 直連 `libpdfium.dylib`（10 頁 200 DPI 合成 PDF，逐像素差 `0`）：M5 Max 48 GB（`6a6fe16`）冷開 `49.2 → 20.5 ms/頁`（**2.40×**），重用單一沙盒 `12.8 → 7.8 ms/頁`（**1.63×**，較原始冷開快 **6.28×**）；M4 Pro 冷開 `68.2 → 25.5 ms/頁`（2.67×），重用 `16.6 → 9.3 ms/頁`（1.79×）。紅章去章後的 `stamps.separate(..., roi=True)` 改為 ROI 局部重偵測（M4 Pro A4 蓋章頁實測）：`1,080.7 → 190.4 ms`（**5.67×**，保留全部 24 行）。上方 MDPBench 表格為舊基線，供真實困難版面錯字率參考。v1.0.0 之前不久，用上面那組的 40 張量過：開 GPU 也空出大部分核心（`pp-ocr` 使用 3.3 核而不是 17.4 核，`hybrid-ocr` 4.7 而不是 10.6），兩種引擎一起跑每分鐘 170 + 20 頁而不是 45 + 13。文字不會完全相同，但一樣好：`pp-ocr` 有 1.4 % 的字不同，`hybrid-ocr` 有 3.5 %。增加 `dual` 行程沒有幫助：從 4 個加到 9 個，`hybrid-ocr` 單獨跑每分鐘 39 頁、和 `pp-ocr` 一起跑 21 頁，多用 2 GB，而大部分核心都閒著。所以開啟 GPU 時行程數的算法不變，只多扣記憶體。

Core ML 要知道每個形狀才會把整個模型放上 GPU：有自由維度時，ONNX Runtime 會把 Resize 等節點留在 CPU，而且每個新形狀 Core ML 都要重新最佳化。所以上 GPU 的模型固定在一份短清單的形狀上，每個形狀一個 session（見 [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml) 的 `coreml`）。Core ML 替每個形狀各留一份 GPU 緩衝區，所以形狀越多、批次越大，記憶體越多：一次 8 行、6 種寬度再加 12 種偵測形狀時，一個行程要 21 GB。整頁或一批文字行補到容得下它的最小形狀，補的部分在輸出時切掉。頁面比所有形狀都大（或超過容得下它的最小形狀的 4 倍）、某個 session 建不起來、執行失敗、`OCR_COREML=false`、ONNX Runtime 沒有這個 provider，都交給 CPU session，偵測器與每個讀取器都留著它。服務因此不依賴 GPU。

在 M4 Pro 上、另有一個壓力測試同時在跑時查證（2026-12）：整頁偵測 24 到 300 毫秒，CPU 是 106 到 1216 毫秒；一次 8 行讀完 64 行 0.55 秒，CPU 是 6.4 秒，一次 2 行時每行的時間相近。GPU 算出的和 CPU 一樣：同一份補過的輸入，兩邊的文字與信心值相同。補邊確實改變模型看到的東西，所以偵測器拿什麼來補很重要：它補 0，也就是平均色。重複頁面最後一列與最後一行，在繪製出來的頁面上框移動得比較少，但手機翻拍的高窄收據會有超過一半的輸入被照片的深色邊緣填滿，兩張這樣的頁面在 54 個框中各少了 2 個與 4 個，而且沒有任何錯誤。補 0、兩個模型都在 GPU 時，80 張產生的頁面（每種品質 13,451 字）在乾淨、掃描、翻拍、影印四種品質上分別錯 2、7、2、1,205 字，全部在 CPU 上則是 6、3、2、1,316 字（M5 Max，2026-12）。補邊也讓 4,709 行中有 202 行的信心值差超過 0.05，會影響 `hybrid-ocr` 把哪些行送第三讀。寬度少於 6 種時補邊更多，偏移的行也更多。

沒有用到神經網路引擎（Neural Engine）。ONNX Runtime 保留模型的 FP32，Core ML 不在上面跑 FP32；讀取器 A 的 FP16 版在上面更快也更省記憶體（6 種寬度約 1.6 GB），但轉換要多一個相依套件，而且四次試跑有一次卡住不動，所以沒有採用；偵測沒有變快。macOS 27 較新的 Core AI 也用讀取器 A 試過（FP16、固定寬度、在 GPU 上、接在同一個推論行程後面）：每分鐘 254 頁對 243 頁，峰值 8.4 GB 對 9.4 GB，錯字 1,603 對 1,590，不值得為此多依賴一個轉換工具與一個執行環境。它在神經網路引擎上比在 GPU 上慢，每次 7.0 毫秒對 4.2 毫秒（查證於 2026-12）。版面模型固定形狀時建不起來，表格模型 190 個節點中仍有 90 個在 CPU，ONNX Runtime 1.32 沒有量化運算子的 Core ML 實作，而 Flash 讀取器這類 int8 模型用得到（讀原始碼得知，沒有實際試過），所以這些留在 CPU。

### 記憶體：按峰值配

| 程序 | 152 張手機翻拍與掃描 | 允許的最大頁面：5000 萬像素、正方形、密集 | 預設上限 |
| :--- | ---: | ---: | ---: |
| `fast`，含 `markdown` | 2.1 GB | 2.7 GB | 4 GB |
| `dual` | 2.4 GB | 2.9 GB | 5 GB |

量測於 M5 Max、macOS 27.3、`coreml:` 關閉，查證於 2026-12。以預設的程序數，可能同時到峰值的都到峰值時，18 個核心、完整版在 GPU 上的機器約 36 GB（9 個 `fast` 與 1 個 `dual` 在做事，3 個 `dual` 閒著）；8 個效能核心、完整版在 CPU 上約 23 GB。記憶體相對核心數較少的機器，程序會比較少：先留 8 GB 給完整版與其他程式，每個程序再算 3 GB。兩頁之間每個程序占 0.3 到 1 GB，讀一頁時再加上：

- **文字偵測**：2048 × 1536 像素的頁面 1.3 GB，正方形的最多 2 GB。更大的頁面會先縮到長邊 2048 像素；縮小後字太小的頁面改照原尺寸分塊看，每塊不超過這個大小，多出來的是整頁的機率圖與正規化後的像素：3,705 × 4,084 像素、滿是小字的頁面，單一行程的峰值從 1.8 GB 變成 2.2 GB（M4 Pro，查證於 2026-12）。
- **SikaDeer-Flash，看那一塊的面積**：注意力的用量隨面積的平方增加。一行字只要幾 MB，768 × 768 像素的框要 1.3 GB，1280 × 1280 要 10 GB。偵測器偶爾會把圖片的一部分框成這麼大一塊。所以超過 768 × 768 的先縮到這個面積，超過 512 × 512 的一次只讀一塊。
- **釋放後被 malloc 留著的記憶體**：macOS 把它算成程序的用量。留著時，`dual` 程序讀一般頁面要 3.5 GB，讀到大圖之後連續幾頁都在 4 GB 以上。服務替工作程序關掉這個快取（`MallocLargeCache=0`），代價是 CPU 時間增加：整頁約 2～3 %，只有幾行字的小圖約 5 %。

`full` 程序在 CPU 上峰值 6.6 GB（24 GB 的 M4 Pro，查證於 2026-12）。在 GPU 上峰值 4.9 GB，兩件工作之間 3.6 到 3.8 GB：每件工作結束都會歸還 PyTorch 留著備用的 GPU 記憶體，不歸還時三頁就從 4.1 漲到 5.4 GB。`redact` 程序處理 5000 萬像素的頁面時峰值 1.9 GB。`full` 與 `redact` 的[預設上限](configuration.md#ocr-服務)至少是這些峰值的兩倍。`coreml:` 開啟時，推論行程約占 9 GB（量到 8.4 到 8.9 GB，連續讀 10 分鐘、3,080 頁也沒有增加），預設的程序數已經留了這份記憶體；`fast` 行程的峰值反而較低，從 1.9 GB 降到 1.5 GB，因為偵測不在它裡面。上限不變；推論行程沒有上限，因為它只建清單裡的形狀。要用 `footprint` 量，常駐記憶體看不到 GPU 配置。行程與執行緒數見 [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml)。

### 原生、不用容器

macOS 上的 Linux 容器跑在虛擬機裡，用不到 Metal 與 Apple Vision。所以相依走 Homebrew、服務走 launchd、密鑰走 Keychain。

### LaunchAgent 而不是 LaunchDaemon

密鑰存在使用者的登入 Keychain，服務因此以該使用者 session 裡的 LaunchAgent 執行。工作標為 `Interactive`（否則 launchd 會節流 CPU 與 I/O），可開檔案數設為 8192（預設 256）。代價是重開機後要有人登入，見[伺服器部署](deploy-server.md#2-決定重開機後怎麼恢復)。

### 以 git 為唯一事實來源，不用 GitOps 控制器

程式、設定、lockfile、服務定義都在 git；機器差異只放 `settings.env`。由人在伺服器上執行 `update.sh`，或開啟選用的[自動更新](operations.md#自動更新)。每個服務實際推論一次通過，才算更新成功，否則退回。

| 做法 | 採用 | 原因 |
| :--- | :--- | :--- |
| 由人執行 `update.sh` 拉取 | 是，預設 | 單機上可回滾、可追溯，不多任何常駐元件 |
| 排程拉取簽過章的版本標籤 | 選用，預設關閉 | 能推送還不夠，要有簽署金鑰才能讓程式在伺服器上執行；可信金鑰的清單放在伺服器上，推送改不到 |
| Argo CD、Flux 等控制器 | 否 | 它們調和的是 Kubernetes 叢集 |
| 排程拉取分支的最新提交 | 否 | 推上公開倉庫的內容會直接在伺服器上執行 |

### TLS 是獨立的一塊

閘道只聽本機，其他機器經前面的 Cloudflare Tunnel、WireGuard 或內部 HTTPS 連入，見[讓其他機器連入](deploy-server.md#10-讓其他機器連入)。都不裝，閘道照常服務本機。

內部網路用 Caddy 與它的內部 CA：沒有網域、不能連網際網路的環境也能用 TLS。代價是呼叫端要先拿到根憑證。路徑清單和 Cloudflare Tunnel 的範本相同，測試會比對兩份。

Cloudflare [對多數情境建議在 Dashboard 管理 Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/)，好處是任何機器都能改設定。這裡用伺服器上的設定檔，因為「哪些路徑公開」是安全邊界：範本在版控裡，測試會檢查它放行與拒絕哪些路徑。

WireGuard 用 wireproxy，不用 macOS 的 WireGuard App 或 `wg-quick`：它不建網路介面，所以不需要管理員權限，也不會讓對端連到這台 Mac 的其他埠。代價是它轉的是 TCP 連線，不能限制路徑。

launchd 只在程式結束時重啟它，而 wireproxy 在通道斷死時仍在執行：`Endpoint` 的主機名它只查一次。所以由 `scripts/wireguard_watch.py` 執行它，每分鐘看一次各對端最後的握手時間，重啟有用時才結束。所有對端共用一個行程。每個對端一個行程可以讓重啟不影響別人，代價是每個對端都要一份設定檔與一個工作；這裡改成只有一個對端停著時不重啟。wireproxy 會拒絕啟動時（例如有主機名查不到）也不重啟，否則還通的通道會一起斷。

### 已處理掉的相依問題

| 問題 | 原因 | 本倉庫的做法 |
| :--- | :--- | :--- |
| `/ui` 回 404 | LiteLLM 1.114.0–1.114.2 的 PyPI 套件沒帶管理介面（[BerriAI/litellm#59341](https://github.com/BerriAI/litellm/issues/59341)，查證於 2026-12） | 用 1.114.3 以上；`setup.sh` 會檢查介面檔案在不在 |
| pip 裝完連不上資料庫 | `proxy` extra 不含 Prisma | 加裝 `extra-proxy` 並 `prisma generate` |
| 報表 view 建不起來 | LiteLLM 以英文錯誤訊息判斷，非英文語系的 PostgreSQL 回自己的語言 | 只把 `litellm` 資料庫的 `lc_messages` 設為 `C` |

### 分層前處理、編譯過的運算與多租戶公平佇列

一頁會經過三層，每一層都能單獨更換，不動下一層：

| 層 | 位置 | 決定什麼 |
| :--- | :--- | :--- |
| 順序 | `services/ocr/src/pipeline/preprocess/runner.py` 的 `STAGES` | 跑哪些階段、什麼順序；同時記住換回原圖座標的矩陣與每個階段的耗時 |
| 階段（Python） | `services/ocr/src/pipeline/preprocess/stages/` | 這一頁需不需要這一步、門檻多少；每個階段的耗時記在 `timings_ms` |
| 運算（C++） | `services/ocr/native/` | 不做決定：只有像素迴圈與它的參數 |

運算集中在一個函式庫 `var/ocr-native.dylib`（C++20、Apple GCD，沒有其他相依），經 `ocr_native.h` 的 C 介面呼叫。裡面有一張表，每一筆寫明運算的名稱、版本、影像與參數；每次呼叫都先照表檢查才執行：

- `illumination`：把一頁的光線拉平，不必另外配置整張浮點影像。
- `skew`：找出把墨跡的列轉平的角度。
- `upright_lines`：找由上往下的直線段，用來找[疊放單據](ocr-models.md)的邊。`cv2.HoughLinesP` 會找 720 個方向，這裡只找接近直立的 25 個。

新增階段：在 `stages/` 寫一個類別，放進 `STAGES`。新增運算：寫 `<name>.cpp`，登記在 `ops.hpp` 與 `library.cpp`，在 `src/pipeline/native.py` 加一個方法，並在 `tests/test_native.py` 補測試。運算是編譯進去的，不在執行時從資料夾載入：行程裡的程式碼讀得到每一份文件。

`scripts/setup.sh` 透過 `scripts/build-native.sh` 編譯，並把原始碼的 SHA-256 寫進函式庫。沒有第二份實作：缺函式庫，或函式庫是別的原始碼編的，OCR 服務不會啟動，並說明該執行哪支腳本；`setup.sh` 也會失敗，讓 `update.sh` 退回舊版。`/health` 的 `native` 列出編譯版本與各運算。

`WorkerPool` 以 Deficit Round Robin（DRR）依 `tenant_from_headers()` 公平輪詢派工（優先序：`X-Project-Id` > `X-Tenant-Id` > `X-LiteLLM-User-Id` > `X-Forwarded-User` > 雜湊 `Authorization` > `"default"`）；非同步 PDF `PoolReader` 則以 `doc:<id>` 分派，讓大份 PDF 逐頁交錯而不餓死單頁請求。閘道不把呼叫端的這些標頭或身分轉給服務，所以經閘道的同步請求全算同一個租戶、同一優先序，輪詢只對直接呼叫本機服務的程式有作用。`Lane.admit()` 直接透過 `libSystem.sysctlbyname` 讀取 `kern.memorystatus_vm_pressure_level`，在 critical 記憶體壓力時提前以 `Overloaded` 退流，防止統一記憶體跌入 Swap。

針對混合難度文件，`auto-ocr` 提供雙階段路由（`services/ocr/src/pipeline/router.py` 與 `worker.py`）：前檢若為 `blurry_fax`，直轉 `:8004` 的 `paddleocr-vl`，此時 `lines` 是空的。其餘頁面先走 `pp-ocr`，再於 `low_quality`、`blurry_fax`、`vertical_layout` 或 `low_line_confidence`（信心低於 0.50 的行占全頁字數一成以上）時升級。整頁中位信心偏低本身不升級：在 MDPBench 公開頁上，原本只因中位信心低於 0.88 而改送的 10 頁，模型的字元錯誤率是 8.8 %，`pp-ocr` 是 6.6 %；比對前把標準答案與兩邊輸出的 LaTeX 記號都去掉則是 2.6 % 對 4.1 %，但模型交回的文字就帶著這些記號（量測於 M4 Pro，2026-12）。直書比例看的是整頁轉正後的行，橫躺著拍的橫書頁面不算直書。送給 VLM 的是管線讀的那一頁（轉正、RGB、8 位元、透明底鋪在紙上、淡或暗的色階拉開），不是原始檔。升級成功時整頁 `text` 換成 VLM 輸出；後檢升級仍保留 `pp-ocr` 的行框。`document.v1` 的 `warnings` 會說這一頁是模型寫的（`vision_model_text`），或該送模型但沒拿到回答（`vision_model_failed`）。`:8004` 不通、太忙或超過 120 秒沒回、回答是空的，或寫到 `MLX_OCR_MAX_TOKENS` 被截斷時，退回 `pp-ocr`；文件 API 存下的就是這份結果，不會再送一次。浮水印不另外判斷：它的灰階和灰紙、陰影、摺痕分不開，有浮水印的頁面和其他頁一樣，看品質與辨識結果決定是否升級。

## 安全邊界

| 邊界 | 措施 |
| :--- | :--- |
| 網路 | 閘道與服務只聽 `127.0.0.1`；對外的加密由 Cloudflare 的 TLS 或 WireGuard 提供，`cloudflared` 與 `wireproxy` 都只往外連；內部網路的加密由 Caddy 提供，只有它在內部網路介面監聽 |
| 誰看得到明文 | 在伺服器上、經 SSH tunnel、WireGuard 或內部 HTTPS 呼叫時只有兩端；經 Cloudflare Tunnel 時還有 Cloudflare。傳輸以外沒有另一層內容加密，OCR 必須讀到影像 |
| 落地 | 文件 API 寫進硬碟的內容以每份文件的金鑰加密，見[落地加密](security.md#文件-api-的落地加密) |
| 管理面 | Tunnel 與內部 HTTPS 的設定只公開呼叫路徑，管理介面與管理路由走 SSH tunnel；WireGuard 的對端連得到管理介面，由登入與對端的網路限制擋；API 文件預設關閉（`API_DOCS=true` 才開）；模型只能在 `gateway/config.yaml` 增減，管理介面不行 |
| 身分 | 呼叫端用虛擬金鑰；主金鑰只做管理 |
| 文件 API | 閘道轉送到服務；閘道只免驗 `POST /v1/documents` 與分段續傳（原樣串流），服務對每個請求向閘道確認金鑰、授權與模型，工作依使用者隔離；這條轉送路由到不了服務的其他端點 |
| 密鑰 | 存 Keychain，不寫進檔案或行程參數 |
| 資料庫 | 專用的非超級使用者角色；存進去的憑證以 salt key 加密 |
| 內容 | 輸入與結果不寫紀錄；用量紀錄留 90 天 |
| 輸入 | 只收上傳的檔案與 data URI、不抓網址；請求上限 32 MB、影像上限 5000 萬像素 |
| 對外連線 | 閘道不向外抓價目表、公告與範本，也不送遙測（`gateway/run.sh`） |
| 部署 | 只部署 CI 通過的提交；自動更新另外要求版本標籤有可信金鑰的簽章 |
| 供應鏈 | 版本與雜湊鎖定。OCR 服務與 MLX OCR 服務的權重皆固定 revision 並核對雜湊 |
