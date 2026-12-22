# 維運

[English](../en/operations.md) · **繁體中文**

給管理已上線伺服器的人。前提是照[伺服器部署](deploy-server.md)架好；指令都在 `~/macos-ai-gateway` 執行，透過 SSH 時先 `security unlock-keychain`。

## 日常檢查

```bash
scripts/service.sh status
```

服務健康狀態裡 `pending` 長時間貼近 `slots + queue`，或 `rejected` 一直增加，代表處理不完。日誌在 `~/Library/Logs/macos-ai-gateway/`。

這裡沒有任何告警。用外部監控盯 `/health/readiness`，並不時確認有新的備份檔。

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

更新由人執行，不設排程：這台機器持有金鑰與文件，新版本何時上線由管理者決定。

冒煙測試讓每個引擎實際辨識一次，起得來但認不出字的版本一樣會退回。資料表遷移無法倒退。退回舊版後閘道異常，就用更新前那份備份[還原](#還原資料庫)。

套用期間服務會中斷，挑離峰時間執行。

## 改設定

| 改什麼 | 在哪改 |
| :--- | :--- |
| 這台機器的併發、監聽位址等 | `~/Library/Application Support/macos-ai-gateway/settings.env`，再 `scripts/service.sh restart` |
| 模型清單、紀錄保留天數等所有機器共用的 | 開發端改、提交、推送，伺服器 `scripts/update.sh` |
| 金鑰、使用者、預算 | 管理介面 |

不要直接改伺服器上的版控檔案，`update.sh` 會拒絕執行。可用的變數見[設定](configuration.md#settingsenv)。

## 調整併發

用自己的實際影像壓測。一次改一個設定（`apple-vision`、`pp-ocr` 改 `OCR_FAST_WORKERS`，`hybrid-ocr` 改 `OCR_DUAL_WORKERS`），重啟後再跑一次：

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

每個程序各載一份引擎，留意總量。超過「程序數加佇列」的請求會收到 429，三個行程池各算各的；`full` 固定一個程序。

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

3. 執行 `scripts/setup.sh`，複製舊機器的備份檔、`models/` 與 `settings.env`。
4. 照[還原資料庫](#還原資料庫)匯入。虛擬金鑰、使用者與用量隨資料庫帶過去；`admin` 密碼是新機器產生的。

用內附 Caddy 時，它的 CA 不在備份裡。新機器會自己產生一個，原本的呼叫端就全部連不上。二選一：

- **沿用**：第一次執行 `scripts/service.sh install` 之前，把舊機器的 `~/Library/Application Support/Caddy/pki/` 整個用 SSH 複製到新機器的同一個位置，新機器確認可用後刪掉舊機器上的。裡面有 CA 的私鑰，不要經過雲端硬碟或 email。主機名不變，呼叫端就不用改。
- **換新**：重新[交付根憑證](deploy-server.md#交付根憑證)與新的指紋。舊機器的私鑰可能外洩時一定要選這個。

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
