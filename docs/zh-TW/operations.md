# 維運

[English](../en/operations.md) · **繁體中文**

給管理已上線伺服器的人。前提是照[伺服器部署](deploy-server.md)架好；指令都在 `~/macos-ai-gateway` 執行，透過 SSH 時先 `security unlock-keychain`。

## 日常檢查

```bash
scripts/service.sh status
```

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

`admin` 是共用的啟動帳號。

1. 管理介面 → Internal Users → Invite User，角色選 `proxy_admin`，開邀請連結設密碼。
2. 登出，確認新帳號能登入。
3. 停用共用帳號：

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh restart
```

順序不能反，沒有個人帳號就停用會登不進介面。刪掉那一行再重啟即可復原。

## 備份

每天 03:30 自動備份到 `~/Library/Application Support/macos-ai-gateway/backups/`，保留最近 14 份（`BACKUP_KEEP`）。手動：

```bash
scripts/backup.sh
```

備份只有資料庫，而且與資料庫在同一顆磁碟。要異地保存，讓 Time Machine 或同步工具涵蓋 `backups/` 這個資料夾；同步工具不要涵蓋旁邊的 `documents/`，裡面是使用者的文件，複製出去的那份不會跟著到期刪除。salt key 另存密碼管理器，`models/` 可以重新下載。

## 還原資料庫

會刪掉目前的資料庫。現況還可能要用時，先跑一次 `scripts/backup.sh`。

```bash
export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"
```

```bash
scripts/service.sh uninstall
```

```bash
dropdb --if-exists litellm && scripts/setup.sh
```

```bash
pg_restore --no-owner --role=litellm -d litellm "備份檔路徑"
```

```bash
scripts/service.sh install
```

## 換一台機器

1. 新機器照[伺服器部署](deploy-server.md)做到第 4 步，並 clone 專案。
2. 放回原本的 salt key（否則 `setup.sh` 產生新的，舊憑證解不開）：

```bash
read -rs "KEY?LITELLM_SALT_KEY: " && echo && printf 'add-generic-password -a "%s" -s LITELLM_SALT_KEY -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

3. 複製舊機器的備份檔、`models/` 與 `settings.env`，再執行 `scripts/setup.sh`；有 `models/` 就不用重新下載。
4. 照[還原資料庫](#還原資料庫)匯入。虛擬金鑰、使用者與用量隨資料庫帶過去；`admin` 密碼是新機器產生的。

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

## 移除

```bash
scripts/service.sh uninstall
```

只移除常駐服務；資料庫、Keychain 項目、權重與備份保留。文件 API 的上傳檔與結果也會留著，而且服務停了就不會到期刪除。要一併刪除（無法復原）：

```bash
scripts/service.sh uninstall --documents
```

這也會刪掉[刪除紀錄](documents-api.md#刪除紀錄)與簽章金鑰，而被解除安裝刪掉的文件本身不會有紀錄。紀錄要留存時，先把文件資料夾裡的 `documents.db*` 與 `record-key*` 複製到別處。
