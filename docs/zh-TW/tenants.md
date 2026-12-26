# 管理員帳號與租戶

從全新安裝的閘道，做到每個租戶有自己的金鑰、模型清單與速率上限。指令以 LiteLLM 1.114.3、沒有企業授權實跑驗證；介面選單名稱可能隨版本不同。

先照[伺服器部署](deploy-server.md)裝好閘道。

## 租戶是什麼

一個租戶就是 LiteLLM 的一個 **Team**，呼叫端拿屬於該 Team 的金鑰。

| 功能 | 沒有企業授權 |
| :--- | :--- |
| Team：模型清單、每分鐘請求數、停用 | 可用 |
| 虛擬金鑰歸屬 Team | 可用 |
| Organization（Team 上一層） | 不可用，回 403 |
| 指定 Team 管理員 | 不可用，回 400 |
| 金鑰標籤 | 不可用 |

所以租戶全部由你（閘道管理員）建立和維護。

## 1. 連到伺服器

在自己的電腦開 SSH 通道，視窗保持開著：

```bash
ssh -L 4000:127.0.0.1:4000 使用者@伺服器
```

下面的指令都在這個 SSH 視窗（伺服器上）執行，介面在自己電腦開 <http://127.0.0.1:4000/ui>。本機的 4000 埠被佔用時，把第一個 `4000` 換成別的埠，網址跟著改。

## 2. 建立個人管理員帳號

`admin` 是共用的啟動帳號，先換成自己的。

1. 讀 `admin` 密碼：

   ```bash
   security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
   ```

2. 開 <http://127.0.0.1:4000/ui>，用 `admin` 登入。
3. 左側 **Internal Users** → **Invite User**，填自己的 Email，角色選 `proxy_admin`。
4. 複製邀請連結，用無痕視窗開啟，設密碼。密碼至少 12 字，要有大寫、小寫、數字和符號。連結 7 天內有效。
5. 用 Email 與新密碼登入一次。**登得進去才做下一節。**

LiteLLM 設密碼時會把密碼雜湊的前 5 碼送到 haveibeenpwned.com 查是否外洩，查不到該服務就放行。

## 3. 停用共用帳號

在伺服器上：

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/service.sh restart
```

用 `admin` 應該登不進去，個人帳號可以。要復原就刪掉那一行再重啟。主金鑰不受影響。

## 4. 建立租戶

介面：左側 **Teams** → **Create Team**，填名稱，**Models** 只選這個租戶可以用的，設每分鐘請求數（RPM）。**Models 不要留空**，留空代表全部模型。

用指令做（以虛構租戶 `acme` 為例）。先在伺服器的同一個視窗定義 `api`，它從標準輸入送主金鑰，金鑰不會出現在行程清單：

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

```bash
api /team/new -d '{"team_alias": "acme", "models": ["pp-ocr", "hybrid-ocr"], "rpm_limit": 120}'
```

把回應裡的 `team_id` 存起來：

```bash
TEAM_ID=貼上team_id
```

## 5. 發租戶金鑰

**每一把租戶金鑰都要指定 Team。** 沒指定 Team 的金鑰可以用全部模型，也不受租戶上限。

介面：**Virtual Keys** → **Create New Key**，**Team** 選該租戶。或用指令：

```bash
api /key/generate -d "{\"team_id\": \"$TEAM_ID\", \"key_alias\": \"acme-app\", \"duration\": \"90d\"}"
```

`key` 只顯示一次，經安全管道交給租戶。金鑰沒指定模型時沿用 Team 的清單；指定清單以外的模型也呼叫不到。速率另受[新金鑰的預設值](configuration.md#閘道與存取)限制。

租戶要用[文件 API](documents-api.md)時，金鑰要多給 `allowed_routes`（不要用 `scripts/documents-key.sh new`，它建的金鑰不屬於任何 Team）：

```bash
api /key/generate -d "{\"team_id\": \"$TEAM_ID\", \"key_alias\": \"acme-documents\", \"allowed_routes\": [\"llm_api_routes\", \"info_routes\", \"/v1/documents\", \"/v1/documents/*\"]}"
```

文件工作按金鑰的 `user_id` 歸屬：沒給 `user_id` 時每把金鑰只看得到自己的工作。要讓同一租戶的金鑰互看，給它們相同、且**只屬於這個租戶**的 `user_id`。

## 6. 驗收

```bash
TENANT_KEY=貼上金鑰
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY"
```

只應列出該租戶的模型。再呼叫一個清單以外的模型，應回 403：

```bash
curl -sS -H @- -H 'Content-Type: application/json' http://127.0.0.1:4000/v1/chat/completions -d '{"model": "redact", "messages": [{"role": "user", "content": "x"}]}' <<<"Authorization: Bearer $TENANT_KEY"
```

超過 Team 的每分鐘請求數回 429。

## 日常維護

| 要做的事 | 指令 |
| :--- | :--- |
| 暫停整個租戶（金鑰回 401） | `api /team/block -d "{\"team_id\": \"$TEAM_ID\"}"` |
| 恢復 | `api /team/unblock -d "{\"team_id\": \"$TEAM_ID\"}"` |
| 改模型或上限 | `api /team/update -d "{\"team_id\": \"$TEAM_ID\", \"rpm_limit\": 60}"` |
| 撤銷一把金鑰 | `api /key/delete -d '{"key_aliases": ["acme-app"]}'` |
| 刪除租戶 | `api /team/delete -d "{\"team_ids\": [\"$TEAM_ID\"]}"` |

做完清掉變數：

```bash
unset MASTER_KEY TENANT_KEY
```

## 租戶要介面帳號時

租戶只需要金鑰，通常不用帳號。

新帳號（`proxy_admin` 除外）預設是 `no-default-models`：建得出個人金鑰，但呼叫任何模型都回 403，只有屬於 Team 的金鑰能用。這個預設在 `gateway/config.yaml` 的 `default_internal_user_params`。**建帳號時指定了模型清單就以清單為準**，不要指定。

介面用 **Internal Users** → **Invite User** 建立，或用指令：

```bash
api /user/new -d '{"user_email": "user@example.com", "user_role": "internal_user", "auto_create_key": false}'
```

```bash
api /invitation/new -d '{"user_id": "貼上user_id"}'
```

邀請連結是 `http://127.0.0.1:4000/ui/onboarding?invitation_id=貼上回應的id`。對方要能開 SSH 通道或 WireGuard 才連得到介面。

**這個預設加入前建立的帳號不會改變**，要在 **Internal Users** 逐一檢查，或用 `api /user/update -d '{"user_id": "貼上user_id", "models": ["no-default-models"]}'`。

## 隔離做到哪裡

| 項目 | 現況 |
| :--- | :--- |
| 可用模型、金鑰、停用 | 按租戶分開 |
| 每分鐘請求數 | 按 Team 限制 |
| 預算（`max_budget`） | **沒有作用**：本地模型沒有定價，花費永遠是 0 |
| 服務佇列 | **不分租戶**：閘道不把呼叫端的標頭轉給服務，全部請求排在同一隊，靠 Team 與金鑰的速率上限擋住單一租戶 |
| 資料 | 同一個資料庫與同一批服務行程；閘道管理員看得到全部用量 |

租戶之間必須完全隔開（資料庫、行程、機器）時，這套做法不夠，要各架一套。
