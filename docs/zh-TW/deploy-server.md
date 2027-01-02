# 伺服器部署

把一台 Apple Silicon Mac 從空機裝到可以收請求。需要系統管理員帳號、網路與 Hugging Face 帳號；磁碟建議留 20 GB 以上，用來放權重（OCR 服務約 2.7 GB、兩個 MLX 倉庫合計約 4.9 GB）、Python 環境與資料庫備份。原理與[記憶體用量](architecture.md#記憶體按峰值配)見[架構](architecture.md)，出錯看[故障排除](troubleshooting.md)。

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

先裝 [Homebrew](https://brew.sh/)，再裝必要工具：

```bash
brew install uv caddy
```

閘道採用單一零相依原生 Go 執行檔（`var/gateway-native`），主金鑰由 macOS Keychain 管理、應用金鑰由 `0600` 的 `BIFROST_KEYS_FILE` 管理，無須安裝 PostgreSQL 或額外資料庫。

## 5. 取得模型授權

兩個 SikaDeer 模型都是必裝的，須先登入 Hugging Face 並同意條款（自動核准）：

- [sikadeer-flash-ocr](https://huggingface.co/OpenFormosa/sikadeer-flash-ocr)：`hybrid-ocr` 的第二個讀取器。
- [sikadeer-ocr](https://huggingface.co/OpenFormosa/sikadeer-ocr)：爭議行第三讀、`sikadeer-ocr` 與結構化任務。

接著建一把只勾「Read contents of gated repos you can access」的 fine-grained token，並存進 Keychain。貼上後按 Enter，畫面不會顯示：

```bash
read -rs "KEY?HF_TOKEN: " && echo && printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

## 6. 取得程式並建置

```bash
git clone https://github.com/elihu0211/ai-gateway.git ~/macos-ai-gateway
```

不要放在 `~/Documents`、`~/Desktop`、`~/Downloads`，launchd 服務讀不到。

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

腳本會依 lockfile 安裝相依套件、編譯原生元件（`var/ocr-native.dylib` 與 `var/gateway-native`）、下載全部模型並核對雜湊，接著建立兩筆 Keychain 項目（`LITELLM_MASTER_KEY` 與 `DOCUMENTS_KEY`），結束時印出 `Done.`。此腳本可重跑：既有金鑰與資料不會被換掉，已有的模型也不會重抓。

**少任何一個模型就會停下**，並印出要到哪一頁同意條款；處理好再跑一次。另一台已下載過的機器可以先把 `models/` 複製過來。執行期不需要 token，下載完可以到 Hugging Face 撤銷。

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

`ocr`、`redact`、`mlx-ocr`、`gateway` 應為 `running`，`ocr`、`redact` 與 `mlx-ocr` 的健康狀態都是 `"status":"ok"`，OCR 的 `fast`、`dual`、`full` 都是 `ready`，readiness 為 `healthy`；`backup` 顯示 not running 正常。`full` 為 `absent` 代表沒有完整版權重：`hybrid-ocr` 仍可用，爭議行只做標記。

```bash
grep "SikaDeer-OCR loaded" ~/Library/Logs/macos-ai-gateway/ocr.log
```

`full` 行程一行，行尾是 `on mps`（`full.device` 設為 `cpu` 或沒有 Apple GPU 時是 `on cpu`）。

## 8. 發金鑰

本閘道沒有網頁管理介面（`/api/*` 一律回 `404`），請透過 `0600` 權限的 `BIFROST_KEYS_FILE` 為每個呼叫端發放具模型白名單的虛擬金鑰（一鍵建金鑰、改權限、輪替與撤銷見[管理員手冊](admin-manual.md)）：

```bash
umask 077
KEYS_FILE="$HOME/Library/Application Support/macos-ai-gateway/bifrost-keys.json"
cat > "$KEYS_FILE" <<JSON
[
  {
    "id": "vk-acceptance",
    "name": "acceptance",
    "value": "sk-bf-$(openssl rand -hex 24)",
    "models": ["*"]
  }
]
JSON
chmod 600 "$KEYS_FILE"
echo "BIFROST_KEYS_FILE=\"$KEYS_FILE\"" >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
cd ~/macos-ai-gateway && scripts/service.sh restart && scripts/healthcheck.sh
```

首次綁定 `settings.env` 後需 `restart` 一次；日後新增、修改或撤銷金鑰只需執行 `scripts/service.sh reload` 即可零停機生效。

## 9. 試打四種呼叫

把剛建立的測試金鑰放進環境變數（驗收完記得從 `bifrost-keys.json` 移除 `acceptance` 並執行 `scripts/service.sh reload`）：

```bash
cd ~/macos-ai-gateway && read -rs OCR_API_KEY && export OCR_API_KEY
```

辨識一張影像，印出範例上的文字：

```bash
cd ~/macos-ai-gateway && uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr samples/hello.png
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

閘道只聽本機。呼叫端都在伺服器上就跳過。其他機器有三種方式連入，可以同時用，例如對外用 Cloudflare Tunnel、內部網路用 HTTPS：

- **呼叫端和這台 Mac 在同一個內部網路：用[內部 HTTPS](#內部網路用-https)。** 不需要網域，內容不出內部網路。
- **呼叫端在外面、是自己管的叢集或伺服器：用 [WireGuard](#改用-wireguard)。** 內容不經過第三方。
- **呼叫端裝不了 VPN，或需要公開網址：用 Cloudflare Tunnel**，照下面的步驟做。

| | Cloudflare Tunnel（查證於 2026-12） | WireGuard |
| :--- | :--- | :--- |
| 呼叫端要準備 | 不用裝東西 | 執行 WireGuard，並有一個這台 Mac 連得到的 UDP 埠 |
| 資料路徑 | 經過 Cloudflare，並在那裡解密 | 兩端之間加密，途中沒有人能解開 |
| 誰連得到 | 任何人，只有呼叫路徑 | 只有交換過公鑰的對端；連得到整個閘道，包括 `/ui` |
| 位址與憑證 | `https://`，公開憑證，[只涵蓋根網域與一層子網域](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/)：不要用 `api.ai.example.com` 這種兩層名稱 | `http://` 加 VPN 位址，不用憑證 |
| 上限 | Free、Pro [上傳 100 MB](https://developers.cloudflare.com/cache/concepts/default-cache-behavior/)；[125 秒內要回應](https://developers.cloudflare.com/fundamentals/reference/connection-limits/)，否則回 524 | 沒有另外的上限 |
| 這台 Mac 的防火牆 | 只需[對外 7844 埠](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/configure-tunnels/tunnel-with-firewall/)：UDP 走 QUIC，不通時改用 TCP | 對外 UDP，到對端的埠 |

Cloudflare Tunnel 與 WireGuard 都是從這台 Mac 往外連，不必開對內的埠；內部 HTTPS 要讓內部網路連進 8443 埠。

**不能讓第三方看到的文件不要走 Cloudflare Tunnel。** 用內部 HTTPS、WireGuard、在伺服器上處理，或用步驟 8 的 SSH tunnel 呼叫 `http://127.0.0.1:4000`，內容到這台 Mac 才解開。

Cloudflare Tunnel 需要一個[由 Cloudflare 管理 DNS 的網域](https://developers.cloudflare.com/fundamentals/manage-domains/add-site/)，以下以 `ai.example.com` 為例。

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

### 內部網路：用 HTTPS

[Caddy](https://caddyserver.com/)（Apache-2.0）在這台 Mac 的內部網路 IP 上用 HTTPS 監聽，只把呼叫路徑轉給閘道，路徑和 Cloudflare Tunnel 相同；`/ui` 與管理 API 連不到。閘道仍只聽 `127.0.0.1`。憑證由 Caddy 在本機的內部 CA 簽發，不需要網域，執行時不用連網際網路。只接受 TLS 1.3；呼叫端的 TLS 函式庫支援時，金鑰交換用後量子的 X25519MLKEM768。和 Cloudflare Tunnel 同時用時，兩邊各自照自己的步驟做。

先向網路管理者要一個固定的 IP（或 DHCP 保留）：IP 寫在憑證裡，也寫在呼叫端的設定裡。下面的 `192.0.2.10` 換成實際的 IP，`192.0.2.0/24` 換成呼叫端的網段。

安裝 Caddy（這一步要連網際網路）：

```bash
brew install caddy
```

寫入設定。`LAN_ALLOW` 不寫時，任何私有位址都能呼叫：

```bash
printf '%s\n' 'LAN_ADDRESS=192.0.2.10' 'LAN_ALLOW=192.0.2.0/24' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

和 Cloudflare Tunnel 一起用時本來就設了 `TRUST_LOCAL_PROXY=true`。只用內部 HTTPS 時也可以設：Caddy 會丟掉呼叫端自己填的來源位址，閘道記到的是真的來源。同時用 WireGuard 時不要設。

檢查設定，要印出 `Valid configuration`，再常駐。`install` 會重啟全部服務：

```bash
cd ~/macos-ai-gateway && scripts/lan.sh --check
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

macOS 防火牆開著時，要允許 `caddy` 接受連入連線。

#### 把根憑證交給呼叫端

根憑證第一次啟動時產生，在下面的位置。只複製 `root.crt`；同一個資料夾的 `root.key` 是 CA 私鑰，拿到它的人能冒充任何網站給信任這張憑證的電腦看，不能離開這台 Mac。

```bash
echo "$HOME/Library/Application Support/macos-ai-gateway/caddy/pki/authorities/local/root.crt"
```

呼叫端用 `https://192.0.2.10:8443/v1`，並指定這張根憑證，不要關掉憑證驗證。[Python 用戶端](../../clients/python/README.md)：

```python
client = OcrClient("https://192.0.2.10:8443", api_key, ca_file="root.crt")
```

其他程式可以設 `SSL_CERT_FILE=root.crt`（Python）或 `NODE_EXTRA_CA_CERTS=root.crt`（Node.js）。呼叫端很多時，用裝置管理工具派送根憑證。憑證只有幾個小時的效期、自動更換，兩端的時鐘要對時。

#### 只放行指定的機器（mTLS，選用）

設了 `LAN_CLIENT_CA` 之後，沒有那個 CA 所簽用戶端憑證的呼叫端在 TLS 就被拒絕。API 金鑰照樣要帶。在保管 CA 的電腦上建一次 CA：

```bash
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout client-ca.key -out client-ca.crt -days 730 -subj "/CN=ai-gateway clients"
```

每個呼叫端各簽一張，私鑰最好在呼叫端產生，只把 `client.csr` 拿來簽：

```bash
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout client.key -out client.csr -subj "/CN=caller-1"
```

```bash
openssl x509 -req -in client.csr -CA client-ca.crt -CAkey client-ca.key -CAcreateserial -days 90 -out client.crt -extfile <(echo extendedKeyUsage=clientAuth)
```

把 `client-ca.crt`（不含私鑰）放到伺服器，在 `settings.env` 寫 `LAN_CLIENT_CA=` 加它的完整路徑，再重啟。呼叫端多帶 `client_cert="client.crt", client_key="client.key"`。這裡沒有撤銷清單：要停掉某一台，撤銷它的 API 金鑰，或換一個 CA 重簽其他台。

#### 確認

從內部網路的另一台電腦執行，依序要得到 401 與 404：

```bash
curl --cacert root.crt -s -o /dev/null -w '%{http_code}\n' https://192.0.2.10:8443/v1/models
```

```bash
curl --cacert root.crt -s -o /dev/null -w '%{http_code}\n' https://192.0.2.10:8443/ui
```

#### 移除

刪掉 `settings.env` 的 `LAN_` 開頭那幾行，再執行 `scripts/service.sh install`。根憑證與私鑰在 `~/Library/Application Support/macos-ai-gateway/caddy/`，不再用時刪掉這個資料夾，呼叫端也移除根憑證。

### 改用 WireGuard

這台 Mac 用 [wireproxy](https://github.com/windtf/wireproxy)（ISC 授權）主動連到每個對端，把對端送到 VPN 位址 TCP 4000 的連線轉給閘道。它在使用者空間執行：不建網路介面、不需要管理員權限，閘道仍只聽 `127.0.0.1`。

先和對端的管理者交換這些值。私鑰各自留在產生它的機器上，不交換：

| 你給對端 | 對端給你 |
| :--- | :--- |
| 這台 Mac 的公鑰 | 對端的公鑰 |
| 這台 Mac 的 VPN 位址 | 對端的 VPN 位址 |
| | 對端 WireGuard 的對外位址與 UDP 埠 |

VPN 位址選兩邊的網路都沒有用到的私有位址，每一端一個；下面的 `192.0.2.1` 是文件用的保留位址。對端的防火牆要放行那個 UDP 埠，這台 Mac 的網路要放行往外的 UDP。

#### 安裝

`wireguard-tools` 只用來產生金鑰：

```bash
brew install wireguard-tools
```

wireproxy 不在 Homebrew，從官方發行檔安裝並核對雜湊，要印出 `OK`：

```bash
curl -fL -o /tmp/wireproxy.tar.gz https://github.com/windtf/wireproxy/releases/download/v1.1.3/wireproxy_darwin_arm64.tar.gz
```

```bash
echo '28d34342c48c309b628d9c06ab4efc05b82fba49821f360605c02139c02547a5  /tmp/wireproxy.tar.gz' | shasum -a 256 -c && mkdir -p ~/.local/bin && tar -xzf /tmp/wireproxy.tar.gz -C ~/.local/bin wireproxy && rm /tmp/wireproxy.tar.gz
```

#### 產生金鑰

私鑰直接存進 Keychain，不顯示也不寫成檔案（SSH 要先[解鎖](#3-透過-ssh-時解鎖-keychain)）。已經有一把時會失敗，不會蓋掉：

```bash
printf 'add-generic-password -a "%s" -s WIREGUARD_PRIVATE_KEY -w "%s"\n' "$USER" "$(wg genkey)" | security -i
```

印出公鑰，交給對端：

```bash
security find-generic-password -a "$USER" -s WIREGUARD_PRIVATE_KEY -w | wg pubkey
```

#### 填設定檔

```bash
conf="$HOME/Library/Application Support/macos-ai-gateway/wireproxy.conf"; mkdir -p "$(dirname "$conf")" && cp ~/macos-ai-gateway/deploy/wireproxy.example.conf "$conf" && chmod 600 "$conf"
```

在 `wireproxy.conf` 填入兩個 VPN 位址，以及對端的公鑰、對外位址與埠。每個對端一段 `[Peer]`。`PrivateKey` 那一行不要改。再確認設定檔有效，要印出 `Config OK`：

```bash
cd ~/macos-ai-gateway && scripts/wireguard.sh --check
```

#### 讓 WireGuard 常駐

```bash
echo 'WIREGUARD=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

`install` 會重啟全部服務，到模型載入完之前不能辨識：

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

#### 確認連線

`scripts/service.sh status` 的 `wireguard` 要是 `running`。那只表示程式在執行；兩端真的接上時，紀錄裡有這一行：

```bash
grep "Received handshake response" ~/Library/Logs/macos-ai-gateway/wireguard.log | tail -3
```

再從對端呼叫這台 Mac 的 VPN 位址，沒帶金鑰要得到 401：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://192.0.2.1:4000/v1/models
```

呼叫端用 `http://<這台 Mac 的 VPN 位址>:4000/v1`。沒有 `https://` 是正常的，兩端之間由 WireGuard 加密；從呼叫端程式到對端 WireGuard 那一段要由對端自己保護。

#### 確認會自己恢復

在呼叫端開始依賴它之前做一次。每一項都不能需要人動手；每次都從對端用上面的 `curl` 試：

| 做什麼 | 通過條件 |
| :--- | :--- |
| 結束程式：`pkill -x wireproxy` | 一分鐘內恢復回應 |
| 這台 Mac 斷網十分鐘再接回 | 接回後 7 分鐘內有回應 |
| 這台 Mac 重開機並登入 | 閘道起來後 7 分鐘內有回應 |
| 請對端重建 WireGuard，金鑰不變 | 重建後 7 分鐘內有回應 |
| 有多個對端時，請其中一個停掉 | 其他對端一直有回應 |
| 放著 24 小時 | 下面的指令沒有印出這段時間的紀錄 |

```bash
grep "starting again" ~/Library/Logs/macos-ai-gateway/wireguard.log
```

#### 使用時要知道

- **對端連得到整個閘道，包括 `/ui` 與管理 API**，只靠登入與金鑰擋。在對端限制誰能連 4000 埠，只發虛擬金鑰。其他埠連不到。
- **閘道看到的來源位址都是 `127.0.0.1`。** 用量紀錄靠各自的金鑰分辨呼叫端。有人在 `/ui` 連續登入失敗時，經 SSH tunnel 登入的管理者也會一起被暫時擋下。設了 `TRUST_LOCAL_PROXY=true` 時則相反：對端可以自己填來源位址，所以沒有用 Cloudflare Tunnel 就不要設。
- **閘道停著時，呼叫會一直等到呼叫端自己逾時**，不會立刻失敗：wireproxy 1.1.3 連不到閘道時不關閉連線，[已修正但還沒發行](https://github.com/windtf/wireproxy/pull/223)（查證於 2026-12）。安裝與重啟時，`wireguard` 會等閘道起來才啟動，所以主要發生在閘道自己當掉時。呼叫端要設逾時。
- **通道斷死時它會自己重啟**：所有對端都超過 5 分鐘沒有回應，或是不再回應的對端在 `Endpoint` 寫的主機名已經指到別的位址。重啟會讓所有對端的通道中斷幾秒，進行中的呼叫會失敗，呼叫端要會重試。只是其中一個對端停著時不重啟，不影響其他對端。

改了 `wireproxy.conf`（例如多一個對端）或換了金鑰，只重啟這一個工作：

```bash
launchctl kickstart -k gui/$(id -u)/local.macos-ai-gateway.wireguard
```

換金鑰是先刪掉 Keychain 的項目（下面的第一個指令），重新產生，把新的公鑰交給對端，再重啟。

#### 移除 WireGuard

刪掉 `settings.env` 的 `WIREGUARD=true`，再執行一次 `scripts/service.sh install`。然後刪掉金鑰、設定檔與程式，並請對端刪掉這台 Mac 的公鑰：

```bash
security delete-generic-password -a "$USER" -s WIREGUARD_PRIVATE_KEY
```

```bash
rm "$HOME/Library/Application Support/macos-ai-gateway/wireproxy.conf" ~/.local/bin/wireproxy && brew uninstall wireguard-tools
```

## 11. 驗收

| 檢查 | 通過條件 |
| :--- | :--- |
| 重開機後依步驟 2 的方案恢復 | `scripts/service.sh status` 每個服務都是 `running` |
| 步驟 9 的四種呼叫 | 三種辨識都印出文字，去識別化寫出影像 |
| `scripts/backup.sh` | 印出備份檔路徑 |
| 用自己的實際文件跑各模型 | 錯誤率可接受（[實測](ocr-evaluation.md)數字不代表你的文件） |
| 有做步驟 10 時，從另一台機器呼叫 | Cloudflare Tunnel：`https://` 成功，`/ui` 被拒。WireGuard：從對端用 VPN 位址成功 |
| [壓測](operations.md#調整併發) | 定出程序數 |
