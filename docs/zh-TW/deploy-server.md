# 伺服器部署

[English](../en/deploy-server.md) · **繁體中文**

把一台 Apple Silicon Mac 從空機架到可以呼叫。需要管理員帳號、網路，以及一個 Hugging Face 帳號（只用 `apple-vision` 可略過第 6 步）。元件關係見[架構](architecture.md)，出錯查[故障排除](troubleshooting.md)。

指令以 macOS 預設的 zsh 執行。除了第 1、2 步，其餘可以透過 SSH 操作。

## 1. 系統設定

系統設定 → 一般 → 共享，打開「遠端登入」（SSH）與「螢幕共享」。

讓機器不休眠、斷電後自動開機（`autorestart` 只有桌上型機種支援）：

```bash
sudo pmset -a sleep 0 disksleep 0 womp 1
```

```bash
sudo pmset -a autorestart 1
```

用 `pmset -g custom` 確認 `sleep` 是 0。

## 2. 決定重開機後怎麼恢復

服務在該帳號**登入圖形介面後**才啟動，先選一種：

| 做法 | 重開機後 | 代價 |
| :--- | :--- | :--- |
| 開 FileVault（預設） | 有人解鎖並登入才恢復 | 斷電後服務會停到有人處理 |
| 關 FileVault，開自動登入 | 自己恢復 | 任何碰得到機器的人開機就進到已登入的帳號，能讀資料庫與 Keychain |

建議維持 FileVault。macOS 26 起，開了「遠端登入」的機器重開機後可以用 SSH 密碼解開資料卷宗（`man apple_ssh_and_filevault`）；解開後服務仍要等帳號登入，用螢幕共享登入即可。

要自動登入時：系統設定 → 使用者與群組 → 自動登入。

## 3. 透過 SSH 時解鎖 Keychain

SSH 連線裡登入 Keychain 是鎖著的，安裝、更新、備份前先解開：

```bash
security unlock-keychain
```

## 4. 安裝工具

先裝 [Homebrew](https://brew.sh/)，再裝相依並啟動 PostgreSQL：

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

Homebrew 的 PostgreSQL 本機連線預設免密碼（`trust`）。多人共用的機器要改成 `scram-sha-256`，改完後超級使用者也要輸入密碼。

## 5. 取得程式並建置

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

不要放在 `~/Documents`、`~/Desktop`、`~/Downloads`，launchd 服務讀不到。

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

它依鎖檔安裝相依、產生四個 Keychain 項目、建立資料庫 `litellm`，結尾印出「完成。」。可重複執行，不會換掉既有的金鑰與資料。

**立刻把 salt key 存進密碼管理器**，遺失後資料庫裡的模型憑證無法解密：

```bash
security find-generic-password -a "$USER" -s LITELLM_SALT_KEY -w
```

## 6. 下載 SikaDeer-OCR 權重

到[模型頁](https://huggingface.co/OpenFormosa/sikadeer-ocr)按「同意並申請」，建一把 Fine-grained token，權限只勾「Read contents of gated repos you can access」。存進 Keychain（貼上後按 Enter，畫面不顯示）：

```bash
read -rs "KEY?HF_TOKEN: " && echo && printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

下載約 2.5 GB。`--revision` 要固定：權重 repo 的 `barbet/` 含載入時會執行的 Python 程式。

```bash
cd ~/macos-ocr-gateway && HF_TOKEN="$(security find-generic-password -a "$USER" -s HF_TOKEN -w)" uv run hf download OpenFormosa/sikadeer-ocr --revision e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012 --local-dir models/sikadeer-ocr
```

```bash
cd ~/macos-ocr-gateway/models/sikadeer-ocr && shasum -a 256 -c SHA256SUMS
```

每一行都要是 `OK`。已經有另一台下載過時，直接複製 `models/sikadeer-ocr` 資料夾即可。

## 7. 裝成常駐服務

在圖形介面已登入該帳號的狀態下執行：

```bash
cd ~/macos-ocr-gateway && scripts/service.sh install
```

第一次啟動要載入模型，等一兩分鐘後確認：

```bash
cd ~/macos-ocr-gateway && scripts/service.sh status
```

`worker` 與 `gateway` 應為 `running`，`readiness` 回 `healthy`；`backup` 平時不在執行是正常的。

```bash
curl -s http://127.0.0.1:8001/health
```

回傳的 `workers` 是模型程序數，48 GB 的機器是 3。

```bash
grep "SikaDeer-OCR loaded" ~/Library/Logs/macos-ocr-gateway/worker.log
```

每個模型程序一行，結尾應是 `on mps`。

## 8. 發金鑰

在自己的電腦開 SSH 通道，瀏覽器開 <http://127.0.0.1:4000/ui>：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

帳號 `admin`，密碼在伺服器上讀出：

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

到 Virtual Keys 為每個呼叫端建一把金鑰，限定模型、預算與期限。接著照[維運](operations.md#改用個人管理員帳號)建立個人帳號。

## 9. 試打一張

在伺服器上放一張影像 `sample.png`：

```bash
cd ~/macos-ocr-gateway && read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY && echo
```

```bash
uv run --group client python client.py hybrid-ocr sample.png
```

## 10. 開給區網（需要時）

閘道預設只聽本機。要讓區網直接呼叫：

```bash
mkdir -p "$HOME/Library/Application Support/macos-ocr-gateway" && echo 'GATEWAY_HOST=0.0.0.0' >> "$HOME/Library/Application Support/macos-ocr-gateway/settings.env"
```

```bash
cd ~/macos-ocr-gateway && scripts/service.sh restart
```

金鑰、密碼與影像會以明文 HTTP 在區網傳輸，只用在信任的網路；不要直接開到網際網路。呼叫端的 `base_url` 是 `http://伺服器位址:4000/v1`。

## 11. 驗收

| 檢查 | 通過條件 |
| :--- | :--- |
| 重開機，照第 2 步的做法恢復 | `scripts/service.sh status` 兩個服務 `running` |
| `scripts/backup.sh` | 印出備份檔路徑 |
| 用實際單據各打一次三個模型 | 錯誤率可接受（[辨識評測](evaluation.md)的數字不代表你的單據） |
| 照[維運](operations.md#調整併發)壓測 | 定下 `OCR_WORKERS` |
