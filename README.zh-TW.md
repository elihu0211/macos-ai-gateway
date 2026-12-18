<p align="center">
  <img src="docs/assets/banner.zh-TW.svg" alt="macos-ocr-gateway：在 Apple Silicon Mac 上自建繁體中文 OCR 服務" width="100%">
</p>

<h1 align="center">macos-ocr-gateway</h1>

<p align="center">
  <a href="README.md">English</a> · <b>繁體中文</b>
</p>

<p align="center">
  自己架的繁體中文文件 OCR 服務。<br>
  影像留在你的 Mac 上，應用程式用任何 OpenAI SDK 呼叫。
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT 授權"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20(Apple%20Silicon)-lightgrey" alt="macOS（Apple Silicon）">
  <img src="https://img.shields.io/badge/python-3.13-3776ab" alt="Python 3.13">
  <img src="https://img.shields.io/badge/API-OpenAI%20compatible-412991" alt="相容 OpenAI 的 API">
  <img src="https://img.shields.io/badge/containers-none-success" alt="不用容器">
</p>

<p align="center">
  <a href="#-快速開始">快速開始</a> ·
  <a href="#%EF%B8%8F-架構">架構</a> ·
  <a href="#-文件">文件</a> ·
  <a href="docs/zh-TW/api.md">API</a>
</p>

## ✨ 特色

<table>
  <tr>
    <td width="33%" valign="top"><b>🔒 資料不出門</b><br>影像與辨識結果不離開這台機器，也不寫進紀錄。</td>
    <td width="33%" valign="top"><b>🔌 相容 OpenAI</b><br>標準的 Chat Completions，用 <code>model</code> 欄位選引擎。</td>
    <td width="33%" valign="top"><b>✍️ 手寫辨識</b><br>以 SikaDeer-OCR 讀繁體中文手寫，整張或逐行。</td>
  </tr>
  <tr>
    <td valign="top"><b>🔑 管理介面</b><br>LiteLLM 的虛擬金鑰、預算與用量紀錄，存在 PostgreSQL。</td>
    <td valign="top"><b>⚙️ 原生 macOS</b><br>Homebrew、launchd、Keychain。用得到 Metal 與 Apple Vision，不用容器。</td>
    <td valign="top"><b>🔁 安全更新</b><br>一支腳本完成備份、套用、健康檢查與退回。</td>
  </tr>
</table>

## 🏗️ 架構

<img src="docs/assets/architecture.zh-TW.png" alt="呼叫端經 4000 埠的 LiteLLM 閘道，轉給只聽本機的 worker，再分流到 Apple Vision 或 SikaDeer-OCR 模型程序" width="100%">

## 👀 展示

<table>
  <tr><th>輸入</th><th><code>apple-vision</code> 的輸出</th></tr>
  <tr>
    <td width="60%"><img src="samples/hello.png" alt="兩行繁體中文的範例圖" width="100%"></td>
    <td><pre>台北市信義區清運紀錄
重量230公斤 覆核完成</pre></td>
  </tr>
</table>

內建的管理介面為每個呼叫端管理金鑰：

<img src="docs/assets/admin-ui.jpg" alt="管理介面的 Virtual Keys 頁面，列出三把金鑰" width="100%">

## 🧠 模型

| `model` | 做法 | 適用 | 需要 |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision 直接輸出各行文字 | 印刷頁、螢幕截圖 | 不必下載模型 |
| `sikadeer-ocr` | 整張影像交給 SikaDeer-OCR | 手寫便條、直書 | 權重 2.5 GB、記憶體 8 GB 以上 |
| `hybrid-ocr` | Vision 找行框，SikaDeer-OCR 逐行讀 | 填寫表單、整頁密排 | 同上 |

沒有一個模型在所有版面都最好，見[模型選擇](docs/zh-TW/models.md)與[辨識評測](docs/zh-TW/evaluation.md)。

## 🚀 快速開始

Apple Silicon Mac 加 [Homebrew](https://brew.sh/)：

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

接著到 <http://127.0.0.1:4000/ui> 登入。[第一次跑起來](docs/zh-TW/getting-started.md)帶你打出第一個請求；正式上伺服器與下載 SikaDeer-OCR 權重看[伺服器部署](docs/zh-TW/deploy-server.md)。

## 📚 文件

| 文件 | 類型 | 什麼時候看 |
| :--- | :--- | :--- |
| [第一次跑起來](docs/zh-TW/getting-started.md) | 教學 | 完成第一次辨識 |
| [架構](docs/zh-TW/architecture.md) | 說明 | 元件、流程圖與設計取捨 |
| [模型選擇](docs/zh-TW/models.md) | 說明 | `model` 填什麼、有哪些限制 |
| [伺服器部署](docs/zh-TW/deploy-server.md) | 操作指南 | 把一台 Mac 從空機架到上線 |
| [維運](docs/zh-TW/operations.md) | 操作指南 | 更新、備份、還原、帳號 |
| [故障排除](docs/zh-TW/troubleshooting.md) | 操作指南 | 依症狀查 |
| [開發](docs/zh-TW/development.md) | 操作指南 | 改程式、測試、升級、發佈 |
| [API](docs/zh-TW/api.md) | 參考 | 端點、欄位、錯誤與範例 |
| [設定](docs/zh-TW/configuration.md) | 參考 | 設定項、腳本、金鑰、檔案位置 |
| [辨識評測](docs/zh-TW/evaluation.md) | 參考 | 各版面的錯誤率 |

## 📄 授權

程式以 [MIT License](LICENSE) 釋出。SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。

建立在 [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr)、[LiteLLM](https://github.com/BerriAI/litellm) 與 Apple 的 Vision framework 之上。
