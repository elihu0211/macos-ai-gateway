# 伺服器部署

[English](../en/deploy-server.md) · **繁體中文**

把一台 Apple Silicon Mac 從空機裝到可以收請求。需要系統管理員帳號、網路、Hugging Face 帳號（只用 `apple-vision`、`pp-ocr` 可跳過步驟 6），磁碟建議留 10 GB 以上（權重約 3 GB，另有 Python 環境與資料庫備份）。原理見[架構](architecture.md)（[記憶體用量](architecture.md#記憶體按峰值配)也在那裡），出錯看[故障排除](troubleshooting.md)。

指令在 zsh（macOS 預設）執行。除了步驟 1、2，都能透過 SSH 做。

## 1. 系統設定

「系統設定 → 一般 → 共享」開啟**遠端登入**（SSH）與**螢幕共享**。

「一般 → 軟體更新 → 自動更新」關閉**安裝 macOS 更新項目**：無人值守的重開機會讓服務停在等待登入。改在維護時段手動更新。

讓機器不睡眠、復電自動開機（`autorestart` 只有桌上型支援）：

```bash
sudo pmset -a sleep 0 disksleep 0 womp 1
```

```bash
sudo pmset -a autorestart 1
```

用 `pmset -g custom` 確認 `sleep` 是 0。

## 2. 決定重開機後怎麼恢復

服務在使用者**登入桌面後**才會啟動。二選一：

| 方案 | 重開機後 | 代價 |
| :--- | :--- | :--- |
| FileVault 開（預設） | 有人解鎖登入才恢復 | 停電後服務會停到有人處理 |
| FileVault 關、開自動登入 | 自己恢復 | 能接觸到機器的人開機就進到已登入的帳號，資料庫與 Keychain 都可用 |

建議 FileVault 開。macOS 26 起，開了遠端登入的 Mac 重開後可用 SSH 輸入密碼解鎖磁碟（`man apple_ssh_and_filevault`）；之後仍要登入桌面服務才起得來，用螢幕共享登入。

要自動登入：「系統設定 → 使用者與群組 → 自動登入」。

## 3. 透過 SSH 時解鎖 Keychain

SSH session 裡登入 Keychain 是鎖著的，安裝、更新、備份前先解鎖：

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

Homebrew 的 PostgreSQL 預設本機連線不驗密碼（`trust`）。其他人也能登入的機器請改為要密碼：替自己設密碼、存進 `~/.pgpass`，再把 `pg_hba.conf` 的 `trust` 改成 `scram-sha-256`。`setup.sh` 會讀 `~/.pgpass`。`healthcheck.sh` 會實際試一次不帶密碼能否連入，能連就提出警告。

```bash
export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"
```

```bash
psql -d postgres -c '\password'
```

```bash
read -rs "PW?再輸入一次同樣的密碼: " && echo && printf '*:*:*:%s:%s\n' "$USER" "$PW" >> ~/.pgpass && chmod 600 ~/.pgpass; unset PW
```

```bash
sed -i '' -E 's/trust$/scram-sha-256/' /opt/homebrew/var/postgresql@18/pg_hba.conf && brew services restart postgresql@18
```

## 5. 取得程式並建置

```bash
git clone https://github.com/elihu0211/macos-ai-gateway.git ~/macos-ai-gateway
```

不要放在 `~/Documents`、`~/Desktop`、`~/Downloads`，launchd 服務讀不到。

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

它依 lockfile 安裝、建立四筆 Keychain 項目與 `litellm` 資料庫，結束時印出 `Done.` 可重跑，既有金鑰與資料不會被換掉。

**立刻把 salt key 存進密碼管理器。** 弄丟它，資料庫裡加密的憑證就解不開：

```bash
security find-generic-password -a "$USER" -s LITELLM_SALT_KEY -w
```

## 6. 下載 SikaDeer 權重

PP-OCRv6 在步驟 5 的 `setup.sh` 已下載。兩個 SikaDeer 模型要先在模型頁同意條款（自動核准）：[sikadeer-flash-ocr](https://huggingface.co/OpenFormosa/sikadeer-flash-ocr)（`hybrid-ocr` 必需）與 [sikadeer-ocr](https://huggingface.co/OpenFormosa/sikadeer-ocr)（爭議行第三讀與 `sikadeer-ocr`、結構化任務）。建一把只勾「Read contents of gated repos you can access」的 fine-grained token，存進 Keychain（貼上後按 Enter，畫面不顯示）：

```bash
read -rs "KEY?HF_TOKEN: " && echo && printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

Flash（約 130 MB）由腳本下載並核對雜湊：

```bash
cd ~/macos-ai-gateway && services/ocr/fetch.sh
```

完整版約 2.5 GB。固定 `--revision` 不要拿掉：權重倉庫的 `barbet/` 是載入時會執行的 Python 程式碼。

```bash
cd ~/macos-ai-gateway && HF_TOKEN="$(security find-generic-password -a "$USER" -s HF_TOKEN -w)" uv run --project services/ocr hf download OpenFormosa/sikadeer-ocr --revision e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012 --local-dir models/sikadeer-ocr
```

```bash
cd ~/macos-ai-gateway/models/sikadeer-ocr && shasum -a 256 -c SHA256SUMS
```

每一行都要是 `OK`。另一台已下載過的機器可直接複製 `models/sikadeer-ocr`。執行期不需要 token，下載完可以到 Hugging Face 撤銷。

## 7. 裝成常駐服務

使用者已登入桌面時：

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

首次啟動要載入模型。下面這支會等到就緒，再讓每個引擎實際辨識一次，最後印出 `healthy`：

```bash
cd ~/macos-ai-gateway && scripts/healthcheck.sh
```

再看各工作的狀態：

```bash
cd ~/macos-ai-gateway && scripts/service.sh status
```

`ocr`、`redact`、`gateway` 應為 `running`，`ocr` 與 `redact` 的健康狀態都是 `"status":"ok"`，OCR 的 `fast`、`dual`、`full` 都是 `ready`，readiness 為 `healthy`；`backup` 顯示 not running 正常。`full` 為 `absent` 代表沒有完整版權重：`hybrid-ocr` 仍可用，爭議行只做標記。

```bash
grep "SikaDeer-OCR loaded" ~/Library/Logs/macos-ai-gateway/ocr.log
```

`full` 行程一行，行尾是 `on mps`（`full.device` 設為 `cpu` 或沒有 Apple GPU 時是 `on cpu`）。

## 8. 發金鑰

從自己的電腦開 SSH tunnel，瀏覽 <http://127.0.0.1:4000/ui>：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

帳號 `admin`，密碼在伺服器上讀：

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

在 **Virtual Keys** 為每個呼叫端建一把，限定模型、預算、速率與到期日。沒填上限的金鑰套用[預設值](configuration.md#閘道與存取)：同時 16 件、每分鐘 600 件。之後[改用個人管理員帳號](operations.md#改用個人管理員帳號)。

## 9. 試打四種呼叫

另發一把測試用的金鑰，它能用所有模型與[文件 API](documents-api.md)。別名不能重複，重跑前先在管理介面刪掉舊的：

```bash
cd ~/macos-ai-gateway && OCR_API_KEY="$(scripts/documents-key.sh new acceptance)" && export OCR_API_KEY
```

辨識一張影像，印出範例上的文字：

```bash
cd ~/macos-ai-gateway && uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr samples/hello.png
```

同一張影像直接上傳到 `/v1/ocr`，印出 JSON，文字在 `pages[0].text`：

```bash
cd ~/macos-ai-gateway && curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=hybrid-ocr -F file=@samples/hello.png
```

同一張影像改走文件 API（上傳、等結果、刪除），印出辨識結果：

```bash
cd ~/macos-ai-gateway && python3 services/ocr/examples/documents.py samples/hello.png
```

去識別化，印出一行 JSON 並寫出 `/tmp/redacted.png`。範例影像沒有個資，`found` 是空的：

```bash
cd ~/macos-ai-gateway && python3 services/redact/examples/redact.py samples/hello.png /tmp/redacted.png
```

沒下載 SikaDeer 權重時，`client.py` 與 `curl` 的模型改 `pp-ocr`，`documents.py` 加 `--model pp-ocr`。驗完在管理介面的 **Virtual Keys** 刪掉 `acceptance`。

## 10. 讓其他機器連入

閘道只聽本機。呼叫端都在伺服器上就跳過；其他機器經 Cloudflare Tunnel 連入：`cloudflared` 從伺服器往外連到 Cloudflare，不必開對內的埠。需要一個[由 Cloudflare 管理 DNS 的網域](https://developers.cloudflare.com/fundamentals/manage-domains/add-site/)，以下以 `ai.example.com` 為例。

| | Cloudflare Tunnel（查證於 2026-12） |
| :--- | :--- |
| 憑證 | 公開憑證，呼叫端不用裝東西。[只涵蓋根網域與一層子網域](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/)，不要用 `api.ai.example.com` 這種兩層名稱 |
| 資料路徑 | 經過 Cloudflare，並在那裡解密 |
| 上限 | Free、Pro [上傳 100 MB](https://developers.cloudflare.com/cache/concepts/default-cache-behavior/)；[125 秒內要回應](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)，否則回 524 |
| 防火牆 | 只需[對外 7844 埠](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/configure-tunnels/tunnel-with-firewall/)：UDP 走 QUIC，不通時改用 TCP |

**不能讓第三方看到的文件不要走這裡。** 在伺服器上處理，或用步驟 8 的 SSH tunnel 呼叫 `http://127.0.0.1:4000`，內容到這台 Mac 才解開。

### 建立 Tunnel

在伺服器上執行。`login` 會印出網址，用自己電腦的瀏覽器打開、點選網域並按授權：

```bash
brew install cloudflared
```

```bash
cloudflared tunnel login
```

```bash
cloudflared tunnel create macos-ai-gateway
```

```bash
cloudflared tunnel route dns macos-ai-gateway ai.example.com
```

### 只公開呼叫路徑

```bash
cp ~/macos-ai-gateway/deploy/cloudflared.example.yml ~/.cloudflared/config.yml && chmod 600 ~/.cloudflared/config.yml
```

在 `~/.cloudflared/config.yml` 填入 `create` 印出的 UUID（兩處）、使用者名稱與主機名，再確認規則有效，而且管理介面對到 `http_status:404`：

```bash
cloudflared tunnel ingress validate
```

```bash
cloudflared tunnel ingress rule https://ai.example.com/ui
```

告訴閘道本機有代理，讓它採用轉送來的來源位址：

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo 'TRUST_LOCAL_PROXY=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

不要在 `settings.env` 設 LiteLLM 的 `PROXY_BASE_URL`：設了之後，經 SSH tunnel 登入管理介面會被導到對外網址。

### 設成常駐服務

```bash
cloudflared service install
```

不要加 `sudo`：加了會改讀 `/etc/cloudflared`。不加時它在登入後啟動，和閘道一樣。

`cloudflared` 2026.12.2 沒有把 `tunnel run` 寫進服務定義，服務會一直重啟，紀錄寫著 ``use `cloudflared tunnel run` to start tunnel``（查證於 2026-12）。補上這兩個參數，只做一次，再重新載入：

```bash
plist=~/Library/LaunchAgents/com.cloudflare.cloudflared.plist; plutil -insert ProgramArguments -string tunnel -append "$plist" && plutil -insert ProgramArguments -string run -append "$plist"
```

```bash
launchctl bootout gui/$(id -u)/com.cloudflare.cloudflared; sleep 2; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.cloudflare.cloudflared.plist
```

紀錄在 `~/Library/Logs/com.cloudflare.cloudflared.err.log`，出現四行 `Registered tunnel connection` 就是連上了。之後改了 `config.yml`，用 `launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared` 重啟。

`~/.cloudflared/` 裡有兩份憑證（[權限說明](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/local-management/tunnel-permissions/)）：

| 檔案 | 能做什麼 | 怎麼處理 |
| :--- | :--- | :--- |
| `cert.pem` | 管理帳號裡**所有** Tunnel，至少 10 年有效 | 執行時用不到，建好就刪；要再管理時重新 `login`。外洩時到 Cloudflare 的 **My Profile → API Tokens** 刪掉 Cloudflare Tunnel API Token |
| `<UUID>.json` | 只能執行這一個 Tunnel | 留在伺服器，不要外傳 |

### Cloudflare 的設定

在該網域底下設定。前兩項只影響這個主機名：

| 設定 | 做法 | 原因 |
| :--- | :--- | :--- |
| HTTP 轉 HTTPS | **Rules → Create rule → Redirect Rule**，Wildcard pattern：`http://ai.example.com/*` → `https://ai.example.com/${1}`，301，保留 query string（[官方範例](https://developers.cloudflare.com/rules/url-forwarding/examples/redirect-admin-https/)） | 預設 `http://` 也連得到。轉址擋不住第一個請求：金鑰已經以明文送出，要換掉 |
| 關閉 Browser Integrity Check | **Rules → Create rule → Configuration Rule**，條件 `http.host eq "ai.example.com"`，關閉 **Browser Integrity Check**（[官方說明](https://developers.cloudflare.com/waf/tools/browser-integrity-check/)） | 預設開啟，會擋掉 Python `urllib` 的預設 User-Agent，回 403 `error code: 1010` |
| 不要開 Bot Fight Mode | 維持關閉 | 它可能擋下 API 呼叫，而且[不能用規則排除](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/) |
| 最低 TLS 版本 | **SSL/TLS → Edge Certificates → Minimum TLS Version** 選 1.2 | 預設是 1.0，Cloudflare 對企業內部應用[建議 1.2](https://developers.cloudflare.com/ssl/reference/protocols/)。**會影響整個網域**；單一主機名要付費的 Advanced Certificate Manager |

### 確認

從另一台電腦執行，依序要得到 401 與 404：

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/v1/models
```

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/ui
```

呼叫端用 `https://ai.example.com/v1`。這個位址任何人都連得到，每個呼叫端給各自的金鑰並設速率上限。只想讓特定機器連入時，可以在 Cloudflare 加 [Access 服務權杖](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/)或[用戶端憑證](https://developers.cloudflare.com/ssl/client-certificates/)（本專案未實測）。

## 11. 驗收

| 檢查 | 通過條件 |
| :--- | :--- |
| 重開機後依步驟 2 的方案恢復 | `scripts/service.sh status` 每個服務都是 `running` |
| 步驟 9 的四種呼叫 | 三種辨識都印出文字，去識別化寫出影像 |
| `scripts/backup.sh` | 印出備份檔路徑 |
| 用自己的實際文件跑各模型 | 錯誤率可接受（[實測](ocr-evaluation.md)數字不代表你的文件） |
| 有做步驟 10 時，從另一台機器呼叫 | `https://` 成功，`/ui` 被拒 |
| [壓測](operations.md#調整併發) | 定出程序數 |
