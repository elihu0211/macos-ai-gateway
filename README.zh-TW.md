<p align="center">
  <img src="docs/assets/banner.zh-TW.svg" alt="macos-ai-gateway：在 Apple Silicon Mac 上自架 AI 閘道" width="100%">
</p>

<p align="center">
  <a href="README.md">English</a> · <b>繁體中文</b>
</p>

<p align="center">
  在 Apple Silicon Mac 上自架的 AI 閘道。<br>
  一個 OpenAI 相容端點，後面接跑在自己機器上的模型，附金鑰、用量紀錄與管理介面。
</p>

<p align="center">
  <a href="https://github.com/elihu0211/macos-ai-gateway/actions/workflows/ci.yml"><img src="https://github.com/elihu0211/macos-ai-gateway/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20(Apple%20Silicon)-lightgrey" alt="macOS on Apple Silicon">
  <img src="https://img.shields.io/badge/python-3.13-3776ab" alt="Python 3.13">
  <img src="https://img.shields.io/badge/API-OpenAI%20compatible-412991" alt="OpenAI-compatible API">
  <img src="https://img.shields.io/badge/containers-none-success" alt="No containers">
</p>

<p align="center">
  <a href="#-快速開始">快速開始</a> ·
  <a href="#-服務">服務</a> ·
  <a href="#%EF%B8%8F-架構">架構</a> ·
  <a href="#-文件">文件</a> ·
  <a href="docs/zh-TW/api.md">API</a>
</p>

## ✨ 特色

<table>
  <tr>
    <td width="33%" valign="top"><b>🔒 跑在自己的 Mac</b><br>模型在本機執行，輸入與結果不寫進紀錄。</td>
    <td width="33%" valign="top"><b>🔌 OpenAI 相容</b><br>標準 Chat Completions，另有直接收檔案的 <a href="docs/zh-TW/api.md#ocr-端點"><code>/v1/ocr</code></a> 與給整份 PDF 的非同步<a href="docs/zh-TW/documents-api.md">文件 API</a>。</td>
    <td width="33%" valign="top"><b>🚦 會排隊</b><br>有界佇列，滿了回 429；當掉或卡住的程序自動換掉。</td>
  </tr>
  <tr>
    <td valign="top"><b>🔑 金鑰與用量</b><br>LiteLLM 的虛擬金鑰、預算與用量紀錄，存在 PostgreSQL。</td>
    <td valign="top"><b>⚙️ macOS 原生</b><br>Homebrew、launchd、Keychain。用 Metal 與 Apple Vision，不用容器。</td>
    <td valign="top"><b>🔁 安全更新</b><br>備份、套用、實際推論一次，失敗就退回。</td>
  </tr>
</table>

## 🧩 服務

| 服務 | 模型 | 做什麼 | 延伸閱讀 |
| :--- | :--- | :--- | :--- |
| OCR | `hybrid-ocr`、`pp-ocr`、`sikadeer-ocr`、`apple-vision`、`auto-ocr` | 讀影像與 PDF 頁面上的文字：印刷、截圖、表單、繁體中文手寫；有框線的表格輸出成 Markdown，橫向頁面自動轉正，並回報每頁的影像品質。`auto-ocr` 先走 `pp-ocr`，難讀的頁可能改送 `paddleocr-vl` | [雙讀架構](services/ocr/docs/ARCHITECTURE.md)・[模型怎麼選](docs/zh-TW/ocr-models.md)・[實測](docs/zh-TW/ocr-evaluation.md) |
| MLX OCR | `paddleocr-vl`、`uzhi-ocr` | 在 Apple Silicon 上用 MLX 跑的視覺語言模型，會生成整頁文字；`auto-ocr` 在頁面難讀時會用到 `paddleocr-vl` | [模型怎麼選](docs/zh-TW/ocr-models.md) |
| 去識別化 | `redact` | 把影像或 PDF 上的個資擦掉，黑色或補成空白紙張都行：文字裡的身分證字號、居留證、護照、健保卡、電話、電子郵件、卡號、地址與有標籤的值（含表單的格子）、沒有標籤的姓名（用 Apple 裝置端模型），另有印章、圖片、人臉與條碼。回傳擦完的影像與擦的位置，不回內容 | [去識別化 API](docs/zh-TW/redact-api.md) |

一個服務就是 `services/` 下的一個資料夾，見[新增服務](docs/zh-TW/development.md#新增服務)。

## 🏗️ 架構

<img src="docs/assets/architecture.zh-TW.png" alt="應用程式直接或經由 Cloudflare Tunnel 呼叫 LiteLLM 閘道，閘道轉給只聽本機的 OCR、去識別化與 MLX OCR；OCR 服務用三個行程池分別跑快速引擎、雙讀與完整版" width="100%">

## 👀 範例

<table>
  <tr><th>輸入</th><th><code>apple-vision</code> 的輸出</th></tr>
  <tr>
    <td width="60%"><img src="samples/hello.png" alt="一張送貨單，兩行英文與一個中文戳記" width="100%"></td>
    <td><pre>Delivery note No.2026-1219
Weight 230 kg, checked
覆核完成</pre></td>
  </tr>
</table>

內建管理介面為每個呼叫端管理金鑰：

<img src="docs/assets/admin-ui.jpg" alt="管理介面的 Virtual Keys 頁，列出三把金鑰" width="100%">

## 📈 效能

`apple-vision`，直接打 OCR 服務，4 個 Vision 程序：

| 頁面 | 同時請求 | 每分鐘頁數 | 延遲中位數 |
| :--- | :--- | :--- | :--- |
| A4 掃描 | 1 | 170 | 0.35 秒 |
| A4 掃描 | 8 | 590 | 0.76 秒 |
| 1200 萬像素照片 | 8 | 530 | 0.88 秒 |

在 8 個效能核心的 M4 Pro 上用合成頁面量測，查證於 2026-12。小請求經過閘道約多 45 ms。請用 `bench.py` 量自己的文件。`hybrid-ocr`（純 CPU）讀合成 A4 整頁每分鐘約 46 頁，單張小圖中位數 0.25 秒。

## 🚀 快速開始

需要裝有 [Homebrew](https://brew.sh/) 的 Apple Silicon Mac：

```bash
brew install uv postgresql@18 node && brew services start postgresql@18
```

```bash
git clone https://github.com/elihu0211/macos-ai-gateway.git ~/macos-ai-gateway
```

`setup.sh` 會下載全部模型，少一個就停下，所以先[取得兩個 SikaDeer 模型的授權](docs/zh-TW/deploy-server.md#5-取得模型授權)：

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

接著到 <http://127.0.0.1:4000/ui> 登入。第一次請求照[快速上手](docs/zh-TW/getting-started.md)做；正式機器與讓其他電腦連入見[伺服器部署](docs/zh-TW/deploy-server.md)。

## 📚 文件

| 文件 | 類型 | 讀它來 |
| :--- | :--- | :--- |
| [快速上手](docs/zh-TW/getting-started.md) | 教學 | 送出第一個請求 |
| [架構](docs/zh-TW/architecture.md) | 說明 | 理解元件、排隊與設計取捨 |
| [各語言架構分工](docs/zh-TW/language-architecture.md) | 說明 | Go、Rust、Swift、C++ 與 Python 在本專案的最佳位置與重構路線 |
| [伺服器部署](docs/zh-TW/deploy-server.md) | 操作指南 | 把一台 Mac 從空機裝到上線 |
| [管理員帳號與租戶](docs/zh-TW/tenants.md) | 操作指南 | 從個人管理員帳號到各有金鑰的租戶 |
| [資安與穩定性問答](docs/zh-TW/security.md) | 說明 | 傳輸加密、資料留存、金鑰、記憶體與惡意檔案：做到哪裡、沒做到哪裡 |
| [維運](docs/zh-TW/operations.md) | 操作指南 | 更新、調校、備份、還原、管帳號 |
| [故障排除](docs/zh-TW/troubleshooting.md) | 操作指南 | 依看到的現象排除問題 |
| [開發](docs/zh-TW/development.md) | 操作指南 | 修改、測試、新增服務、升級與發佈 |
| [API](docs/zh-TW/api.md) | 參考 | 選端點、欄位、錯誤與範例；[OpenAPI](docs/openapi/ocr.yaml) |
| [用 Postman 呼叫](docs/zh-TW/postman.md) | 操作指南 | 匯入哪些檔案、設定、上傳圖片、取回表單欄位 |
| [文件 API](docs/zh-TW/documents-api.md) | 操作指南 | 送整份 PDF，追進度、取結果；[OpenAPI](docs/openapi/documents.yaml) |
| [設定](docs/zh-TW/configuration.md) | 參考 | 設定值、腳本、密鑰與檔案位置 |
| [去識別化 API](docs/zh-TW/redact-api.md) | 參考 | 把影像與 PDF 上的個資擦掉：欄位、種類、結果與限制 |
| [去識別化規格書](docs/zh-TW/redact-spec.md) | 說明 | `redact` 的範圍、需求、威脅模型、設計取捨與驗證 |
| [OCR 規格書](docs/zh-TW/ocr-spec.md) | 說明 | OCR 必須做到什麼、API 照什麼設計、和主流服務比取捨了什麼、還缺什麼 |
| [通用文件格式](docs/zh-TW/document-format.md) | 說明 | OCR、整份文件與去識別化的結構化回應 `document.v1` |
| [OCR 模型怎麼選](docs/zh-TW/ocr-models.md) | 說明 | 決定用哪個 OCR 引擎與它的限制 |
| [OCR 實測](docs/zh-TW/ocr-evaluation.md) | 參考 | 各版面的錯誤率 |

## 📄 授權

程式以 [MIT License](LICENSE) 釋出。模型各自沿用原授權：PP-OCRv6、SikaDeer-OCR、SikaDeer-Flash-OCR、PaddleOCR-VL 與 Uzhi-OCR 為 Apache 2.0；使用 SikaDeer 權重另須遵守 [OpenFormosa 使用規範](https://openformosa.com/acceptable-use/)。

建立在 [LiteLLM](https://github.com/BerriAI/litellm)、[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)、[SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr)、[PaddleOCR-VL](https://huggingface.co/mlx-community/PaddleOCR-VL-1.8-bf16)、[Uzhi-OCR](https://huggingface.co/Uzhi-AI/Uzhi-OCR-Luma-3.1) 與 Apple 的 Vision framework 之上。
