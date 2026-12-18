# 第一次跑起來

[English](../en/getting-started.md) · **繁體中文**

在自己的 Apple Silicon Mac 上，用倉庫附的範例圖完成第一次辨識，並從管理介面發一把金鑰。這裡只用 `apple-vision`，不必下載模型權重。要架成常駐伺服器看[伺服器部署](deploy-server.md)。

需要 [Homebrew](https://brew.sh/) 與三個終端機分頁。

## 1. 裝工具

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

## 2. 取得程式並安裝

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

最後一段以「完成。」開頭。過程中它依鎖檔安裝相依、把金鑰存進 Keychain、建立資料庫 `litellm`。

## 3. 啟動 worker（第一個分頁）

```bash
cd ~/macos-ocr-gateway && scripts/run-worker.sh
```

看到 `Uvicorn running on http://127.0.0.1:8001` 就好了。

## 4. 啟動閘道（第二個分頁）

```bash
cd ~/macos-ocr-gateway && scripts/run-gateway.sh
```

日誌是一行一筆 JSON，其中列出 `apple-vision`、`sikadeer-ocr`、`hybrid-ocr` 三個名稱。到第三個分頁確認：

```bash
curl -s http://127.0.0.1:4000/health/readiness
```

回應含 `"status":"healthy"` 與 `"db":"connected"`。

## 5. 登入管理介面

```bash
open http://127.0.0.1:4000/ui
```

帳號 `admin`，密碼用這行讀出：

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

## 6. 發一把虛擬金鑰

1. 左側選 Virtual Keys，按 Create New Key。
2. Key Name 填 `tutorial`，Models 選 `apple-vision`。
3. 建立後複製 `sk-` 開頭的金鑰。它只顯示這一次。

## 7. 辨識範例圖（第三個分頁）

範例圖是 [`samples/hello.png`](../../samples/hello.png)：

![兩行繁體中文的範例圖](../../samples/hello.png)

```bash
cd ~/macos-ocr-gateway && read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY && echo
```

貼上剛才的金鑰按 Enter（畫面不顯示），接著：

```bash
uv run --group client python client.py apple-vision samples/hello.png
```

應印出：

```text
台北市信義區清運紀錄
重量230公斤 覆核完成
```

這把金鑰只開了 `apple-vision`。把指令裡的模型換成 `hybrid-ocr`，會收到 403。

## 8. 看紀錄

回管理介面的 Logs，看得到剛才這筆請求的模型、狀態與耗時；看不到影像與辨識出的文字。

## 9. 停掉

兩個服務分頁各按 `Ctrl+C`。資料庫與金鑰保留，下次從第 3 步開始。

## 接下來

- 換自己的影像試試，回應格式與座標見 [API](api.md)。
- 要讀手寫：照[部署第 6 步](deploy-server.md#6-下載-sikadeer-ocr-權重)下載權重、重啟 worker，改用 `sikadeer-ocr` 或 `hybrid-ocr`（[怎麼選](models.md)）。
- 要常駐給別人用：[伺服器部署](deploy-server.md)。
