# 快速上手

在自己的 Apple Silicon Mac 上，用本倉庫的 OCR 服務與範例影像送出第一個請求，並在管理介面建一把 API 金鑰。範例用 `apple-vision`；`setup.sh` 會下載全部模型（OCR 服務約 2.7 GB，兩個 MLX 倉庫合計約 4.9 GB），並核對 OCR 服務模型的雜湊。要裝成長期運行的機器見[伺服器部署](deploy-server.md)。

需要 [Homebrew](https://brew.sh/)、Hugging Face 帳號與三個終端機分頁。

## 1. 安裝工具

```bash
brew install uv caddy
```

## 2. 取得程式並建置

先[取得模型授權](deploy-server.md#5-取得模型授權)：在兩個 SikaDeer 模型頁同意條款，並把 token 存進 Keychain。

```bash
git clone https://github.com/elihu0211/ai-gateway.git ~/macos-ai-gateway
```

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

腳本依 lockfile 安裝相依、下載模型與 `bifrost-http`（核對雜湊）並把主金鑰與文件密鑰存進 Keychain，最後印出 `Done.`

## 3. 啟動 OCR 服務（第一個分頁）

```bash
cd ~/macos-ai-gateway && services/ocr/run.sh
```

看到 `Uvicorn running on http://127.0.0.1:8001` 就緒。

## 4. 啟動閘道（第二個分頁）

```bash
cd ~/macos-ai-gateway && gateway/run.sh
```

閘道會自動在 `127.0.0.1:4001` 啟動 Bifrost、在 `127.0.0.1:4000` 啟動 Caddy 邊緣分流。在第三個分頁確認：

```bash
curl -s http://127.0.0.1:4000/health/readiness
```

回應 HTTP `200` 即表示就緒。

## 5. 取得金鑰並辨識範例影像（第三個分頁）

本機開發可直接讀出 Keychain 裡的主金鑰（正式對外請改用 `BIFROST_KEYS_FILE` 發放具模型白名單的租戶金鑰，見[管理員手冊](admin-manual.md)）：

範例是 [`samples/hello.png`](../../samples/hello.png)：

![一張送貨單](../../samples/hello.png)

```bash
cd ~/macos-ai-gateway && OCR_API_KEY="$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)" && export OCR_API_KEY
```

接著執行：

```bash
uv run --project services/ocr --group client python services/ocr/client.py apple-vision samples/hello.png
```

預期輸出：

```text
Delivery note No.2026-1219
Weight 230 kg, checked
覆核完成
```

這把金鑰只准用 `apple-vision`；指令改填 `hybrid-ocr` 會得到 403。

## 8. 看紀錄

管理介面的 **Logs** 看得到這次請求的模型、狀態與耗時，看不到影像與辨識文字。

## 9. 停掉

在兩個服務分頁按 `Ctrl+C`。資料庫與金鑰保留，下次從步驟 3 開始。

## 接下來

- 換成自己的影像。回應格式與座標見 [API](api.md)。
- 要辨識手寫：把模型換成 `hybrid-ocr`（[怎麼選](ocr-models.md)）。
- 給別人用：[伺服器部署](deploy-server.md)。
