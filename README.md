# macos-ocr-gateway

OpenAI-compatible local OCR gateway for Apple Silicon Macs: Apple Vision and [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr) behind [LiteLLM Proxy](https://docs.litellm.ai/docs/simple_proxy) with its Admin UI. Native macOS services, no containers.

在 Apple Silicon Mac 上自建繁體中文 OCR 服務，影像留在本機。本頁是文件索引。

## 文件

| 文件 | 類型 | 什麼時候看 |
| :--- | :--- | :--- |
| [第一次跑起來](docs/getting-started.md) | 教學 | 在自己的 Mac 上完成第一次辨識 |
| [架構](docs/architecture.md) | 說明 | 元件怎麼串、部署與請求流程圖、設計取捨 |
| [模型選擇](docs/models.md) | 說明 | `model` 填什麼、手寫怎麼分流、有哪些限制 |
| [伺服器部署](docs/deploy-server.md) | 操作指南 | 把一台 Mac 從空機架到上線 |
| [維運](docs/operations.md) | 操作指南 | 更新、備份、還原、換機、帳號、併發 |
| [故障排除](docs/troubleshooting.md) | 操作指南 | 看到錯誤訊息或行為不對 |
| [開發](docs/development.md) | 操作指南 | 改程式、測試、升級相依、發佈 |
| [API](docs/api.md) | 參考 | 端點、請求與回應欄位、錯誤、範例 |
| [設定](docs/configuration.md) | 參考 | 設定項、腳本、金鑰、埠、檔案位置 |
| [辨識評測](docs/evaluation.md) | 參考 | 各模型在不同版面的錯誤率 |

## 授權

程式以 [MIT License](LICENSE) 釋出。SikaDeer-OCR 與其模型權重是 Apache 2.0，使用權重另須遵守 [OpenFormosa 可接受使用政策](https://openformosa.com/acceptable-use/)。
