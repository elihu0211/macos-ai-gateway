# 維運

給管理已上線伺服器的人。前提是照[伺服器部署](deploy-server.md)架好；指令都在 `~/macos-ai-gateway` 執行，透過 SSH 時先 `security unlock-keychain`。

## 日常檢查

| 什麼時候 | 做什麼 | 指令 |
| :--- | :--- | :--- |
| 每天 | 服務是否都在、佇列是否塞住 | `scripts/service.sh status` |
| 每週 | 有沒有新備份（每天 03:30 自動做） | `ls -lt "$HOME/Library/Application Support/macos-ai-gateway/backups" \| head -3` |
| 每週 | 賣方登記名資料有沒有更新（每天 06:30 [排程](#排程)） | `tail -3 ~/Library/Logs/macos-ai-gateway/registry.log` |
| 改設定或異常後 | 每個引擎實際辨識一次 | `scripts/healthcheck.sh` |
| 有新版本 | [更新](#更新)（服務會中斷，挑離峰） | `scripts/update.sh` |

服務健康狀態裡 `pending` 長時間貼近 `slots + queue`，或 `rejected` 一直增加，代表處理不完。日誌在 `~/Library/Logs/macos-ai-gateway/`。

單次快照與長跑穩定度觀察可用 `scripts/soak.py`（只讀、不記文件內容）：

```bash
python3 scripts/soak.py --once
```

```bash
python3 scripts/soak.py --interval 60 --duration 3600 --fail-on-rejected
```

發版回歸壓測與基準比對（`v1.2.0` M5 Max 48 GB 基準線在 `services/ocr/baselines/m5-max-48gb.json`）：

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/regression.py --mode quick --check
```

離線前處理驗證與 34 併發混合壓測：

```bash
uv run --project services/ocr python services/ocr/regression.py --mode preprocess
```

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/regression.py --mode burst --check
```

台灣繁體中文 11 情境企業黃金測試集（CER、會計欄位 EMR、繁簡漂移率）：

```bash
uv run --project services/ocr python services/ocr/comparison/golden.py --models hybrid-ocr,pp-ocr,paddleocr-vl,uzhi-ocr
```

這裡沒有任何告警。用外部監控盯公開的 `/health/liveliness`；它不含資料庫，資料庫的狀態看伺服器本機的 `/health/readiness`。並不時確認有新的備份檔。

## 更新

```bash
scripts/update.sh
```

`allowed_signers` 列了誰能簽版本（見[自動更新](#開啟)第 2 步）的伺服器，它只部署最新的已簽署版本，和 `--release` 相同。沒有這份清單時，部署 `main` 上最新的提交。要在有清單的伺服器上部署還沒發版的提交，用 `scripts/update.sh --main`：不驗簽章，也沒經過[品質關卡](#品質關卡)。

```mermaid
---
config:
  look: neo
---
flowchart LR
  subgraph check["檢查：任一項不過就不動"]
    direction TB
    S["執行 update.sh"] --> D{{"有本機<br/>變更？"}}
    D -->|"沒有"| N{{"遠端有<br/>新提交？"}}
    N -->|"有"| C{{"該提交<br/>CI 通過？"}}
    D -->|"有"| X["拒絕"]
    N -->|"沒有"| E["結束"]
    C -->|"否"| X
  end
  subgraph apply["套用：服務會中斷"]
    direction TB
    B["列出提交<br/>備份資料庫"] --> AP["安裝相依<br/>重裝服務"]
    AP --> H{{"健康檢查與<br/>冒煙測試？"}}
    H -->|"通過"| OK["完成"]
    H -->|"不通過"| RB["退回原版本<br/>重新套用"]
  end
  check -->|"CI 通過"| apply
  style check fill:transparent,stroke:#64748b,stroke-width:1.5px
  style apply fill:transparent,stroke:#10b981,stroke-width:1.5px
```

只部署 [CI](development.md#ci-做什麼) 的 `ci` 工作通過的提交：剛推送的版本要等 CI 跑完，沒過就停在原版本。查詢走 GitHub 的公開 API，不需要 token；GitHub 連不上而必須更新時，在 `settings.env` 設 `REQUIRE_CI=false`，更新完移除。

預設由人執行：這台機器持有金鑰與文件，新版本何時上線由管理者決定。要在夜間自動套用，見[自動更新](#自動更新)。

冒煙測試讓每個引擎實際辨識一次，起得來但認不出字的版本一樣會退回。資料表遷移無法倒退。退回舊版後閘道異常，就用更新前那份備份[還原](#還原資料庫)。

套用期間服務會中斷，挑離峰時間執行。更新、`service.sh install` 與 `restart` 同時只能跑一個，後來的會直接結束並說明。

## 自動更新

選用，預設關閉。開啟後，伺服器每天 04:30 看最新的版本標籤（`v1.2.3` 這種格式），以下三項都成立才部署，否則停在原版本並記下原因：

- 標籤有 SSH 簽章，且簽署的金鑰列在伺服器的 `allowed_signers`。這份清單不在倉庫裡，能推送的人改不到它。
- 標籤指向 `main` 上的提交，且那裡的 CI 通過（PR 上的 `ci` 只跑 `lint`，不算）。`REQUIRE_CI=false` 在這裡不算數。
- 該提交是目前版本的後代。

只推到 `main` 而沒有標籤的提交不會自動部署。備份、冒煙測試、失敗退回與服務中斷都和 `update.sh` 相同。

### 開啟

1. 在開發機產生一把只用來簽版本的金鑰，設定密碼。能用這把私鑰的人就能在伺服器上執行程式：不要放到伺服器或 GitHub，也不要沿用推送用的金鑰。

```bash
ssh-keygen -t ed25519 -C "macos-ai-gateway release" -f ~/.ssh/aigw_release
```

2. 在伺服器上把公鑰（開發機的 `~/.ssh/aigw_release.pub`）加進清單，一行一把：

```bash
echo 'release namespaces="git" ssh-ed25519 公鑰內容' >> "$HOME/Library/Application Support/macos-ai-gateway/allowed_signers"
```

3. 開啟，並重裝服務（會中斷片刻）：

```bash
echo 'AUTO_UPDATE=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh install
```

不想等到半夜，可以手動執行同一套檢查與部署：

```bash
scripts/update.sh --release
```

要關閉，刪掉 `AUTO_UPDATE` 那一行，再執行一次 `scripts/service.sh install`。

### 發布版本

在開發機的專案目錄做。第一次先指定簽署金鑰：

```bash
git config gpg.format ssh && git config user.signingKey ~/.ssh/aigw_release
```

PR 合併且 `main` 上的 CI 通過後，發布並立刻部署：

```bash
scripts/release.sh v1.0.0 <帳號>@<伺服器>
```

它替 `main` 最新的提交簽標籤並推送，再經 SSH 啟動伺服器的 `update` 工作，等到結束印出結果。簽章就是上線的核准，過程只問簽署金鑰的密碼：工作由 launchd 在登入中的工作階段執行，讀得到鑰匙圈。CI 沒過、版本號沒有變大或沒有設定簽署金鑰時，它不會建立標籤。需要 GitHub CLI（`gh`）。

不加伺服器就只發布，由伺服器在 04:30 部署。

#### 品質關卡

自上一版以來會影響讀法的程式或相依有改到時，`release.sh` 先用 `golden compare` 比較兩版，通過才簽標籤。分三組，只量有改到的那組：

| 有改到（測試、範例、`*.md` 除外，`uv.lock` 算在內） | 用什麼量 | 哪些題組（只算 `dev`、`open`） |
| :--- | :--- | :--- |
| `services/ocr/`、`lib/` | `pp-ocr`、`hybrid-ocr` | `redact` 以外全部 |
| `services/redact/`、`services/ocr/`、`lib/` | `pp-ocr` 讀頁面的去識別化 | `redact` |
| `services/mlx-ocr/`、`lib/aigw/images.py` | `paddleocr-vl`、`uzhi-ocr` | 整頁計分的（`cjk`、`mdpbench`） |

需要旁邊的題庫倉庫 `ai-gateway-evals`（私有；別的位置用 `GOLDEN_DIR` 指定）。上一版與新版都要有該組題組的全部讀法，缺一個、有一頁沒讀成（同一條 `golden run` 再跑一次只補那幾頁）或有一項變差就停。讀法的版本名稱是提交編號；該組程式相同的提交可以互相代用，所以 squash 合併前在分支上量的、或沒改到讀法的版本，都不用重量。

量一個提交（上一版沒量過時，用同樣方式量它的標籤）。先建一份那個提交的 checkout：

```bash
git worktree add --detach ../gate <提交>
```

```bash
(cd ../gate && uv sync --locked --project services/ocr && scripts/build-native.sh)
```

OCR 組不用啟動服務：

```bash
(cd ../ai-gateway-evals && uv run golden run --tree ../gate --engines pp-ocr,hybrid-ocr)
```

去識別化與 MLX 組要對執行中的服務量：讓相關服務跑那個提交（見[前景執行](development.md#前景執行)），`--version` 填 `git rev-parse --short=7 <提交>` 的結果：

```bash
(cd ../ai-gateway-evals && uv run golden run --service http://127.0.0.1:8002 --version <提交編號> --suites redact)
```

```bash
(cd ../ai-gateway-evals && uv run golden run --service http://127.0.0.1:8004 --version <提交編號> --engines paddleocr-vl,uzhi-ocr --suites cjk,mdpbench --at-once 1)
```

讀法提交進 `ai-gateway-evals`。設了 `allowed_signers` 的伺服器，`update.sh` 只部署簽過的版本，所以受這道關卡保護；`update.sh --main` 與沒有 `allowed_signers` 的伺服器部署 `main` 上 CI 通過的提交，不驗簽章，也沒經過它。

伺服器只看版本號最大的那個標籤；`v1.0.0-rc1`、`client-v0.1.0` 這類名稱不算。`v*` 標籤推上去後不能改也不能刪，弄錯就用下一個版本號重發。

### 看結果

`scripts/service.sh status` 的 `last automatic update` 是最近一次的結果，完整過程在 `~/Library/Logs/macos-ai-gateway/update.log`。失敗時沒有通知，要自己看。

| 訊息 | 意思 | 怎麼辦 |
| :--- | :--- | :--- |
| `updated to`、`already up to date`、`no release yet` | 正常 | 不用處理 |
| `not signed by anyone in …` | 最新標籤沒有可信的簽章，沒有部署 | 查是誰推的標籤；自己忘了簽就用下一個版本號重發 |
| `did not land on origin/main itself` | 標籤打在分支的提交上，完整的 CI 沒跑過它 | 在 `main` 的提交上用下一個版本號重發 |
| `CI has not passed`、`cannot read the CI result` | 沒有部署，隔天再試 | 等 CI 跑完，或修好後發新版本 |
| `rolled back to` | 套用失敗，已退回原版本 | 看 `update.log`，修好後發新版本 |
| `it failed before and is not tried again` | 同一個標籤失敗過，不再重試 | 同上；問題出在機器本身時，排除後刪掉 `var/release-attempt` 再執行 `scripts/update.sh --release` |
| `git could not switch to` | git 無法切換版本，沒有套用，隔天再試 | 看 `update.log` 裡 git 的訊息 |
| `being applied` | 正在套用，或套用途中斷電、登出 | 等它結束；不在執行中就照下一列處理 |
| `was cut off, or going back failed` | 套用途中斷，或退回後仍不正常；目前的版本沒有經過檢查，處理前不再部署任何版本 | 照訊息裡的指令完成。裝不起來時，先用 `git reset --keep` 回到訊息裡的前一個版本 |

### 撤換簽署金鑰

清單每次執行都重新讀取，改完不必重啟。

- **例行更換：** 在 `allowed_signers` 加上新公鑰，用新金鑰簽下一個版本，部署完成後刪掉舊的那行。
- **金鑰外洩：** 立刻刪掉那一行，再從 `update.log` 的 `Good "git" signature` 核對每次部署的版本是不是你簽的。在新金鑰簽出下一個版本之前，狀態會顯示 `not signed by anyone in …`。

不要用 `valid-before` 讓舊金鑰到期：比對的是標籤上的日期，拿到金鑰的人可以倒填（查證於 2026-12）。

## 改設定

| 改什麼 | 在哪改 |
| :--- | :--- |
| 這台機器的併發、監聽位址等 | `~/Library/Application Support/macos-ai-gateway/settings.env`，再 `scripts/service.sh restart` |
| 模型清單、紀錄保留天數等所有機器共用的 | 開發端改、提交、推送，伺服器 `scripts/update.sh`（或[發布版本](#發布版本)交給[自動更新](#自動更新)） |
| 金鑰、使用者、預算 | 管理介面 |

不要直接改伺服器上的版控檔案，`update.sh` 會拒絕執行。可用的變數見[設定](configuration.md#settingsenv)。

## 調整併發

用自己的實際影像壓測，金鑰的上限要高於壓測的量：新金鑰預設[同時 16 件](configuration.md#閘道與存取)。一次改一個設定（`apple-vision`、`pp-ocr` 改 `OCR_FAST_WORKERS`，`hybrid-ocr` 改 `OCR_DUAL_WORKERS`），重啟後再跑一次：

```bash
read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY && echo
```

```bash
scripts/service.sh restart
```

```bash
uv run --project services/ocr --group client python services/ocr/bench.py hybrid-ocr sample1.jpg sample2.jpg -c 8 -n 40
```

挑吞吐最高且 p95 可接受的值。重啟後要等模型載完（看 `ocr.log`）再量。同時看記憶體尖峰：

```bash
footprint $(pgrep -f spawn_main) | grep phys_footprint
```

每個程序各載一份引擎，留意總量。超過「程序數加佇列」的請求會收到 429，三個行程池各算各的；`full` 預設在 48 GB 以上的 Mac 是 2 個程序，其餘 1 個（`OCR_FULL_WORKERS`）。

## 改用個人管理員帳號

`admin` 是共用的啟動帳號。建立個人帳號再停用它的步驟見[管理員手冊](admin-manual.md#2-換成個人管理員帳號)。

## 備份

每天 03:30 自動備份到 `~/Library/Application Support/macos-ai-gateway/backups/`，保留最近 14 份（`BACKUP_KEEP`）。手動：

```bash
scripts/backup.sh
```

備份只有資料庫，而且與資料庫在同一顆磁碟。要異地保存，讓 Time Machine 或同步工具涵蓋 `backups/` 這個資料夾；同步工具不要涵蓋旁邊的 `documents/`，裡面是使用者的文件，複製出去的那份不會跟著到期刪除。salt key 另存密碼管理器，`models/` 可以重新下載。

## 排程

定時工作用 macOS 內建的 **launchd**（使用者的 LaunchAgent），不用 cron，也不另裝排程器。`scripts/service.sh install` 產生 plist 並載入，不用手動編輯。

| 工作 | 時間（本機時區，預設） | 執行 | 何時安裝 | 日誌 |
| :--- | :--- | :--- | :--- | :--- |
| `backup` | 每天 03:30 | `scripts/backup.sh` | 一定裝 | `backup.log` |
| `update` | 每天 04:30 | `scripts/update.sh --release` | `AUTO_UPDATE=true` | `update.log` |
| `registry` | 每天 06:30，另在登入載入時 | `scripts/registry.sh` | 一定裝 | `registry.log` |

日誌都在 `~/Library/Logs/macos-ai-gateway/`，plist 在 `~/Library/LaunchAgents/local.macos-ai-gateway.<工作>.plist`。

### 配置

時間、下載網址、檢查門檻與重試次數寫在版控的 [`config/jobs.env`](../../config/jobs.env)，程式裡沒有寫死。主機的 `settings.env` 不能覆蓋它，git 裡寫的就是主機應有的狀態（GitOps）：

```mermaid
flowchart LR
    edit["改 config/jobs.env"] --> pr["PR 與 CI"]
    pr --> tag["簽章版本標籤"]
    tag --> pull["主機拉取<br/>update.sh"]
    pull --> apply["service.sh install<br/>重建 launchd 工作"]
```

開了[自動更新](#自動更新)的主機會自己拉取。手動改主機上的 plist，會在下次套用版本時被蓋掉；兩次發版之間不會持續比對。

### 實作

| 部分 | 語言與套件 |
| :--- | :--- |
| 排程與安裝 | Bash、macOS 內建的 launchd |
| 下載 | 系統的 `curl` |
| 檢查、建表、查詢 | Python 3.13，只用標準函式庫（`zipfile`、`csv`、`sqlite3`、`fcntl`） |

沒有新增第三方套件。

看狀態與上次結束碼：

```bash
scripts/service.sh status
```

不等排程、現在就跑一次登記名更新：

```bash
launchctl kickstart gui/$(id -u)/local.macos-ai-gateway.registry
```

### 和 Kubernetes CronJob 的對照

`registry` 工作照 [CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/) 的做法設計：

| CronJob | 這裡 |
| :--- | :--- |
| `schedule` | `StartCalendarInterval` |
| `concurrencyPolicy: Forbid` | 檔案鎖 `var/registry.lock`；拿不到就略過這次 |
| 錯過的排程（`startingDeadlineSeconds`） | 睡眠中錯過的，launchd 醒來補跑一次；關機錯過的，登入載入時補跑 |
| 工作要可重複執行 | 來源沒有比現有資料新就不下載、不改檔 |
| `backoffLimit` | `curl --retry`（`REGISTRY_RETRIES`），間隔逐次加倍 |
| `activeDeadlineSeconds` | `REGISTRY_ATTEMPT_SECONDS`、`REGISTRY_TOTAL_SECONDS` |
| 失敗不影響現況 | 建在旁邊、檢查過才改名換上；失敗保留舊檔 |
| 告警 | 資料超過 `REGISTRY_STALE_DAYS` 天或一直抓不到時，`scripts/healthcheck.sh` 報警告 |

資料內容與欄位見[賣方登記名規格書](seller-registry-spec.md)。

## 還原資料庫

會覆寫目前的 Bifrost SQLite 資料庫。現況還可能要用時，先跑一次 `scripts/backup.sh`。

```bash
scripts/service.sh uninstall
```

```bash
mkdir -p ~/macos-ai-gateway/var/bifrost && cp "備份檔路徑" ~/macos-ai-gateway/var/bifrost/config.db && chmod 600 ~/macos-ai-gateway/var/bifrost/config.db
```

```bash
scripts/service.sh install
```

## 換一台機器

1. 新機器照[伺服器部署](deploy-server.md)做到第 4 步（`brew install uv caddy`），並 clone 專案。
2. 複製舊機器的 `models/`、`settings.env` 與 `bifrost-keys.json`（權限 `0600`），再執行 `scripts/setup.sh`；有 `models/` 就不用重新下載。
3. 若需沿用原本主金鑰，將舊機器的 `LITELLM_MASTER_KEY` 寫入新機器 Keychain，執行 `scripts/service.sh install` 即可由 `render.py` 自動重建 `var/bifrost/config.json`。

有用 Cloudflare Tunnel 時，主機名與 Tunnel 都可以沿用，呼叫端不用改：

1. 用 SSH 把舊機器 `~/.cloudflared/` 的 `config.yml` 與 `<UUID>.json` 複製到新機器的同一個位置，改掉 `config.yml` 裡的使用者名稱。`<UUID>.json` 是憑證，不要經過雲端硬碟或 email。
2. 新機器[設成常駐服務](deploy-server.md#設成常駐服務)。
3. 確認可用後，在舊機器停掉並刪除 `~/.cloudflared/`。兩台同時執行時，請求會分到任一台：

```bash
cloudflared service uninstall
```

有用 WireGuard 時，在新機器照[改用 WireGuard](deploy-server.md#改用-wireguard)安裝並產生新的金鑰，`wireproxy.conf` 從舊機器複製。請對端把舊的公鑰換成新的，VPN 位址沿用，呼叫端不用改。

## 升級相依

在開發端做，見[開發](development.md#升級-litellm)；推送後伺服器只執行 `scripts/update.sh`。

## 修補期限

伺服器關掉了 macOS 自動安裝，Homebrew 裝的元件 Dependabot 也看不到，要自己排。

| 嚴重程度 | 期限 |
| :--- | :--- |
| 已被利用；或公開入口（Bifrost、Caddy、`cloudflared`）的重大、高風險漏洞 | 3 天。修不了就先關掉公開入口 |
| 其他重大、高風險漏洞 | 14 天 |
| 其餘更新 | 每月一次的維護時段 |

| 元件 | 看哪裡 | 另有的限制 | 在伺服器更新 |
| :--- | :--- | :--- | :--- |
| Bifrost（Go 閘道） | [發布頁](https://github.com/maximhq/bifrost/releases) | 版本鎖定於 `gateway/bifrost/fetch.sh` | 更新 `BIFROST_VERSION` 後執行 `gateway/bifrost/fetch.sh` 並 `scripts/service.sh restart` |
| Caddy | [發布頁](https://github.com/caddyserver/caddy/releases) | | `brew upgrade caddy`，再 `scripts/service.sh restart` |
| `cloudflared` | [發布頁](https://github.com/cloudflare/cloudflared/releases) | 只[支援](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)最新版一年內的版本 | `brew upgrade cloudflared`，再 `launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared` |
| macOS | [Apple 安全性發布](https://support.apple.com/100100) | | `softwareupdate -l`、`sudo softwareupdate -i -a -R`（會重開機，要有人能解鎖登入） |

## 移除

```bash
scripts/service.sh uninstall
```

只移除常駐服務；資料庫、Keychain 項目、權重與備份保留。文件 API 的上傳檔與結果也會留著，而且服務停了就不會到期刪除。要一併刪除（無法復原）：

```bash
scripts/service.sh uninstall --documents
```

這也會刪掉[刪除紀錄](documents-api.md#刪除紀錄)與簽章金鑰，而被解除安裝刪掉的文件本身不會有紀錄。紀錄要留存時，先把文件資料夾裡的 `documents.db*` 與 `record-key*` 複製到別處。
