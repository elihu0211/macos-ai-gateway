# 架構

[English](../en/architecture.md) · **繁體中文**

給要維護或評估這套服務的人：元件怎麼串、請求怎麼走、為什麼這樣設計。要動手架設看[伺服器部署](deploy-server.md)；欄位查 [API](api.md)，設定值查[設定](configuration.md)。

## 元件

```mermaid
---
config:
  look: neo
---
flowchart LR
  C["呼叫端<br/>OpenAI SDK"]
  A["管理者瀏覽器"]
  subgraph gw["閘道：LiteLLM Proxy（4000 埠）"]
    L["驗證金鑰、模型權限<br/>記錄用量"]
    U["Admin UI"]
  end
  subgraph wk["OCR worker：FastAPI（8001 埠，只聽本機）"]
    W["解碼影像、依 model 分流"]
    V["Apple Vision"]
    Q["共用佇列<br/>滿了回 429"]
    M["模型程序 × N<br/>SikaDeer-OCR"]
  end
  D[("PostgreSQL<br/>金鑰、模型、用量")]
  C --> L
  A --> U
  L --> D
  U --> D
  L --> W
  W -->|"apple-vision、hybrid-ocr 找行框"| V
  W -->|"sikadeer-ocr、hybrid-ocr 逐行"| Q
  Q --> M
  style gw fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style wk fill:transparent,stroke:#10b981,stroke-width:1.5px
```

對外只有閘道。worker 沒有驗證，靠只聽本機保護。

| 元件 | 負責 | 不負責 | 在倉庫的哪裡 |
| :--- | :--- | :--- | :--- |
| LiteLLM Proxy | 金鑰、權限、用量、管理介面 | OCR | `litellm_config.yaml`、`gateway/`、`scripts/run-gateway.sh` |
| worker 前端 | HTTP、影像解碼、Apple Vision、排版順序、佇列 | 模型推論 | `worker.py` |
| 模型程序 | 各載一份 SikaDeer-OCR，一次處理一件 | HTTP | `engine.py` |
| PostgreSQL | 閘道的狀態 | 影像與辨識結果（不落地） | `scripts/setup.sh`、`scripts/backup.sh` |

其餘：`scripts/service.sh` 管 launchd 服務，`scripts/update.sh` 部署，`client.py` 與 `bench.py` 是呼叫端工具。

## 伺服器上的部署

```mermaid
---
config:
  look: neo
---
flowchart TB
  R["GitHub 倉庫<br/>程式、設定、鎖檔、服務定義"]
  subgraph lan["呼叫端電腦"]
    C["應用程式"]
    A["管理者（SSH 通道）"]
  end
  subgraph srv["Mac 伺服器（使用者已登入）"]
    subgraph ld["launchd LaunchAgents"]
      G["gateway<br/>常駐"]
      W["worker<br/>常駐"]
      B["backup<br/>每天 03:30"]
    end
    P[("PostgreSQL<br/>brew services")]
    K["登入 Keychain<br/>四個金鑰"]
    F["models/ 權重<br/>logs/、backups/"]
    H["GPU（Metal）<br/>Neural Engine"]
  end
  R -->|"update.sh：人執行時拉取"| srv
  C -->|"4000 埠"| G
  A -->|"4000 埠 /ui"| G
  G --> W
  G --> P
  B --> P
  G --> K
  B --> K
  W --> F
  B --> F
  W --> H
  style lan fill:transparent,stroke:#8b5cf6,stroke-width:1.5px
  style srv fill:transparent,stroke:#3b82f6,stroke-width:1.5px
  style ld fill:transparent,stroke:#10b981,stroke-width:1.5px,stroke-dasharray: 5 5
```

機器上的東西分三類：來自 git 的（可重建）、秘密（Keychain）、資料（PostgreSQL、權重、備份）。

## 一個 `hybrid-ocr` 請求

```mermaid
---
config:
  look: neo
---
sequenceDiagram
  autonumber
  participant C as 呼叫端
  participant L as LiteLLM
  participant D as PostgreSQL
  participant W as worker 前端
  participant M as 模型程序
  C->>L: 影像（data URI）與虛擬金鑰
  L->>D: 查金鑰與模型權限
  L->>W: 轉送請求
  W->>W: Apple Vision 找行框，併同列相鄰框
  alt 佇列未滿
    W->>M: 各行裁切影像（一批）
    M-->>W: 各行文字與一致度
    W-->>L: 依版面順序組成結果
    L->>D: 記錄狀態與耗時，不含內容
    L-->>C: OpenAI 格式回應
  else 佇列已滿
    W-->>L: 429 與 Retry-After
    L-->>C: 429
    Note over C: OpenAI SDK 退避後重送
  end
```

資料庫連不上時第 2 步就失敗，閘道回 503，不放行。

## 設計決定

三個模型為什麼分流、混合模式的取捨，見[模型選擇](models.md)。

### 併發：多程序、有界佇列、退回

模型一次讀一件。N 個程序各載一份，共用一個佇列；佇列有上限，滿了立刻回 429，讓呼叫端退避，而不是無限堆積到逾時。模型跑在子程序還有一個好處：它被系統結束時，HTTP 服務還在，換一組程序就好。

沒有做跨請求合批。函式庫只把縮放後格點完全相同的影像併成一批，解碼器不能左側補齊，不同尺寸的整頁併不起來。單一 `hybrid-ocr` 請求內的各行本來就合批。

LiteLLM 預設會暫停呼叫失敗的後端。這裡每個模型只有一個後端，暫停等於全部拒絕，所以關閉。

### 記憶體：按尖峰分配，不追求塞滿

N 預設是 `(實體記憶體 GB − 16) ÷ 10`，介於 1 到 4。單一模型程序尖峰約 9 GB（查證於 2026-12），保留的 16 GB 給系統、閘道、資料庫與突波。48 GB 的機器是 3 個：

| 用途 | 約略記憶體 |
| :--- | :--- |
| 模型程序 3 個 | 27 GB |
| LiteLLM 閘道 | 1.5 GB |
| worker 前端（HTTP、Vision） | 0.6 GB |
| 系統、PostgreSQL 與餘裕 | 其餘約 19 GB |

記憶體不是吞吐的瓶頸：所有模型程序共用同一顆 GPU，多開不保證更快。**多程序對吞吐的效益還沒有用真實權重量過**，要在部署機上照[維運](operations.md#調整併發)壓測決定。`apple-vision` 不另開副本，它在併發 2 就飽和（查證於 2026-12）。

### 原生執行，不用容器

macOS 上的 Linux 容器跑在虛擬機裡，用不到 Metal 與 Apple Vision。所以用 Homebrew 裝相依、launchd 管常駐、Keychain 放秘密。

### LaunchAgent 而不是 LaunchDaemon

秘密放在使用者的登入 Keychain，服務因此以 LaunchAgent 跑在該使用者的登入工作階段。代價是開機後要有人登入才會啟動；伺服器上的取捨見[伺服器部署](deploy-server.md#2-決定重開機後怎麼恢復)。

### git 是唯一來源，但不用 GitOps 控制器

程式、設定、鎖檔與服務定義都在 git，機器差異只在 `settings.env`。更新由人在伺服器執行 `update.sh`，失敗退回原版本。

| 做法 | 採用 | 原因 |
| :--- | :--- | :--- |
| 人執行 `update.sh` 拉取 | 是 | 單機可回退、可追溯，不必多養元件 |
| Argo CD、Flux 這類控制器 | 否 | 對齊對象是 Kubernetes 叢集 |
| 排程自動拉取 | 否 | 公開倉庫的內容一進來就在伺服器上執行 |

OCR 模型定義留在 `litellm_config.yaml`；管理介面只用來發金鑰、管使用者與預算。

### 相依上已處理的問題

| 狀況 | 原因 | 本倉庫的做法 |
| :--- | :--- | :--- |
| `/ui` 回 404 | LiteLLM 1.114.x 的 PyPI wheel 沒附 Admin UI（[BerriAI/litellm#59358](https://github.com/BerriAI/litellm/pull/59358)，查證於 2026-12） | 釘 1.113.7；`setup.sh` 檢查 UI 檔案是否存在 |
| pip 安裝後接不上資料庫 | Prisma 不在 `proxy` extra 裡 | 另裝 `extra-proxy` 並執行 `prisma generate` |
| 統計用的 view 建不起來 | LiteLLM 比對英文錯誤訊息，繁中環境的 PostgreSQL 回中文 | 只對 `litellm` 資料庫設 `lc_messages = 'C'` |

## 安全邊界

| 邊界 | 做法 |
| :--- | :--- |
| 網路 | 兩個服務預設只聽 `127.0.0.1`；區網開放只開閘道，且是明文 HTTP |
| 身分 | 呼叫端用虛擬金鑰；master key 只給管理 |
| 秘密 | Keychain 保存，不寫進檔案或程序參數 |
| 資料庫 | 專用的非超級使用者角色；模型憑證以 salt key 加密 |
| 內容 | 不記影像與辨識結果；用量紀錄保留 90 天 |
| 輸入 | worker 只收 data URI，不代抓遠端網址 |
| 供應鏈 | 版本與雜湊寫在鎖檔；權重固定 revision，因為其中有載入時會執行的程式 |
