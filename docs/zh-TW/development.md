# 開發

[English](../en/development.md) · **繁體中文**

給要改這個專案的人。元件與程式檔的對應見[架構](architecture.md#元件)。在開發機做，伺服器只執行 `scripts/update.sh`。

## 前景執行

照[第一次跑起來](getting-started.md)建好環境後，兩個終端機各一支：

```bash
scripts/run-worker.sh
```

```bash
scripts/run-gateway.sh
```

改了 Python 程式要重啟 worker。只測辨識邏輯時不必開閘道：

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --group client python client.py apple-vision samples/hello.png
```

## 不用真權重測併發與排隊

SikaDeer-OCR 倉庫的測試工具能產生隨機權重的小模型，結構與正式版相同、輸出是亂碼，足以驗排隊、429 與程序重建。在專案目錄執行：

```bash
git clone https://github.com/OpenFormosa/sikadeer-ocr /tmp/sikadeer-src
```

```bash
git -C /tmp/sikadeer-src checkout efee55f0efcf879573e4a2f77547783ec98de104
```

```bash
uv run python /tmp/sikadeer-src/tests/make_tiny_release.py /tmp/sikadeer-tiny
```

```bash
SIKADEER_MODEL_DIR=/tmp/sikadeer-tiny OCR_WORKERS=3 OCR_QUEUE=2 scripts/run-worker.sh
```

同時送超過 5 個 `sikadeer-ocr` 請求應看到 429；用 `kill -9` 結束一個模型程序，下一個請求回 503，再下一個恢復。`settings.env` 有同名設定時會蓋過指令列的值。

## 改完要驗什麼

倉庫沒有自動化測試。依改動範圍手動驗：

| 改了什麼 | 驗什麼 |
| :--- | :--- |
| `worker.py`、`engine.py` | 三個模型各打一張；併發改動另照上一節 |
| 排版順序、併框、裁切 | 用有標準答案的影像重量[辨識評測](evaluation.md)的數字 |
| `litellm_config.yaml`、`gateway/` | `scripts/run-gateway.sh` 起得來、虛擬金鑰打得通、`/ui` 能登入 |
| `scripts/` | `bash -n` 檢查語法，再實際跑該腳本 |

## 升級 LiteLLM

1.82.7、1.82.8、1.107.0 是[惡意版本](https://github.com/advisories/GHSA-92x9-889m-jgmw)。先看[安全公告](https://github.com/BerriAI/litellm/security/advisories)（查證於 2026-12），改 `gateway/pyproject.toml` 的版本後重產鎖檔：

```bash
uv lock --project gateway
```

```bash
scripts/backup.sh && scripts/setup.sh
```

`setup.sh` 會擋掉沒附 Admin UI 的版本。啟動閘道時資料表遷移自動套用，確認能啟動後提交推送。

## 升級 SikaDeer-OCR

函式庫版本在 `pyproject.toml` 的 `rev`，權重版本在[部署指令](deploy-server.md#6-下載-sikadeer-ocr-權重)的 `--revision`，兩者分開釘。權重 repo 的 `barbet/` 含載入時會執行的程式，換版前先看差異。改完重產鎖檔：

```bash
uv lock
```

換版後重量一次[辨識評測](evaluation.md)。

## 加一個辨識引擎

1. 在 `worker.py` 的 `MODELS` 加名稱，寫執行函式，在 `chat_completions` 分流。
2. 回傳至少含 `text` 的 dict；吃 GPU 的工作交給 `infer()`，才會進同一個佇列。
3. 在 `litellm_config.yaml` 的 `model_list` 加一筆。
4. 更新 [API](api.md) 與[模型選擇](models.md)。

## 發佈到伺服器

提交並推到 `main`，再到伺服器執行 `scripts/update.sh`。文件和它描述的程式在同一個提交裡改。

索引是 `README.md` 與 `README.zh-TW.md`。文件有 `docs/en/`、`docs/zh-TW/` 兩份，一起改。架構圖由 `docs/assets/` 的 `.yml` 畫出，改規格再重畫。
