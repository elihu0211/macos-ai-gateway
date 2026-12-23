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

閘道只聽本機。呼叫端都在伺服器上就跳過；否則在它前面加 TLS：

| | Caddy（內附） | Cloudflare Tunnel |
| :--- | :--- | :--- |
| 範圍 | 區網或 VPN | 網際網路，不必開埠 |
| 憑證 | Caddy 自己的 CA，呼叫端的程式要指定根憑證 | 公開憑證，不用裝任何東西 |
| 資料路徑 | 留在自己的網路 | 經過 Cloudflare，並在那裡解密 |
| 限制 | 自己定（32 MB） | Free、Pro 上傳 100 MB，125 秒內要回應（[Cloudflare](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)，查證於 2026-12） |

兩者擇一即可：用 Cloudflare Tunnel 就不必裝 Caddy。

### Caddy：區網

```bash
brew install caddy
```

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo "PROXY_HOSTNAME=$(scutil --get LocalHostName).local" >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

在伺服器上確認：

```bash
curl --cacert "$HOME/Library/Application Support/Caddy/pki/authorities/local/root.crt" "https://$(scutil --get LocalHostName).local/health/readiness"
```

#### 交付根憑證

呼叫端用 `https://<名稱>.local/v1`，靠 Caddy 的根憑證認出這台伺服器。根憑證不是秘密，但不能在途中被換掉，所以檔案和指紋要走**不同的管道**：

1. 在伺服器上讀出指紋：

```bash
cd ~/macos-ai-gateway && scripts/ca-fingerprint.sh
```

2. 把 `~/Library/Application Support/Caddy/pki/authorities/local/root.crt` 交給呼叫端，用什麼方式都可以。同一個資料夾的 `root.key` 是私鑰，不要交出去。
3. 指紋另外給：寫進合約或交付文件、當面給，或打事先知道的電話號碼逐字核對。和檔案放在同一封信裡沒有用，能換掉檔案的人也能換掉指紋。
4. 呼叫端對收到的檔案算一次，等號後面完全相同才使用：

```bash
openssl x509 -in root.crt -noout -fingerprint -sha256
```

5. 把檔案交給**程式**，不要裝進系統的信任區：[Python 客戶端](../../clients/python/README.md)用 `ca_file="root.crt"`，範例 `documents.py`、`redact.py` 用 `--ca-file root.crt`，OpenAI SDK 用 `SSL_CERT_FILE=root.crt`。

程式只信任這張根憑證時，企業防火牆的 SSL 檢查無法冒充伺服器：連線會失敗，內容不會外洩。這時請對方的 IT 把這台主機排除在解密之外。裝進系統信任區就沒有這層保護，因為企業自己的根憑證也在那裡；而且拿到 `root.key` 的人能對那台電腦冒充任何網站。

macOS 內建的 `curl` 即使加了 `--cacert` 仍會接受系統信任的憑證（查證於 2026-12），上面的 `curl` 只能確認連得上，不能證明途中沒有被檢查。

根憑證的效期是 10 年，只需要核對一次。伺服器憑證的效期只有 12 小時，續期時連金鑰一起換，不要拿它的指紋來核對。

#### 用戶端憑證（mTLS，選用）

預設任何拿到金鑰的電腦都能呼叫。開啟之後，代理只接受出示你簽發憑證的電腦；沒有憑證或別人簽的，請求不會被讀取。

1. 呼叫端在自己的電腦產生私鑰與請求檔，只把 `client.csr` 交給你，私鑰不傳出去：

```bash
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -pkeyopt ec_param_enc:named_curve -nodes -subj "/CN=alice-laptop" -keyout client.key -out client.csr && chmod 600 client.key
```

`ec_param_enc:named_curve` 不能省：macOS 內建的 `openssl` 預設產生的格式，代理不收。

2. 在伺服器上簽發，預設有效 365 天（第二個參數可改天數）：

```bash
cd ~/macos-ai-gateway && scripts/client-cert.sh sign client.csr > client.pem
```

第一次執行會在 `settings.env` 旁邊建立簽發用的憑證機構 `client-ca/`，並印出要加進設定的那一行。把 `client.pem` 交回呼叫端。

3. **每個呼叫端都拿到憑證之後**再開啟：把印出的 `PROXY_CLIENT_CA="…"` 加進 `settings.env`，然後重啟。一開啟，沒有憑證的呼叫端立刻連不上。

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

4. 呼叫端帶上憑證：Python 客戶端用 `client_cert="client.pem", client_key="client.key"`，範例 `documents.py`、`redact.py` 用 `--client-cert client.pem --client-key client.key`，`curl` 用 `--cert client.pem --key client.key`。OpenAI SDK 把同樣的設定交給它的 HTTP 客戶端（下面照 [openai-python 的 README](https://github.com/openai/openai-python#mutual-tls)，2026-12 查證，本專案未實測）：

```python
context = ssl.create_default_context(cafile="root.crt")
context.load_cert_chain("client.pem", "client.key")
client = OpenAI(base_url="https://<名稱>.local/v1", api_key=key,
                http_client=DefaultHttpx2Client(verify=context, follow_redirects=False))
```

限制：

- **只保護走 Caddy 的連線。** Cloudflare Tunnel 與本機（含 SSH tunnel）直接連閘道，不經過它。
- **憑證沒有和金鑰綁在一起。** 偷到金鑰的人，加上任何一張有效的憑證就能呼叫。
- **Caddy 不查撤銷清單。** 電腦遺失時停用那個人的虛擬金鑰；要讓憑證本身失效，只能刪掉 `client-ca/`、重建並全部重發。
- `client-ca/ca.key` 能簽出任何憑證，不要複製給別人。憑證到期前要重新簽發。
- 管理介面經 Caddy 開給 `PROXY_ADMIN_RANGES` 時，瀏覽器也需要憑證；或改用 SSH tunnel。

#### 上限與開放的路徑

文件上傳的大小上限另計（51 MB）。金鑰要用[文件 API](documents-api.md) 需另外授權。

只有呼叫與健康檢查路徑對所有人開放。管理介面與管理路由只給 `PROXY_ADMIN_RANGES` 裡的來源，其他回 403；繼續用 SSH tunnel，或把自己電腦的位址加進去。

### Cloudflare Tunnel：網際網路

依 [Cloudflare 文件](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)建立 Tunnel 與 DNS 名稱，複製 `deploy/cloudflared.example.yml`、改成自己的主機名，再用它執行 `cloudflared`。範本只公開呼叫路徑，管理介面不上網際網路。另外告訴閘道本機有代理：

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo 'TRUST_LOCAL_PROXY=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

不要在 `settings.env` 設 LiteLLM 的 `PROXY_BASE_URL`：設了之後，經 SSH tunnel 登入管理介面會被導到對外網址。

呼叫端用 `https://你的主機名/v1`。端點現在任何人都連得到，每個呼叫端給各自的金鑰並設速率上限。

Cloudflare 會解開 TLS，看得到檔案、金鑰與結果。不能讓第三方看到的文件改走 VPN 加 Caddy，TLS 到這台 Mac 才解開。

## 11. 驗收

| 檢查 | 通過條件 |
| :--- | :--- |
| 重開機後依步驟 2 的方案恢復 | `scripts/service.sh status` 每個服務都是 `running` |
| 步驟 9 的四種呼叫 | 三種辨識都印出文字，去識別化寫出影像 |
| `scripts/backup.sh` | 印出備份檔路徑 |
| 用自己的實際文件跑各模型 | 錯誤率可接受（[實測](ocr-evaluation.md)數字不代表你的文件） |
| 有做步驟 10 時，從另一台機器呼叫 | `https://` 成功，`/ui` 被拒 |
| [壓測](operations.md#調整併發) | 定出程序數 |
