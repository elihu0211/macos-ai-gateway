# 各語言架構分工

[English](../en/language-architecture.md) · **繁體中文**

說明 `macos-ai-gateway` 在 **Mac Studio M5 Max 48 GB**（18 核心、32／40 核 GPU、48 GB 統一記憶體、無容器、launchd + Homebrew + Keychain）上，各程式語言（Go、Rust、Swift／Obj-C、C++／Obj-C++、Python）的最佳責任邊界與漸進重構路線。系統現況見[架構](architecture.md)，OCR 雙讀管線細節見[雙讀架構](../../services/ocr/docs/ARCHITECTURE.md)。

<img src="../assets/language-architecture.zh-TW.png" alt="各語言在 macos-ai-gateway 的最佳位置分層架構圖" width="100%">

## 核心原則

**不要用單一語言整包重寫。**

- **全面改寫 C++** 會讓 15 個高度客製的 OCR 前處理與長尾規則（疊放單據、便利貼、紅藍章、側躺行、金額日期核對）迭代速度掉到 1/3～1/5，且伺服器 CD 得額外維護龐大編譯工具鏈；在實測中，前處理瓶頸遠小於模型推論與 PDF 沙盒冷啟動。
- **全面停留在 Python** 則會在高併發閘道、惡意 PDF 沙盒冷啟動、50 MP 影像脫敏與統一 GPU 排程上付出 GIL、記憶體占用與跨行程 IPC 稅。
- **最佳策略**：**執行期熱路徑交給最適合的原生語言，離線研發與長尾規則永久保留 Python**，各層透過清晰且穩定的邊界（HTTP loopback、共享記憶體、`stdin`/`stdout` 管線、C ABI）解耦。

## 各語言責任矩陣

| 語言 | 最佳位置（對應模組） | 為什麼是它（M5 Max 48 GB 優勢） | 不該放它的層（反模式） |
| :--- | :--- | :--- | :--- |
| **Go** | • 入口網路：`deploy/`（`cloudflared`、`wireproxy`）<br>• API 閘道：`gateway/`（長期取代 LiteLLM）<br>• HTTP 入口與排程：`services/ocr/worker.py`、`services/ocr/documents/` | 單一靜態執行檔、常駐記憶體僅 ~30–50 MB（比 Python 閘道＋FastAPI 省數百 MB）；原生 goroutine 扛高併發排隊、逾時取消與串流；消除 LiteLLM 供應鏈依賴爆炸風險，與現有 `wireproxy` 同生態。 | 影像運算與深度學習推論（`cgo` 呼叫 C++／Metal 序列化與除錯成本高）。 |
| **Rust** | • PDF 沙盒解析（可選取代 `lib/aigw/pdfchild.py`）<br>• 去識別化引擎：`services/redact/`（規則比對、影像擦除，透過 `PyO3` 暴露） | 面對惡意／畸形 PDF 與 50 MP 影像時具**記憶體安全保證**（不 Segfault、防緩衝區溢位）；無 GC、冷啟動 < 5 ms；多執行緒無 GIL，適合正則與影像像素遮蔽併發。 | Apple GPU／CoreML／MLX 推論（生態遠不如 Obj-C++／C++／Python 成熟）。 |
| **Swift / Obj-C** | • 原生 PDF 沙盒：`lib/aigw/pdfchild.swift`（已直連 `libpdfium.dylib`）<br>• 原生文件結構辨識：`services/ocr/src/pipeline/vision_docs.swift`（macOS 26+ `RecognizeDocumentsRequest`，輸出段落／清單／表格／條碼）<br>• Apple 原生框架橋接：`Vision`、`PDFKit`、`ImageIO`、`Accelerate (vImage)`、`CoreImage` | Mac Studio **系統內建 `/usr/bin/swift` 零安裝即可編譯**（產出各僅 ~95–107 KB）；直接吃 `sandbox_init`、Accelerate NEON SIMD 與 Apple Silicon 硬體框架，無第三方套件相依。 | 跨平台 Linux 伺服器核心邏輯或需要自行微調的 ML 訓練管線。 |
| **C++ / Obj-C++** | • 統一 GPU 推論行程：`services/ocr/src/pipeline/inference.py`（長期整合 `CoreML`＋`Metal 4`＋`MLX C++`）<br>• Profiler 證實的影像熱點：`stamps.py`、`sheets.py`、`notes.py`（`nanobind` 掛回 Python） | 直連 **Metal 4 / CoreML / MLX C++ / ONNX Runtime C++**，可在 48 GB 統一記憶體上做到 `IOSurface` / `CVPixelBuffer` 零拷貝；可精準控制記憶體池與動態併批，吃滿 M5 Max GPU 每核內建的 Neural Accelerator。 | 長尾業務規則、HTTP 路由、設定管理與快速變動的雙讀仲裁策略。 |
| **Python** | • 離線研發與回歸：`trainer_ctc.py`、`evaluate.py`、`bench.py`<br>• **可插拔前處理管線**：`services/ocr/src/pipeline/preprocess/`（`PageContext`、`Stage` Protocol、`registry.py`、`presets`、每階段獨立檔，日後任一熱點可無痛抽換成 C++ `nanobind`／Swift）<br>• 長尾仲裁：`services/ocr/src/pipeline/` | 所有 SOTA 文件理解模型（PP-OCRv6、SikaDeer、版面與表格）的源頭都在 Python；視覺化 Debug、資料清洗、模型微調與 CER 回歸評測效率無可取代。 | 高併發公網閘道、不可信 PDF 沙盒、跨程序 GPU 推論排程熱路徑。 |

## 跨層介面與 IPC 邊界

```mermaid
flowchart LR
  GO["Go 閘道與排程"] -->|"HTTP loopback (127.0.0.1)"| PY["Python 前處理與仲裁"]
  GO -->|"stdin JSON + raw RGB pipe"| SB["Swift / Rust PDF 沙盒<br/>(sandbox_init)"]
  GO -->|"HTTP /v1"| RD["Rust 去識別化引擎<br/>(services/redact)"]
  PY <-->|"nanobind / PyO3 (in-process)"| HOT["C++ 影像熱點"]
  PY <-->|"Unix Socket + Shared Memory<br/>(Zero-copy tensors)"| GPU["C++ / Obj-C++ GPU 推論行程<br/>(CoreML · MLX · Metal 4)"]
```

| 邊界 | 傳輸／呼叫方式 | 設計理由 |
| :--- | :--- | :--- |
| 入口 ↔ 閘道 ↔ 服務 | HTTP / `127.0.0.1` loopback | 符合現有安全邊界，服務彼此可獨立升級與重啟 |
| 排程 ↔ PDF 沙盒 | `stdin`/`stdout` JSON 行 + 原始 RGB bytes | 完全隔離不可信檔案，搭配 `sandbox_init` 與 `phys_footprint`／逾時強制回收 |
| 工作行程 ↔ GPU 推論行程 | Unix Socket 控制 + Shared Memory 張量 | 38 MB 浮點頁面走 socket 需 >100 ms，共享記憶體可做到毫秒級零拷貝 |
| Python ↔ 單一算子熱點 | `nanobind`（C++）／`PyO3`（Rust） | 僅在 Profiler 證實占比 >5% 的單一函式抽離，保持呼叫介面最薄 |

## 漸進重構路線與觸發條件

| 階段 | 狀態 | 內容 | 觸發／驗收條件 |
| :--- | :--- | :--- | :--- |
| **Phase 1** | 已完成（PR #64） | M5 Max 48 GB GPU 預設全開（`coreml.enabled: true`、SikaDeer-Flash MPS BF16、`full × 2`、`_PdfCache`、並行 `kv`） | M5 Max 實測 `pp-ocr` **466.1 頁/分**、`hybrid-ocr` **196.4 頁/分**（單頁 `0.58 s`）、`kv` **1.76 s / 49.1 張/分**、`phys_footprint` **22.19 GB / 0 swap** |
| **Phase 2** | 已完成（PR #65 + #66） | 原生 `lib/aigw/pdfchild.swift` 直連 `libpdfium.dylib`（`sandbox_init` 前 `dlopen`，找不到退回 `PDFKit`）；確認 `performance_cores()` 在 M5 Max 正確回報 **18 核**（`6 Super + 12 Performance`） | 10 頁 200 DPI PDF 冷開 `68.2 → 25.5 ms/頁`（2.67×）、重用 `16.6 → 9.3 ms/頁`（1.79×）、逐像素差 `0` |
| **Phase 3** | 已剖析（暫不盲目重寫 C++） | **M5 Max 48 GB（`6a6fe16`）實機剖析結果**：15 個純 Python 前處理與仲裁模組合計僅 **48.6–59.8 ms（1.5%–3.2%）**（`sheet_note` 的 `regions` 為 `79.9 ms`，3.7%），`services/redact/` 整頁 28 處脫敏僅 **550.4 ms**，確認**不需整包重寫 C++**。真正大頭為重複整頁 `det`（已於 PR #67 將紅章去章重偵測改為 ROI 局部偵測，實測 **1,080.7 → 190.4 ms，5.67×**）。`SikaDeer-OCR 1.22B` 的客製 Barbet `mixer` Mamba2+Attention 層非標準 HF 架構，且 M5 Max PyTorch MPS BF16 僅用 `3.51 GB`／行程（尚餘 ~25.8 GB），優先調高 `OCR_FULL_WORKERS` 即可 | 僅在未來實測單一算子 >5% 且非模型推論時，才抽離成 `C++ / nanobind` 或 `Rust / PyO3` |
| **Phase 4** | 依規模觸發 | 以 **Go** 取代 LiteLLM 閘道與 `worker.py`／`/v1/documents` 排程層 | 併發 >200 RPS、需徹底移除 LiteLLM Python 供應鏈風險，或需壓低常駐記憶體時啟動 |

## Mac Studio M5 Max 48 GB 部署與 CD 原則

- **維持無容器原生架構**：macOS Linux VM 無法使用 Metal、CoreML 與 Apple Vision，因此所有語言產物皆透過 Homebrew、`launchd`（LaunchAgent）與 Keychain 部署。
- **善用內建工具鏈**：伺服器已預裝 `/usr/bin/swift` 與 `/usr/bin/clang`；`scripts/setup.sh` 在有 `swiftc` 時自動編譯 `lib/aigw/pdfchild-native`，編譯失敗自動退回 `pdfchild.py`，不破壞既有 `scripts/update.sh` 的安全回滾機制。
- **新增 Rust／Go 的前提**：僅在 Phase 3／4 實際啟動時才將 `cargo` 或 `go` 納入部署需求，或由 CI 預先交叉編譯出 arm64 單一執行檔供伺服器拉取，維持正式機環境乾淨。
- **每階段皆保留可逆開關**：所有原生加速路徑都應具備環境變數或自動 fallback，確保任一原生元件異常時服務仍能退回已驗證的基準路徑。
