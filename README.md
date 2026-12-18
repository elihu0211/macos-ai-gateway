<p align="center">
  <img src="docs/assets/banner.en.svg" alt="macos-ocr-gateway: local OCR for Traditional Chinese on Apple Silicon" width="100%">
</p>

<h1 align="center">macos-ocr-gateway</h1>

<p align="center">
  <b>English</b> · <a href="README.zh-TW.md">繁體中文</a>
</p>

<p align="center">
  A self-hosted OCR service for Traditional Chinese documents.<br>
  Images stay on your Mac, and your applications call it with any OpenAI SDK.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue" alt="MIT license"></a>
  <img src="https://img.shields.io/badge/platform-macOS%20(Apple%20Silicon)-lightgrey" alt="macOS on Apple Silicon">
  <img src="https://img.shields.io/badge/python-3.13-3776ab" alt="Python 3.13">
  <img src="https://img.shields.io/badge/API-OpenAI%20compatible-412991" alt="OpenAI-compatible API">
  <img src="https://img.shields.io/badge/containers-none-success" alt="No containers">
</p>

<p align="center">
  <a href="#-quick-start">Quick start</a> ·
  <a href="#%EF%B8%8F-architecture">Architecture</a> ·
  <a href="#-documentation">Documentation</a> ·
  <a href="docs/en/api.md">API</a>
</p>

## ✨ Features

<table>
  <tr>
    <td width="33%" valign="top"><b>🔒 Stays local</b><br>Images and recognized text never leave the machine, and are never logged.</td>
    <td width="33%" valign="top"><b>🔌 OpenAI-compatible</b><br>Standard Chat Completions. Pick the engine with the <code>model</code> field.</td>
    <td width="33%" valign="top"><b>✍️ Handwriting</b><br>Traditional Chinese handwriting through SikaDeer-OCR, whole image or line by line.</td>
  </tr>
  <tr>
    <td valign="top"><b>🔑 Admin UI</b><br>Virtual keys, budgets and usage logs from LiteLLM, backed by PostgreSQL.</td>
    <td valign="top"><b>⚙️ Native macOS</b><br>Homebrew, launchd and Keychain. Metal and Apple Vision, no containers.</td>
    <td valign="top"><b>🔁 Safe updates</b><br>One script backs up, applies, health checks and rolls back.</td>
  </tr>
</table>

## 🏗️ Architecture

<img src="docs/assets/architecture.en.png" alt="Clients call the LiteLLM gateway on port 4000, which forwards to a local worker that routes to Apple Vision or SikaDeer-OCR processes" width="100%">

## 👀 Demo

<table>
  <tr><th>Input</th><th>Output of <code>apple-vision</code></th></tr>
  <tr>
    <td width="60%"><img src="samples/hello.png" alt="Sample image with two lines of Traditional Chinese" width="100%"></td>
    <td><pre>台北市信義區清運紀錄
重量230公斤 覆核完成</pre></td>
  </tr>
</table>

The built-in Admin UI manages keys for every caller:

<img src="docs/assets/admin-ui.jpg" alt="Virtual Keys page of the Admin UI with three keys" width="100%">

## 🧠 Models

| `model` | How it works | Best for | Needs |
| :--- | :--- | :--- | :--- |
| `apple-vision` | Vision returns the lines | Printed pages, screenshots | Nothing to download |
| `sikadeer-ocr` | Whole image to SikaDeer-OCR | Handwritten notes, vertical text | 2.5 GB weights, 8 GB+ memory |
| `hybrid-ocr` | Vision finds lines, SikaDeer-OCR reads each | Filled forms, dense pages | Same as above |

No model wins on every layout; see [Choosing a model](docs/en/models.md) and the [evaluation](docs/en/evaluation.md).

## 🚀 Quick start

On an Apple Silicon Mac with [Homebrew](https://brew.sh/):

```bash
brew install uv postgresql@18 node && brew services start postgresql@18
```

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

```bash
cd ~/macos-ocr-gateway && scripts/service.sh install
```

Then sign in at <http://127.0.0.1:4000/ui>. [Getting started](docs/en/getting-started.md) walks through your first request, and [Server deployment](docs/en/deploy-server.md) covers a production machine and the SikaDeer-OCR weights.

## 📚 Documentation

| Document | Type | Read it to |
| :--- | :--- | :--- |
| [Getting started](docs/en/getting-started.md) | Tutorial | Run your first recognition |
| [Architecture](docs/en/architecture.md) | Explanation | Understand the parts, flows and design choices |
| [Choosing a model](docs/en/models.md) | Explanation | Decide which engine to use and know its limits |
| [Server deployment](docs/en/deploy-server.md) | How-to | Take a Mac from empty to serving |
| [Operations](docs/en/operations.md) | How-to | Update, back up, restore, manage accounts |
| [Troubleshooting](docs/en/troubleshooting.md) | How-to | Fix what you see |
| [Development](docs/en/development.md) | How-to | Change, test, upgrade and ship |
| [API](docs/en/api.md) | Reference | Endpoints, fields, errors and examples |
| [Configuration](docs/en/configuration.md) | Reference | Settings, scripts, secrets and file locations |
| [Evaluation](docs/en/evaluation.md) | Reference | Error rates by layout |

## 📄 License

The code is released under the [MIT License](LICENSE). SikaDeer-OCR and its weights are Apache 2.0, and using the weights is also subject to the [OpenFormosa acceptable use policy](https://openformosa.com/acceptable-use/).

Built on [SikaDeer-OCR](https://github.com/OpenFormosa/sikadeer-ocr), [LiteLLM](https://github.com/BerriAI/litellm) and Apple's Vision framework.
