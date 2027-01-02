# 資安與穩定性問答

給資安團隊、法務與稽核人員，以及架構師。每題先給答案，再寫限制與還沒做的事。標「估算」或「未實測」的不要當成保證；外部資料查證於 2026-12。

| 題目 | 現況 | 一句話 |
| :--- | :--- | :--- |
| [1. SSL 檢查](#1-企業防火牆的-ssl-檢查擋得住嗎) | Cloudflare Tunnel 擋不住；WireGuard 擋得住 | Tunnel 用公開憑證，信任企業 CA 的電腦會接受攔截，要請對方 IT 排除這個主機名；WireGuard 只認交換過的公鑰 |
| [2. 應用層加密](#2-https-被突破後內容還有保護嗎) | 傳輸沒做 | 傳送時 TLS 或 WireGuard 是唯一一層；伺服器看得到影像，經 Cloudflare Tunnel 時 Cloudflare 也看得到 |
| [3. 假公鑰](#3-怎麼確認拿到的是真的憑證) | 一般 HTTPS 驗證 | 由系統信任區驗證；看簽發者可以發現企業的檢查設備 |
| [4. 寫入 SSD](#4-檔案會寫進-ssd-嗎) | 會，以密文 | 文件 API 把原始檔留到工作結束，辨識結果再留 24 小時，每份文件一把金鑰 |
| [5. 證明銷毀](#5-能證明檔案已經銷毀嗎) | 部分 | 有簽章的刪除紀錄；它不能證明沒有其他複本，也不能證明 SSD 區塊已清除 |
| [6. 崩潰殘留](#6-崩潰後會留下檔案嗎) | 會，重啟時清 | 強制終止時清理程式不會執行，靠下次啟動補清 |
| [7. 金鑰](#7-金鑰放在哪裡維運人員能不能匯出) | 部分做到 | 在 Keychain，但能登入服務帳號的人就能匯出 |
| [8. 側錄](#8-litellm-會不會記下檔案或辨識結果) | 大致做到 | 影像與結果不進資料庫，也不進日誌；錯誤訊息會 |
| [9. 網路邊界](#9-推論層與外部網路怎麼隔開) | 部分做到 | 推論服務只聽本機；對外入口沒有限流；WireGuard 的對端連得到管理介面 |
| [10. 記憶體](#10-多人同時上傳大檔記憶體會爆嗎) | 部分做到 | 一般掃描頁不會；全部上限同時用滿時可能會 |
| [11. 引擎](#11-掃描件表格與繁體中文用哪個引擎) | 已做到 | 預設是小型 CTC 模型；Vision 備援；`hybrid-ocr` 的語言模型只看拿不定的行。`auto-ocr` 升級後與 MLX 模型會生成整頁 |
| [12. 惡意 PDF](#12-怎麼防惡意-pdf) | 已做到 | 腳本不會執行；PDF 在沙箱行程解析，超過時間或記憶體只損失一件工作 |

## 加密總覽

哪些資料在哪裡有加密。**加密**讓沒有金鑰的人讀不到內容；**數位簽章**讓收到的人確認內容是誰寫的、有沒有被改，不藏內容。本專案兩者都用：文件內容加密，[刪除紀錄](documents-api.md#刪除紀錄)簽章。

| 資料 | 怎麼保護 | 金鑰在哪裡 |
| :--- | :--- | :--- |
| 傳輸中：Cloudflare Tunnel | TLS，在 Cloudflare 解開 | Cloudflare 與 `~/.cloudflared/` |
| 傳輸中：內部 HTTPS | 只收 TLS 1.3 | Caddy 的內部 CA，私鑰是服務帳號資料夾裡的檔案 |
| 傳輸中：WireGuard、SSH tunnel | 端對端的通道加密 | Keychain、SSH 金鑰 |
| 文件 API 的上傳檔、辨識結果、檔名、`metadata`、讀取選項 | AES-256-GCM，每份文件一把金鑰，見[落地加密](#文件-api-的落地加密) | 文件金鑰以 `DOCUMENTS_KEY`（Keychain）包起來，存在同一個資料庫 |
| 資料庫裡的供應商憑證 | LiteLLM 加密 | `LITELLM_SALT_KEY`（Keychain） |
| 虛擬金鑰 | 資料庫只存雜湊 | 不需要 |
| 系統密鑰 | 登入 Keychain | 登入密碼 |
| macOS swap | 系統加密 | 系統 |
| 刪除紀錄 | Ed25519 **簽章**（防改，不是加密） | 文件資料夾的 `record-key`，沒有另外加密 |

**沒有由本專案加密的：** 資料庫備份（`backups/`，只有服務帳號讀得到）、用量紀錄、`webhooks.json` 的簽章密鑰、刪除紀錄裡的雜湊與大小，以及執行中的記憶體。整顆磁碟的加密是 FileVault 的工作。

## 分段續傳中的檔案

[分段續傳](api-quickstart.md#分段續傳)的片段由 [tusd](https://github.com/tus/tusd) 保存，它寫出的是明文，所以只放在記憶體磁碟：`services/ocr/run.sh` 掛在 `DOCUMENTS_DIR/uploads`（該資料夾只有服務帳號能進），最多 1 GiB，重開機即消失。最後一段到齊後照下節加密寫入，明文隨即刪除；超過 1 小時沒有新片段也刪除。記憶體不足時系統可能把內容換出到 swap，macOS 的 swap 是加密的。`tusd` 只聽一個只有服務帳號能開的 unix socket，呼叫端碰不到它。掛不起記憶體磁碟時不提供續傳（`503`），不會改寫到 SSD。

## 文件 API 的落地加密

```mermaid
flowchart LR
  U["上傳檔"] -->|"在記憶體接收"| E["用這份文件的金鑰<br/>AES-256-GCM 加密"]
  E --> F[("文件資料夾<br/>只有密文")]
  K["DOCUMENTS_KEY<br/>Keychain"] -->|"包住文件金鑰"| W[("documents.db<br/>包好的金鑰、密文欄位")]
  F -->|"讀頁時在記憶體解密"| R["轉頁與辨識"]
  W --> R
  D["DELETE 或到期"] -->|"先清掉金鑰"| W
```

這是信封加密（envelope encryption），[雲端服務的常見做法](https://docs.cloud.google.com/kms/docs/envelope-encryption)：資料用自己的資料金鑰（DEK）加密，DEK 再用主金鑰（KEK）包起來。

| 項目 | 做法 |
| :--- | :--- |
| 演算法 | AES-256-GCM（[NIST SP 800-38D](https://csrc.nist.gov/pubs/sp/800/38/d/final)），改過任何一個位元組就解不開 |
| 文件金鑰 | 每份文件隨機產生 256 位元，不重複使用 |
| 主金鑰 | `DOCUMENTS_KEY`，`setup.sh` 產生在登入 Keychain；OCR 服務啟動時讀入，並在啟動子行程前從環境拿掉 |
| 加密的內容 | 上傳檔、每頁辨識結果、檔名、`metadata`、讀取選項；各用自己的名稱當關聯資料，密文不能互換位置 |
| 仍是明文 | 文件編號、擁有者代號、狀態、頁數、時間、格式、大小、原始檔的 SHA-256（刪除紀錄要用）、固定句型的錯誤訊息 |
| 明文出現在哪裡 | 只在記憶體：接收、解密後轉頁與辨識。PDF 解析行程從管線收位元組，不讀任何檔案 |
| 刪除 | 第一步就清掉包好的金鑰；檔案刪不掉時，留下的也讀不回來 |

**刪掉金鑰不等於可證明的銷毀。** [NIST SP 800-88r2](https://csrc.nist.gov/pubs/sp/800/88/r2/final) 的密碼抹除要求能確定金鑰的所有複本都已清除。這裡包好的金鑰和密文在同一顆 SSD：資料庫開著 `secure_delete` 並截斷 WAL，但 SSD 會把舊區塊留到它自己回收。拿到主金鑰、又能讀出 SSD 殘留區塊的人，理論上可以復原。要做到更強，文件金鑰得放在能實體抹除的硬體裡，macOS 沒有給一般程式這種介面。

它防得到與防不到的：

| 情況 | 結果 |
| :--- | :--- |
| 只拿到文件資料夾或它的複本 | 讀不到，缺主金鑰 |
| 刪除後在磁碟上找到上傳檔的殘留區塊 | 讀不到，除非同時復原那份文件的金鑰並持有主金鑰 |
| 能用服務帳號登入的人 | 讀得到：他能從 Keychain 匯出主金鑰 |
| 正在執行的服務被攻破 | 讀得到：明文與金鑰在記憶體 |

### 操作

- **不用另外備份主金鑰。** 遺失只影響還沒到期的文件（預設最多一天）；服務啟動時會移除解不開的文件，並寫進紀錄。
- **更換主金鑰**等於丟棄現有文件。確定沒有要保留的結果後，依序執行：

```bash
security delete-generic-password -a "$USER" -s DOCUMENTS_KEY
```

```bash
cd ~/macos-ai-gateway && scripts/setup.sh && scripts/service.sh install
```

- **升級前收下的文件**仍是明文，到期就刪。
- **退回舊版**時，新版收下的文件舊版讀不了，到期就刪。

## 傳輸加密

### 1. 企業防火牆的 SSL 檢查擋得住嗎

**經 Cloudflare Tunnel 擋不住，經 WireGuard 擋得住。** Tunnel 用的是公開憑證。電腦若已信任企業自己的 CA，檢查設備就能解開連線，看到檔案、金鑰與結果。以下是用 Tunnel 時的情形：

- **TLS 1.3 本身擋不住。** 檢查設備用企業自己的 CA 簽一張假憑證，電腦若已信任那個 CA，驗證就會通過，與 TLS 版本無關。
- **不能靠釘選憑證。** Cloudflare 會定期更換憑證，也[不支援釘選](https://developers.cloudflare.com/ssl/reference/certificate-pinning/)。
- **請對方的 IT 把這個主機名排除在解密之外。** 有沒有被檢查，看收到的憑證是誰簽的，見[第 3 題](#3-怎麼確認拿到的是真的憑證)。

[WireGuard](deploy-server.md#改用-wireguard) 不用憑證，也不看電腦信任哪些 CA：兩端各自只接受事先交換的那把公鑰，中間的設備只能放行或擋掉。但呼叫端程式到對端 WireGuard 那一段是明文 HTTP，要由對端保護。

### 2. HTTPS 被突破後，內容還有保護嗎

**傳輸中沒有。** 影像以 base64 放在 JSON 裡，PDF 原樣上傳；TLS 或 WireGuard 一旦被解開，檔案、虛擬金鑰與辨識結果都是明文。

- **「零知識」不成立。** OCR 必須讀到影像，伺服器一定看得到明文。對外請不要這樣宣稱。
- **瀏覽器的 Web Crypto 防不了能改流量的人**，因為他也能改掉負責加密的網頁程式。本專案也沒有自己的上傳網頁。
- **不能讓第三方看到的文件不要經 Cloudflare Tunnel。** TLS 在 Cloudflare 的節點解開，Cloudflare 看得到內容。改用 [WireGuard](deploy-server.md#改用-wireguard) 或 [SSH tunnel](deploy-server.md#8-發金鑰) 呼叫，或在伺服器上處理，內容到這台 Mac 才解開。

文件寫進硬碟時已[另外加密](#文件-api-的落地加密)，但那不保護傳輸中的內容。還沒做：傳輸中的應用層加密（HPKE），讓只有 OCR 服務解得開。要經 Cloudflare 傳送、又不能讓它看到內容時才值得做，而且回傳的結果也要一起加密。

### 3. 怎麼確認拿到的是真的憑證

**由系統的信任區驗證，和一般 HTTPS 網站一樣。不要關掉憑證驗證。**（WireGuard 沒有憑證：公鑰要由你確實認識的管理者交給你。）憑證由 Cloudflare 申請，[簽發者是 Let's Encrypt、Google Trust Services 或 SSL.com](https://developers.cloudflare.com/ssl/reference/certificate-authorities/)，[效期 90 天](https://developers.cloudflare.com/ssl/reference/certificate-validity-periods/)、自動更換，所以不要核對指紋。

在呼叫端看簽發者；是企業的 CA，就代表連線途中被解開了：

```bash
openssl s_client -connect ai.example.com:443 -servername ai.example.com </dev/null 2>/dev/null | openssl x509 -noout -issuer
```

## 資料留存與銷毀

### 4. 檔案會寫進 SSD 嗎

**文件 API 會，寫的是[密文](#文件-api-的落地加密)；Chat Completions 與去識別化服務不主動寫檔。**

| 寫到哪裡 | 內容 | 留多久 |
| :--- | :--- | :--- |
| `DOCUMENTS_DIR` | 原始檔（密文） | 到工作結束；沒做完的最多 24 小時 |
| `DOCUMENTS_DIR` | 辨識文字、座標與原始檔名（密文） | 完成後 24 小時（`DOCUMENTS_TTL_HOURS`），也可以隨時刪除 |
| `DOCUMENTS_DIR` | 刪除紀錄：文件編號、原始檔雜湊與大小、時間、擁有者代號 | 1825 天（`DOCUMENTS_RECORD_DAYS`） |
| macOS 的 swap 與休眠映像 | 任何程式的記憶體片段，包含影像與文字 | 由系統管理；swap 一律加密 |

文件資料夾只有服務帳號能讀，並排除在 Time Machine 之外。

- **沒有使用 RAM Disk。** 一般方式掛載的 RAM Disk 仍可能被換頁到 SSD（推論，未實測），解碼後的影像與文字也本來就在程式的記憶體裡。
- **SSD 上的舊區塊不能靠覆寫清掉**（NIST SP 800-88r2）。要靠加密：文件另有自己的金鑰，整顆磁碟則 [FileVault 要開](deploy-server.md#1-系統設定)，健康檢查會在它關閉時提醒。FileVault 防的是機器遺失，不防已登入的人。
- 要求檔案不落地的客戶，請用單張影像，以 base64 送 `/v1/chat/completions`。

### 5. 能證明檔案已經銷毀嗎

**能出示簽章的刪除紀錄，不能證明銷毀。** 文件刪除或到期後，伺服器留一筆紀錄並簽章，收件人拿公鑰就能離線驗，見[刪除紀錄](documents-api.md#刪除紀錄)。紀錄只在檔案確實移除後才寫；刪不掉時 `DELETE` 回 500，服務每分鐘再試一次。

- **它證明的有限。** 它證明伺服器聲明刪了哪個雜湊的檔案、內容之後沒被改過；不能證明沒有備份、快照或人工複本，也不能證明 SSD 的實體區塊已清除。對外叫它「刪除紀錄」，不要叫「銷毀證明」。
- **紀錄本身也是資料。** 雜湊能讓持有同一份檔案的人確認它處理過；擁有者代號可能是使用者 ID。不需要留這麼久就調短 `DOCUMENTS_RECORD_DAYS`。
- **營運者仍可偽造。** 私鑰在伺服器上，能用服務帳號登入的人可以簽任何內容，也可以刪掉紀錄。沒有第三方時間戳記。
- **刪除時金鑰先清掉。** 每份文件用自己的金鑰[加密](#文件-api-的落地加密)，明文不寫進硬碟。這讓殘留區塊難以讀回，仍不是銷毀證明。

合約是否要求、紀錄要保存多久、個資法與業別規定怎麼適用，請法務確認。

### 6. 崩潰後會留下檔案嗎

**會，服務下次啟動時清掉。** 程式有 `try…finally`，但強制終止、記憶體不足與斷電都不會執行它。

| 情況 | 會留下什麼 | 什麼時候清 |
| :--- | :--- | :--- |
| 上傳出錯或格式不對 | 沒有 | 立刻 |
| 工作行程崩潰、逾時或記憶體用太多 | 原始檔 | 該頁重試後工作結束時 |
| 主程式被強制終止或斷電 | 原始檔、已完成頁的文字 | 下次啟動：不完整的檔案立刻刪，磁碟拒絕時每分鐘再試；沒做完的工作接著做，做完才刪 |
| 服務停用或解除安裝 | 原始檔與結果 | **不會自動清**，要執行 `scripts/service.sh uninstall --documents` |

「斷電就消失」不成立，因為文件在 SSD 上，是密文。

## 金鑰與內部權限

### 7. 金鑰放在哪裡，維運人員能不能匯出

**主金鑰、salt key、文件主金鑰、管理密碼與資料庫連線都在登入 Keychain，不用 `.env`。但能用服務帳號登入的人，可以直接匯出。** Keychain 防的是檔案被拿走，不防同一個帳號的人。

- **要防維運人員，靠帳號隔離：** 服務用專用的 macOS 帳號執行，維運人員不拿它的密碼，也沒有 `sudo`。管理工作改用個人的管理帳號，見[改用個人管理員帳號](operations.md#改用個人管理員帳號)。專用帳號的完整流程未實測。
- **Secure Enclave 放不進主金鑰。** 它只保管自己產生的 P-256 金鑰。主金鑰存於登入 Keychain（`LITELLM_MASTER_KEY`），租戶／應用金鑰存於 `0600` 權限的 `BIFROST_KEYS_FILE`，啟動時寫入 `0600` 的 `var/bifrost/config.json`。
- **文件的主金鑰是 `DOCUMENTS_KEY`**，一樣能被服務帳號匯出。對外入口要保護的是 `~/.cloudflared/` 的[兩份憑證](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/local-management/tunnel-permissions/)：`cert.pem` 能管理帳號裡所有 Tunnel，建好就刪；`<UUID>.json` 能執行這個 Tunnel，拿到的人可以另開一個連線端，接走一部分請求（推論，未實測）。
- **WireGuard 的私鑰也在登入 Keychain**（`WIREGUARD_PRIVATE_KEY`），啟動時經環境變數交給 wireproxy，不寫進設定檔。拿到它的人可以向對端冒充這台 Mac，收到對端送來的檔案與金鑰；外洩時[換一把](deploy-server.md#使用時要知道)，並請對端換掉公鑰。

### 8. 閘道（Bifrost + Caddy）會不會記下檔案或辨識結果

**不會。** `gateway/bifrost/render.py` 強制對全域（`client.disable_content_logging: true`）與每一把虛擬金鑰（`disable_content_logging: true`）關閉內文記錄；實測送入 base64 影像與含個資文字並掃描 `var/bifrost/` 全部 SQLite 與日誌檔，結果均為零殘留。

- `/v1/documents/*`（含 tus 分段續傳）由 Caddy 直接串流至 OCR 服務，不經過 JSON 解析、不落閘道暫存檔。
- `services/mlx-ocr` 以記憶體 `PIL.Image` 推論、`services/ocr` 以 `--stdin` 傳送影像給 Vision helper，皆不寫 `/tmp` 明文暫存檔。

### 9. 推論層與外部網路怎麼隔開

| 元件 | 監聽位址 | 說明 |
| :--- | :--- | :--- |
| OCR、去識別化、MLX OCR 服務 | `127.0.0.1` | 寫死，不能用設定改 |
| Bifrost（Go 內部閘道） | `127.0.0.1:4001` | 僅收本機 Caddy 轉送，無管理帳號時 `/api/*` 預設回 `403` |
| Caddy（閘道邊緣分流） | `GATEWAY_HOST:4000` | 只放行 `/v1/chat/completions`、`/v1/models`、`/v1/documents/*` 與 `/health/{liveliness,readiness}`；`/api/*` 與其餘路徑一律回 `404` 並移除 `Server` 標頭 |
| `cloudflared` | 不開對內的埠；本機有一個指標埠 | 往外連到 Cloudflare，只轉呼叫路徑 |
| `caddy`（內部 HTTPS） | `LAN_ADDRESS` 的 8443 埠 | 只收 TLS 1.3，只轉呼叫路徑，只接受 `LAN_ALLOW` 的來源，可再要求用戶端憑證；管理 API 關閉 |
| `wireproxy`（WireGuard） | VPN 位址的 TCP 4000 | 只有交換過公鑰的對端連得到；因 Caddy 端已封鎖 `/api/*`，對端也無法操作管理端點 |

- **僅本機無金鑰 provider**：`var/bifrost/config.json` 僅宣告 `local-ocr`、`local-redact`、`local-mlx-ocr` 三個 `127.0.0.1` provider，不存在任何外部雲端模型，也沒有 Admin UI 可動態新增外部模型。
- **綁 `127.0.0.1` 不分帳號。** 同一台 Mac 上的任何程式都能不帶金鑰使用推論服務，但看不到別人的文件工作。
- **服務主動連出去的只有 [webhook](documents-api.md#webhook)。** 只送到管理員用 `scripts/webhook.sh` 登記的 `https://` 網址，請求裡指定不了；不跟轉址、不走系統 proxy。內容是工作編號、狀態、頁數與呼叫端自己給的 `metadata`，沒有檔名與辨識文字。簽章密鑰在文件資料夾的 `webhooks.json`，只有服務帳號讀得到，不進 Time Machine。

## 記憶體、引擎與惡意檔案

### 10. 多人同時上傳大檔，記憶體會爆嗎

**一般的掃描頁不會。** 所有上限同時用滿時，估算仍會超過 24 GB 的機器。

| 擋什麼 | 預設 | 設定 |
| :--- | :--- | :--- |
| 閘道同時處理的請求 | 128 件，另外 128 件等待且不讀內文 | `GATEWAY_MAX_REQUESTS` |
| 請求內文／上傳文件 | 32 MB／50 MB | `OCR_MAX_BODY_MB`、`DOCUMENTS_MAX_MB` |
| 同一個服務的請求內文合計 | OCR 4 GB、去識別化 2 GB，超過回 429 | `OCR_BODY_BUDGET_MB`、`REDACT_BODY_BUDGET_MB` |
| 影像 | 5,000 萬像素 | `OCR_MAX_MEGAPIXELS`、`REDACT_MAX_MEGAPIXELS` |
| PDF 頁數 | OCR 200 頁、去識別化 20 頁 | `DOCUMENTS_MAX_PAGES`、`REDACT_MAX_PAGES` |
| 等待的工作 | fast 128、dual 64、full 32 | `OCR_QUEUE_FAST` 等 |
| 未完成的文件 | 每人 20 件、全部 100 件 | `DOCUMENTS_MAX_ACTIVE_JOBS`、`DOCUMENTS_MAX_QUEUED_JOBS` |
| 單件工作的時間 | OCR 300 秒、去識別化 900 秒 | `OCR_JOB_TIMEOUT`、`REDACT_JOB_TIMEOUT` |
| 單一工作行程的記憶體 | fast 與去識別化 4 GB、dual 5 GB、完整版模型 14 GB | `OCR_FAST_MAX_MEMORY_MB` 等 |
| PDF 解析行程的記憶體 | 1.5 GB，另計於工作行程之外；正在處理 PDF 的每個工作行程各一個 | `PDF_MAX_MEMORY_MB` |

- 決定記憶體的是像素數、同時件數與 PDF 的內容，不是檔案大小。
- 超過上限的行程會被換掉，該請求回 503。這能隔離單一壞頁，但不會降低所有行程加起來的用量。
- 24 GB 的機器建議調低行程數與佇列長度，見[調整併發](operations.md#調整併發)。
- 進入 swap 主要是速度問題：macOS 的 swap 一律加密。

### 11. 掃描件、表格與繁體中文用哪個引擎

**用 `hybrid-ocr`（預設）或 `pp-ocr`。** 主力是小型的 CTC 辨識模型，既不是 Vision，也不是視覺語言模型：它讀錯時錯在單字、信心值看得到，不會自己編出通順的句子。

| 內容 | 用什麼 |
| :--- | :--- |
| 大量清晰的印刷或掃描單據 | `pp-ocr` |
| 手寫、表單、混排 | `hybrid-ocr`：兩個讀法互相核對，拿不定的行才交給完整版模型 |
| 有框線的表格 | 上面兩個，搭配 `markdown` 或 `json` |
| 沒有下載模型、只要印刷字 | `apple-vision`；直書讀不到 |
| 難度不一、可接受整頁被改寫 | `auto-ocr`：先走 `pp-ocr`，難讀的頁改送 `paddleocr-vl` |
| 直接用視覺語言模型 | `paddleocr-vl` 或 `uzhi-ocr`：會生成整頁文字 |

各版面的錯誤率見 [OCR 實測](ocr-evaluation.md)，模型跑在 CPU 或 GPU 見[架構](architecture.md)。

- 分欄頁面的 `text` 逐欄讀，判斷方式與限制見 [API 參考](api.md#閱讀順序)。`markdown` 與 `json` 依版面區塊排序，但分欄頁沒有量過。
- 現有的錯誤率來自合成頁與公開文件，**沒有量過真實掃描件**。
- `paddleocr-vl` 與 `uzhi-ocr` 是 MLX 上的視覺語言模型，會生成整頁文字。本倉庫沒有它們的繁體中文錯誤率。

### 12. 怎麼防惡意 PDF

**內嵌的腳本不會執行。PDF 在沙箱裡的獨立行程解析：就算解析器被攻破，也讀不到其他檔案、寫不了檔、連不了網；用太多時間或記憶體就結束它，只損失那一件工作。**

| 防線 | 狀態 |
| :--- | :--- |
| JavaScript 與 XFA 表單 | 不會執行：使用的 PDFium 沒有編入這兩項 |
| 抓外部網址 | 不會：只收請求裡的內容 |
| 影像格式 | 文件 API、去識別化與 MLX OCR 接受 PNG、JPEG、TIFF、WebP、BMP。文件 API 與 OCR 服務的 Chat Completions 另以 macOS ImageIO 解 HEIC |
| 頁數與頁面尺寸 | 轉頁之前檢查 |
| 沙箱 | 每份 PDF 由自己的行程解析，套 macOS 沙箱、預設全禁：只能讀系統檔、字型、它自己的 Python 和那一份上傳檔；不能寫檔、連網、執行程式、接觸其他行程；拿不到服務的環境變數 |
| 時間與記憶體 | 一頁超過 30 秒，或解析行程超過 1.5 GB（每 0.05 秒檢查一次），就結束它，回 503；`PDF_TIMEOUT`、`PDF_MAX_MEMORY_MB` |
| 連續壞頁 | 連續兩頁讓解析或工作行程出事，就不再讀這份文件其餘的頁 |
| 去識別化的輸出 | PDF 由像素重建，不帶原檔的腳本、附件或文字層 |

- **圖片沒有沙箱。** PNG、JPEG 等由 Pillow 在工作行程裡解碼，靠格式白名單、像素上限與工作行程的記憶體上限。OCR 服務的 HEIC 由 macOS ImageIO 在工作行程裡解碼。
- 進沙箱用的是 `sandbox_init`。Apple 已標示它棄用，但沒有其他讓程式把自己關進沙箱的介面；進不去時，PDF 一律不解析。
- 代價：OCR 文件每頁多約 0.06 秒（2026-12 在本機量，A4、200 dpi 轉頁從 10 毫秒變 70 毫秒）。
- 在上限之內的重檔案仍會占用工作行程。結構檢查濾不掉所有的炸彈檔，可靠的做法是限制資源。只有持有效金鑰的人能送檔，所以金鑰要逐人發、設速率上限。

## 還沒做的事

| 順序 | 項目 | 解決哪一題 | 工作量 |
| :--- | :--- | :--- | :--- |
| 1 | 用專用服務帳號並實測 | 7 | 中 |
| 2 | 用真實單據量一次辨識與分欄順序 | 11 | 中 |
| 3 | 傳輸中的應用層加密（HPKE），讓 Cloudflare 看不到內容 | 2 | 大，有合約需求才做 |

## 對外怎麼說

**可以說：**

- 經 Cloudflare Tunnel 呼叫時，傳輸使用 TLS，在 Cloudflare 解開，再送到伺服器；Cloudflare 是看得到內容的第三方。
- 經 WireGuard 呼叫時，內容在兩端之間加密，不經過第三方的解密點。
- 透過文件 API 上傳的原始檔在工作結束後刪除，辨識結果在完成 24 小時後刪除，也可以隨時要求刪除。
- 文件 API 的上傳檔與辨識結果以每份文件各自的金鑰加密儲存（AES-256-GCM）。
- 影像與辨識結果不寫入閘道的資料庫與日誌；用量紀錄保存 90 天。
- 文件刪除後可取得伺服器簽章的刪除紀錄。
- 推論在本機執行，推論服務只接受本機連線。

**不要說：** 零知識、端對端加密、只有我們看得到內容、全程不落地、已徹底銷毀、斷電即消失、維運人員無法取得金鑰。
