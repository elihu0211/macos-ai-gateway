# 架構

[English](../en/architecture.md) · **繁體中文**

給要維護或評估本閘道的人：元件怎麼接、請求怎麼走、為什麼這樣設計。安裝步驟見[伺服器部署](deploy-server.md)，請求欄位見 [API](api.md)，設定值見[設定](configuration.md)。

## 完整流程

```mermaid
---
config:
  look: neo
---
flowchart TB
  subgraph entry["入口"]
    direction LR
    C["呼叫端<br/>影像或 PDF"] --> L["LiteLLM :4000<br/>金鑰、路由"] --> W["OCR 服務 :8001<br/>拆頁、排隊"]
  end
  subgraph prep["前處理：pp-ocr、hybrid-ocr"]
    direction LR
    O["整頁轉正<br/>PP-LCNet"] --> P["解析度與傾斜"] --> D["找行框<br/>PP-OCRv6 det"]
  end
  subgraph read["每一行"]
    direction LR
    A["PP-OCRv6"] --> R{{"逐字仲裁"}}
    B["SikaDeer-Flash<br/>hybrid-ocr 才有"] --> R
  end
  T["第三讀<br/>SikaDeer-OCR<br/>只看這一行"]
  MK["標 ⟦…⟧<br/>人工覆核"]
  LINES["行文字與框"]
  S["版面與表格組合<br/>PP-DocLayoutV3<br/>框線或 SLANet_plus"]
  FULL["整頁轉正後<br/>SikaDeer-OCR<br/>讀整頁"]
  AV["Apple Vision"]
  RES["回應"]
  entry --> prep --> read
  read -->|"一致或分得出"| LINES
  read -->|"中文爭議行"| T
  read -->|"編號、數字爭議行"| MK
  T -->|"附和任一讀法"| LINES
  T -->|"其他"| MK
  MK --> LINES
  LINES -->|"text"| RES
  LINES -->|"markdown、json"| S
  S --> RES
  entry -->|"sikadeer-ocr、kv"| FULL
  entry -->|"apple-vision"| AV
  FULL --> RES
  AV --> RES
  style entry fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style prep fill:transparent,stroke:#64748b,stroke-width:1.5px
  style read fill:transparent,stroke:#f59e0b,stroke-width:1.5px
```

每一行由兩個不生成文字的讀取器各讀一次，語言模型只看中文爭議行與整頁欄位抽取。`pp-ocr` 只有 PP-OCRv6 一讀，不仲裁、沒有覆核標記。模組對照與仲裁規則見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)。

## 元件

```mermaid
---
config:
  look: neo
---
flowchart TB
  C["呼叫端<br/>OpenAI SDK、上傳程式"]
  A["管理者瀏覽器"]
  E["Caddy 或 Cloudflare Tunnel<br/>選用，TLS"]
  subgraph gw["閘道：LiteLLM Proxy，4000 埠"]
    direction LR
    L["驗金鑰與模型權限<br/>記用量"] ~~~ U["管理介面"]
  end
  subgraph sv["OCR 服務，8001 埠，只聽本機"]
    direction LR
    W["HTTP、上限、佇列"]
    W -->|"apple-vision、pp-ocr"| F["fast × N<br/>Apple Vision、PP-OCRv6、版面與表格"]
    W -->|"hybrid-ocr"| R["dual × N<br/>PP-OCRv6＋SikaDeer-Flash"]
    W -->|"中文爭議行、sikadeer-ocr、kv"| U1["full × 1<br/>SikaDeer-OCR"]
  end
  D[("PostgreSQL<br/>金鑰、模型、用量")]
  C --> E
  E --> gw
  A --> gw
  gw --> sv
  gw --> D
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style sv fill:transparent,stroke:#10b981,stroke-width:1.5px
```

只有閘道面向呼叫端。服務靠只聽本機保護；只有[文件 API](documents-api.md)另外自己向閘道確認金鑰。

| 元件 | 做什麼 | 不做什麼 | 倉庫位置 |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | 金鑰、權限、用量、管理介面 | 推論 | `gateway/` |
| 服務前端 | HTTP、大小上限、入場控管、佇列、看管工作程序 | 辨識 | `services/ocr/worker.py`、`lib/aigw/queueing.py` |
| `fast` 行程 | 解碼影像、Apple Vision、PP-OCRv6、版面與表格組合 | HTTP | `services/ocr/jobs.py`、`vision.py` |
| `dual` 行程 | 前處理、偵測、兩個 CTC 讀取器、仲裁 | HTTP、語言模型 | `services/ocr/src/pipeline/` |
| `full` 行程 | 爭議行第三讀、`kv` 與 `sikadeer-ocr` | HTTP | `services/ocr/src/recognizers/sikadeer_full_reader.py` |
| 去識別化服務 | 在辨識結果中找出個資並塗掉；用 Apple Vision 找人臉與條碼 | 讀頁面：它向本機的 OCR 服務要辨識結果 | `services/redact/` |
| 文件工作 | 整份 PDF 的拆頁、排程、重試、續跑與到期刪除；狀態存服務自己的 SQLite | 把內容寫進閘道資料庫 | `services/ocr/documents/` |
| PostgreSQL | 閘道的狀態 | 輸入與結果（從不寫入） | `scripts/setup.sh`、`scripts/backup.sh` |

```text
config/           所有設定與預設值，腳本與服務都讀這一份
gateway/          LiteLLM 設定與啟動腳本
services/<name>/  一個模型服務一個資料夾：程式、相依、埠號、冒煙測試
lib/aigw/         各服務共用的排隊元件
clients/python/   給應用程式的 OCR 介面客戶端：型別化結果、重試（只用標準函式庫）
scripts/          建置、常駐服務、更新、備份、TLS 代理
deploy/           Caddy 與 Cloudflare Tunnel 設定
```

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
      P["proxy，選用<br/>Caddy"]
      G["gateway"]
      S["每個服務一個<br/>ocr"]
      B["backup<br/>每天 03:30"]
    end
    DB[("PostgreSQL<br/>brew services")]
    K["登入 Keychain<br/>四筆密鑰"]
    F["models/、logs/、backups/"]
    H["GPU（Metal）<br/>Neural Engine"]
  end
  R -->|"update.sh：由你執行時拉取"| srv
  C -->|"HTTPS"| P
  P --> G
  A -->|"4000 埠 /ui"| G
  G --> S
  G --> DB
  B --> DB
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
  C->>L: 影像與虛擬金鑰
  L->>L: 驗金鑰與權限
  L->>S: 轉送
  alt 佇列有位置
    S->>D: 影像
    D-->>S: 雙讀、仲裁結果<br/>爭議行裁圖
    opt 有中文爭議行且 full 有位
      S->>F: 裁圖併批
      F-->>S: 第三讀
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
- **一個工作者一個程序。** 當掉、卡住（`OCR_JOB_TIMEOUT`）或用太多記憶體，只損失一個工作；該程序換新，HTTP 服務照常回應。
- **MB 數也有上限。** 佇列只數件數，但 1.9 KB 的 PDF 就能讓一個程序用到 700 MB，等待中的 119 件請求也可能每件 32 MB。所以服務每秒讀 10 次工作中程序的記憶體，超過上限就換掉；請求內文則在讀取之前先預留記憶體。讀的是 `phys_footprint`，它包含 GPU 記憶體，常駐大小（RSS）不含。`RLIMIT_AS` 試過兩種惡意 PDF，只擋得住一種（查證於 2026-12）。
- **呼叫端走了就不做。** 等待中斷線的請求直接丟棄。
- **併批。** 同時在等的爭議行併成一次解碼呼叫，上限 `OCR_BATCH_LINES`，同尺寸的裁圖共用一批。
- **不冷卻。** LiteLLM 預設把失敗的後端暫停一段時間。這裡每個模型只有一個後端，暫停等於全部拒絕。

### 用程序，不用執行緒

Apple Vision 在一個程序內一次只跑一個辨識，加執行緒沒有用，加程序才有（M4 Pro、8 個效能核心、合成頁面、只量 Vision，查證於 2026-12）：

| Vision 程序數 | 1 | 2 | 4 | 6 | 8 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| 每分鐘頁數 | 210 | 390 | 700 | 960 | 1160 |

每個程序約 0.5 GB。預設取效能核心數的一半，其餘留給閘道、資料庫與解碼。

### 像素直接交給 Vision

把照片編碼成 PNG 再交給 Vision，花的時間比辨識還多。改把解碼後的像素包成 `CGImage`：1200 萬像素照片從 0.89 秒降到 0.33 秒，結果完全相同（查證於 2026-12）。

### 推論在 CPU

偵測與兩個 CTC 讀取器用 ONNX Runtime 的 `CPUExecutionProvider`，完整版用 PyTorch CPU，Apple Vision 也指定 CPU 運算裝置。純 CPU 下解碼器每行約 0.7 秒，只有爭議行需要它。要換速度時把 `full.device` 改成 `mps`，約快 3 倍（查證於 2026-12）。

### 記憶體：按峰值配

併發負載下 `full` 行程峰值 6.4 GB、`dual` 各約 2.5 GB、`fast` 各約 1 GB（做過 `markdown`、`json` 後約 1.6 GB），合計約 16 到 19 GB；48 GB 的機器還有約 29 GB 給系統、閘道與資料庫（量測於 24 GB 的 M4 Pro，查證於 2026-12）。`redact` 程序處理 5000 萬像素的頁面時峰值 1.9 GB。[預設上限](configuration.md#ocr-服務)至少是這些峰值的兩倍；`full` 沒有上限，因為在 `mps` 上沒量過。行程與執行緒數見 [`ocr_config.yaml`](../../services/ocr/config/ocr_config.yaml)。

### 原生、不用容器

macOS 上的 Linux 容器跑在虛擬機裡，用不到 Metal 與 Apple Vision。所以相依走 Homebrew、服務走 launchd、密鑰走 Keychain。

### LaunchAgent 而不是 LaunchDaemon

密鑰存在使用者的登入 Keychain，服務因此以該使用者 session 裡的 LaunchAgent 執行。工作標為 `Interactive`（否則 launchd 會節流 CPU 與 I/O），可開檔案數設為 8192（預設 256）。代價是重開機後要有人登入，見[伺服器部署](deploy-server.md#2-決定重開機後怎麼恢復)。

### 以 git 為唯一事實來源，不用 GitOps 控制器

程式、設定、lockfile、服務定義都在 git；機器差異只放 `settings.env`。由人在伺服器上執行 `update.sh`。每個服務實際推論一次通過，才算更新成功，否則退回。

| 做法 | 採用 | 原因 |
| :--- | :--- | :--- |
| 由人執行 `update.sh` 拉取 | 是 | 單機上可回滾、可追溯，不多任何常駐元件 |
| Argo CD、Flux 等控制器 | 否 | 它們調和的是 Kubernetes 叢集 |
| 排程自動拉取 | 否 | 推上公開倉庫的內容會直接在伺服器上執行 |

### TLS 是獨立的一塊

閘道只聽本機。面向其他機器的東西放在它前面：區網用內附的 Caddy，網際網路用 Cloudflare Tunnel。見[讓其他機器連入](deploy-server.md#10-讓其他機器連入)。

### 已處理掉的相依問題

| 問題 | 原因 | 本倉庫的做法 |
| :--- | :--- | :--- |
| `/ui` 回 404 | LiteLLM 1.114.x 的 PyPI 套件沒帶管理介面（[BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358)，查證於 2026-12） | 釘 1.113.7；`setup.sh` 會檢查介面檔案在不在 |
| pip 裝完連不上資料庫 | `proxy` extra 不含 Prisma | 加裝 `extra-proxy` 並 `prisma generate` |
| 報表 view 建不起來 | LiteLLM 以英文錯誤訊息判斷，非英文語系的 PostgreSQL 回自己的語言 | 只把 `litellm` 資料庫的 `lc_messages` 設為 `C` |

## 安全邊界

| 邊界 | 措施 |
| :--- | :--- |
| 網路 | 閘道與服務只聽 `127.0.0.1`；TLS 由 Caddy 或 Cloudflare Tunnel 提供 |
| 誰看得到明文 | 經 Caddy 只有這台 Mac；經 Cloudflare Tunnel 還有 Cloudflare。TLS 以外沒有另一層內容加密，OCR 必須讀到影像 |
| 管理面 | Caddy 只讓 `PROXY_ADMIN_RANGES`（預設本機）開管理介面與管理路由；範例 tunnel 設定只公開呼叫路徑；API 文件預設關閉（`API_DOCS=true` 才開）；模型只能在 `gateway/config.yaml` 增減，管理介面不行 |
| 身分 | 呼叫端用虛擬金鑰；主金鑰只做管理 |
| 文件 API | 閘道轉送到服務；閘道只免驗 `POST /v1/documents`，服務對每個請求向閘道確認金鑰、授權與模型，工作依使用者隔離；這條轉送路由到不了服務的其他端點 |
| 密鑰 | 存 Keychain，不寫進檔案或行程參數 |
| 資料庫 | 專用的非超級使用者角色；存進去的憑證以 salt key 加密 |
| 內容 | 輸入與結果不寫紀錄；用量紀錄留 90 天 |
| 輸入 | 只收 data URI、不抓網址；請求上限 32 MB、影像上限 5000 萬像素 |
| 供應鏈 | 版本與雜湊鎖定；權重固定 revision，因為它帶有載入時執行的程式碼 |
