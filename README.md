# macos-ocr-gateway

OpenAI-compatible local OCR gateway for Apple Silicon Macs: Apple Vision and [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr) behind [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy), with its Admin UI backed by PostgreSQL. Native macOS services (Homebrew, launchd, Keychain), no containers.

在 Apple Silicon Mac 上自建繁體中文 OCR 服務。影像留在本機，呼叫端用 OpenAI SDK，以 `model` 參數選引擎；金鑰、模型與用量在 LiteLLM 的管理介面維護。全部原生執行，不用容器。

```mermaid
---
config:
  look: neo
---
flowchart LR
  C["呼叫端<br/>OpenAI SDK"] -->|"4000 埠"| L["LiteLLM Proxy<br/>Admin UI"]
  A["管理者瀏覽器"] -->|"/ui"| L
  L <--> D[("PostgreSQL<br/>金鑰、模型、用量")]
  L -->|"8001 埠"| W["FastAPI worker"]
  W -->|"apple-vision"| V["Apple Vision"]
  W -->|"hybrid-ocr"| B["Apple Vision 找行框<br/>同列相鄰框併起來"]
  W -->|"sikadeer-ocr"| Q["共用佇列<br/>滿了回 429"]
  B --> Q
  Q --> M["模型程序 × N<br/>各載一份 SikaDeer-OCR"]
```

## 模型怎麼選

| 模型 | 做法 | 適用 | 代價 |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision 直接輸出各行文字 | 印刷頁、螢幕截圖、清晰公文 | 不必下載模型；手寫容易讀錯 |
| `sikadeer-ocr` | 整張影像交給 SikaDeer-OCR | 手寫便條、單行、直書、字距很開的字 | 權重約 2.5 GB、記憶體預留 8 GB 以上；長邊縮到 1280 px |
| `hybrid-ocr` | Vision 找行框，SikaDeer-OCR 逐行重讀 | 填寫表單、整頁密排、手寫與印刷混排 | 同樣要載入 SikaDeer 權重；Vision 沒框到的字不會出現 |

> [!IMPORTANT]
> 手寫繁體中文：只有手寫文字的影像（便條、單行、直書）用 `sikadeer-ocr`；表單與整頁密排用 `hybrid-ocr`。依據是[辨識評測](docs/evaluation.md)，用在正式資料前請拿實際樣本驗收。

## 快速開始

Apple Silicon Mac 加 [Homebrew](https://brew.sh/)。四步跑起來（只用 `apple-vision` 不必下載權重）：

```bash
brew install uv postgresql@18 node && brew services start postgresql@18
```

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

```bash
cd ~/macos-ocr-gateway && scripts/service.sh install
```

管理介面在 <http://127.0.0.1:4000/ui>。當伺服器用、下載 SikaDeer-OCR 權重、發金鑰與呼叫，照[伺服器部署](docs/deploy-server.md)做。

## 文件

| 文件 | 內容 |
| :--- | :--- |
| [架構](docs/architecture.md) | 元件、部署與請求流程圖，設計決定與取捨 |
| [伺服器部署](docs/deploy-server.md) | 從空機到上線 |
| [維運](docs/operations.md) | 更新、備份、還原、換機、帳號、併發 |
| [故障排除](docs/troubleshooting.md) | 依症狀查 |
| [參考](docs/reference.md) | 端點、欄位、設定、腳本、檔案位置 |
| [辨識評測](docs/evaluation.md) | 各版面的錯誤率 |

## 授權

本倉庫的程式以 [MIT License](LICENSE) 釋出。相依套件依各自授權；SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。
