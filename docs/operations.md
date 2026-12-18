# 維運

給管理已上線伺服器的人。前提是照[伺服器部署](deploy-server.md)架好；指令都在 `~/macos-ocr-gateway` 執行，透過 SSH 時先 `security unlock-keychain`。

## 日常檢查

```bash
scripts/service.sh status
```

```bash
curl -s http://127.0.0.1:8001/health
```

`pending` 長時間貼近 `workers + queue` 代表處理不完。日誌在 `~/Library/Logs/macos-ocr-gateway/`。

## 更新

```bash
scripts/update.sh
```

```mermaid
---
config:
  look: neo
---
flowchart TB
  S["執行 update.sh"] --> D{"工作目錄<br/>有本機變更？"}
  D -->|"有"| X["拒絕"]
  D -->|"沒有"| N{"遠端有<br/>新提交？"}
  N -->|"沒有"| E["結束"]
  N -->|"有"| B["列出提交、備份資料庫"]
  B --> A["套用：安裝相依、重裝服務"]
  A --> H{"健康檢查<br/>通過？"}
  H -->|"是"| OK["完成"]
  H -->|"否"| R["退回原版本並重新套用"]
```

資料表遷移無法倒退。退回舊版後閘道異常，就用更新前那份備份[還原](#還原資料庫)。

套用期間服務會中斷，挑離峰時間執行。

## 改設定

| 改什麼 | 在哪改 |
| :--- | :--- |
| 這台機器的併發、監聽位址等 | `~/Library/Application Support/macos-ocr-gateway/settings.env`，再 `scripts/service.sh restart` |
| 模型清單、紀錄保留天數等所有機器共用的 | 開發端改、提交、推送，伺服器 `scripts/update.sh` |
| 金鑰、使用者、預算 | 管理介面 |

不要直接改伺服器上的版控檔案，`update.sh` 會拒絕執行。可用的變數見[參考](reference.md#settingsenv)。

## 調整併發

用自己的實際影像壓測。改 `OCR_WORKERS` 為 1、2、3，每個值重啟後各跑一次：

```bash
read -rs "OCR_API_KEY?虛擬金鑰: " && export OCR_API_KEY && echo
```

```bash
scripts/service.sh restart
```

```bash
uv run --group client python bench.py hybrid-ocr sample1.jpg sample2.jpg -c 8 -n 40
```

挑吞吐最高且 p95 可接受的值。重啟後要等模型載完（看 `worker.log`）再量。同時看記憶體尖峰：

```bash
footprint $(pgrep -f spawn_main) | grep phys_footprint
```

呼叫端的同時請求數壓在 `OCR_WORKERS + OCR_QUEUE` 以內，超過的會收到 429。

## 改用個人管理員帳號

`admin` 是共用的啟動帳號。

1. 管理介面 → Internal Users → Invite User，角色選 `proxy_admin`，開邀請連結設密碼。
2. 登出，確認新帳號能登入。
3. 停用共用帳號：

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ocr-gateway/settings.env"
```

```bash
scripts/service.sh restart
```

順序不能反，沒有個人帳號就停用會登不進介面。刪掉那一行再重啟即可復原。

## 備份

每天 03:30 自動備份到 `~/Library/Application Support/macos-ocr-gateway/backups/`，保留最近 14 份。手動：

```bash
scripts/backup.sh
```

備份只有資料庫。要異地保存，讓 Time Machine 或同步工具涵蓋備份資料夾；salt key 另存密碼管理器，`models/` 可以重新下載。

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

3. 執行 `scripts/setup.sh`，複製舊機器的備份檔、`models/sikadeer-ocr` 與 `settings.env`。
4. 照[還原資料庫](#還原資料庫)匯入。虛擬金鑰、使用者與用量隨資料庫帶過去；`admin` 密碼是新機器產生的。

## 升級 LiteLLM

在開發端做，不在伺服器上改。1.82.7、1.82.8、1.107.0 是[惡意版本](https://github.com/advisories/GHSA-92x9-889m-jgmw)，先看[安全公告](https://github.com/BerriAI/litellm/security/advisories)（查證於 2026-12），再改 `gateway/pyproject.toml` 的版本後重產鎖檔：

```bash
uv lock --project gateway
```

本機跑 `scripts/setup.sh` 確認管理介面檔案還在、服務能啟動，提交推送，再到伺服器 `scripts/update.sh`。

## 移除

```bash
scripts/service.sh uninstall
```

只移除常駐服務；資料庫、Keychain 項目、權重與備份保留。
