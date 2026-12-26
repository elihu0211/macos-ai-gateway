<p align="center">
  <img src="docs/assets/banner.en.svg" alt="macos-ai-gateway: self-hosted AI gateway for Apple Silicon Macs" width="100%">
</p>

<p align="center">
  <b>English</b> · <a href="README.zh-TW.md">繁體中文</a>
</p>

<p align="center">
  A self-hosted AI gateway for Apple Silicon Macs.<br>
  One OpenAI-compatible endpoint in front of models that run on your own machine, with keys, usage logs and an Admin UI.
</p>

<p align="center">
  <a href="https://github.com/elihu0211/macos-ai-gateway/actions/workflows/ci.yml"><img src="https://github.com/elihu0211/macos-ai-gateway/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20(Apple%20Silicon)-lightgrey" alt="macOS on Apple Silicon">
  <img src="https://img.shields.io/badge/python-3.13-3776ab" alt="Python 3.13">
  <img src="https://img.shields.io/badge/API-OpenAI%20compatible-412991" alt="OpenAI-compatible API">
  <img src="https://img.shields.io/badge/containers-none-success" alt="No containers">
</p>

<p align="center">
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-services">Services</a> ·
  <a href="#%EF%B8%8F-architecture">Architecture</a> ·
  <a href="#-documentation">Documentation</a> ·
  <a href="docs/en/api.md">API</a>
</p>

## ✨ Features

<table>
  <tr>
    <td width="33%" valign="top"><b>🔒 Runs on your Mac</b><br>Models run locally. Inputs and results are never logged.</td>
    <td width="33%" valign="top"><b>🔌 OpenAI-compatible</b><br>Standard Chat Completions, plus <a href="docs/en/api.md#the-ocr-endpoint"><code>/v1/ocr</code></a> for file uploads and an asynchronous <a href="docs/en/documents-api.md">Documents API</a> for whole PDFs.</td>
    <td width="33%" valign="top"><b>🚦 Built to queue</b><br>Bounded queues, 429 when full, and a crashed or hung worker is replaced on its own.</td>
  </tr>
  <tr>
    <td valign="top"><b>🔑 Keys and usage</b><br>Virtual keys, budgets and usage logs from LiteLLM, backed by PostgreSQL.</td>
    <td valign="top"><b>⚙️ Native macOS</b><br>Homebrew, launchd and Keychain. Metal and Apple Vision, no containers.</td>
    <td valign="top"><b>🔁 Safe updates</b><br>Backs up, applies, runs a real inference and rolls back if it fails.</td>
  </tr>
</table>

## 🧩 Services

| Service | Models | What it does | More |
| :--- | :--- | :--- | :--- |
| OCR | `hybrid-ocr`, `pp-ocr`, `sikadeer-ocr`, `apple-vision`, `auto-ocr` | Reads text from images and PDF pages: print, screenshots, forms, and Traditional Chinese handwriting; returns ruled tables as Markdown, turns sideways pages upright and reports the image quality of each page. `auto-ocr` starts with `pp-ocr` and may send a hard page to `paddleocr-vl` | [Dual-read architecture](services/ocr/docs/ARCHITECTURE.md) · [Choosing a model](docs/en/ocr-models.md) · [Evaluation](docs/en/ocr-evaluation.md) |
| MLX OCR | `paddleocr-vl`, `uzhi-ocr` | Vision-language models on Apple Silicon MLX. They generate the page text; `auto-ocr` uses `paddleocr-vl` when a page looks hard to read | [Choosing a model](docs/en/ocr-models.md) |
| Redact | `redact` | Erases personal data from an image or a PDF, in black or as blank paper: Taiwan ID, resident certificate, passport, health card, phone, e-mail, card, address and labelled values in the text, form cells included, and names with no label (Apple's on-device model); seals, pictures, faces and barcodes besides. Returns the new image and where it erased, never what it said | [De-identification API](docs/en/redact-api.md) |

Each service is one folder under `services/`; see [Add a service](docs/en/development.md#add-a-service).

## 🏗️ Architecture

<img src="docs/assets/architecture.en.png" alt="Applications call the LiteLLM gateway, directly or through Cloudflare Tunnel. The gateway forwards to the OCR, de-identification and MLX OCR services on loopback; the OCR service runs the quick engines, the dual read and the full model in three process pools" width="100%">

## 👀 Demo

<table>
  <tr><th>Input</th><th>Output of <code>apple-vision</code></th></tr>
  <tr>
    <td width="60%"><img src="samples/hello.png" alt="A delivery note with two lines of English and a stamp in Chinese" width="100%"></td>
    <td><pre>Delivery note No.2026-1219
Weight 230 kg, checked
覆核完成</pre></td>
  </tr>
</table>

The built-in Admin UI manages a key for every caller:

<img src="docs/assets/admin-ui.jpg" alt="Virtual Keys page of the Admin UI with three keys" width="100%">

## 📈 Performance

`apple-vision`, sent straight to the OCR service with four Vision processes:

| Page | Concurrent requests | Pages per minute | Median latency |
| :--- | :--- | :--- | :--- |
| A4 scan | 1 | 170 | 0.35 s |
| A4 scan | 8 | 590 | 0.76 s |
| 12 MP photo | 8 | 530 | 0.88 s |

Synthetic pages on an M4 Pro with 8 performance cores, checked 2026-12. The gateway adds about 45 ms to a small request. Measure your own documents with `bench.py`. `hybrid-ocr`, on the CPU only, read about 46 synthetic A4 pages a minute, with a median of 0.25 s for a small image.

## 🚀 Quick start

On an Apple Silicon Mac with [Homebrew](https://brew.sh/):

```bash
brew install uv postgresql@18 node && brew services start postgresql@18
```

```bash
git clone https://github.com/elihu0211/macos-ai-gateway.git ~/macos-ai-gateway
```

`setup.sh` downloads every model and stops when one is missing, so first [get access to the two SikaDeer models](docs/en/deploy-server.md#5-get-access-to-the-models):

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

Then sign in at <http://127.0.0.1:4000/ui>. [Getting started](docs/en/getting-started.md) walks through your first request, and [Server deployment](docs/en/deploy-server.md) covers a production machine and access from other computers.

## 📚 Documentation

| Document | Type | Read it to |
| :--- | :--- | :--- |
| [Getting started](docs/en/getting-started.md) | Tutorial | Send your first request |
| [Architecture](docs/en/architecture.md) | Explanation | Understand the parts, queueing and design choices |
| [Language architecture](docs/en/language-architecture.md) | Explanation | Optimal placement of Go, Rust, Swift, C++ and Python and the refactoring roadmap |
| [Server deployment](docs/en/deploy-server.md) | How-to | Take a Mac from empty to serving |
| [Administrator accounts and tenants](docs/en/tenants.md) | How-to | From your own admin account to tenants with their own keys |
| [Security and stability answers](docs/en/security.md) | Explanation | Transport, retention, keys, memory and hostile files: what is covered and what is not |
| [Operations](docs/en/operations.md) | How-to | Update, tune, back up, restore, manage accounts |
| [Troubleshooting](docs/en/troubleshooting.md) | How-to | Fix what you see |
| [Development](docs/en/development.md) | How-to | Change, test, add a service, upgrade and ship |
| [API](docs/en/api.md) | Reference | Which endpoint, fields, errors and examples; [OpenAPI](docs/openapi/ocr.yaml) |
| [Call the API from Postman](docs/en/postman.md) | How-to | Which files to import, setup, uploading an image, form fields |
| [Documents API](docs/en/documents-api.md) | How-to | Send whole PDFs, follow and fetch; [OpenAPI](docs/openapi/documents.yaml) |
| [De-identification API](docs/en/redact-api.md) | Reference | Erase personal data from images and PDFs: fields, kinds, results and limits |
| [De-identification specification](docs/en/redact-spec.md) | Explanation | The scope, requirements, threat model, design trade-offs and verification of `redact` |
| [OCR specification](docs/en/ocr-spec.md) | Explanation | What OCR must do, what its API design follows, the trade-offs against mainstream services and what is missing |
| [Common document format](docs/en/document-format.md) | Explanation | `document.v1`, the structured answer of OCR, whole documents and de-identification |
| [Configuration](docs/en/configuration.md) | Reference | Settings, scripts, secrets and file locations |
| [Choosing an OCR model](docs/en/ocr-models.md) | Explanation | Decide which OCR engine to use and know its limits |
| [OCR evaluation](docs/en/ocr-evaluation.md) | Reference | Error rates by layout |

## 📄 License

The code is released under the [MIT License](LICENSE). Models keep their own terms: PP-OCRv6, SikaDeer-OCR, SikaDeer-Flash-OCR, PaddleOCR-VL and Uzhi-OCR are Apache 2.0, and using the SikaDeer weights is also subject to the [OpenFormosa acceptable use policy](https://openformosa.com/acceptable-use/).

Built on [LiteLLM](https://github.com/BerriAI/litellm), [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr), [PaddleOCR-VL](https://huggingface.co/mlx-community/PaddleOCR-VL-1.8-bf16), [Uzhi-OCR](https://huggingface.co/Uzhi-AI/Uzhi-OCR-Luma-3.1) and Apple's Vision framework.
