# Server deployment

**English** · [繁體中文](../zh-TW/deploy-server.md)

Take an Apple Silicon Mac from a fresh install to serving requests. You need an administrator account, a network and a Hugging Face account (skip step 6 if you only use `apple-vision`). See [Architecture](architecture.md) for how the parts fit, and [Troubleshooting](troubleshooting.md) when something fails.

Commands run in zsh, the macOS default. Everything except steps 1 and 2 works over SSH.

## 1. System settings

In System Settings → General → Sharing, turn on **Remote Login** (SSH) and **Screen Sharing**.

Keep the machine awake and power it on after an outage (`autorestart` exists on desktop models only):

```bash
sudo pmset -a sleep 0 disksleep 0 womp 1
```

```bash
sudo pmset -a autorestart 1
```

Check with `pmset -g custom` that `sleep` is 0.

## 2. Decide how to recover after a reboot

The services start only after the account **logs in to the desktop**. Choose one:

| Setup | After a reboot | Price |
| :--- | :--- | :--- |
| FileVault on (default) | Someone unlocks and logs in | After an outage the service waits for a person |
| FileVault off, automatic login on | Recovers on its own | Anyone who can reach the machine boots into a logged-in account with access to the database and Keychain |

Keeping FileVault on is recommended. From macOS 26, a Mac with Remote Login enabled can be unlocked over SSH with a password after a reboot (`man apple_ssh_and_filevault`). The services still wait for the account to log in; use Screen Sharing for that.

For automatic login: System Settings → Users & Groups → Automatic login.

## 3. Unlock the Keychain over SSH

The login Keychain is locked in an SSH session. Unlock it before installing, updating or backing up:

```bash
security unlock-keychain
```

## 4. Install the tools

Install [Homebrew](https://brew.sh/), then the dependencies, and start PostgreSQL:

```bash
brew install uv postgresql@18 node
```

```bash
brew services start postgresql@18
```

Homebrew's PostgreSQL accepts local connections without a password (`trust`). On a shared machine switch to `scram-sha-256`; the superuser then needs a password too.

## 5. Get the code and build

```bash
git clone https://github.com/elihu0211/macos-ocr-gateway.git ~/macos-ocr-gateway
```

Do not put it in `~/Documents`, `~/Desktop` or `~/Downloads`; launchd services cannot read those.

```bash
cd ~/macos-ocr-gateway && scripts/setup.sh
```

It installs from the lockfiles, creates four Keychain items and the `litellm` database, and ends with `完成。` (done). It is safe to run again; existing keys and data are kept.

**Save the salt key in your password manager now.** Without it, model credentials stored in the database cannot be decrypted:

```bash
security find-generic-password -a "$USER" -s LITELLM_SALT_KEY -w
```

## 6. Download the SikaDeer-OCR weights

Request access on the [model page](https://huggingface.co/OpenFormosa/sikadeer-ocr), create a fine-grained token with only "Read contents of gated repos you can access", and store it in the Keychain (paste, then press Enter; nothing is shown):

```bash
read -rs "KEY?HF_TOKEN: " && echo && printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

About 2.5 GB. Keep `--revision` pinned: `barbet/` in the weights repository contains Python code that runs on load.

```bash
cd ~/macos-ocr-gateway && HF_TOKEN="$(security find-generic-password -a "$USER" -s HF_TOKEN -w)" uv run hf download OpenFormosa/sikadeer-ocr --revision e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012 --local-dir models/sikadeer-ocr
```

```bash
cd ~/macos-ocr-gateway/models/sikadeer-ocr && shasum -a 256 -c SHA256SUMS
```

Every line should say `OK`. If another machine already has the weights, just copy `models/sikadeer-ocr`.

## 7. Install the services

With the account logged in to the desktop:

```bash
cd ~/macos-ocr-gateway && scripts/service.sh install
```

The first start loads the models. Wait a minute or two, then:

```bash
cd ~/macos-ocr-gateway && scripts/service.sh status
```

`worker` and `gateway` should be `running` and `readiness` should say `healthy`; `backup` not running is normal.

```bash
curl -s http://127.0.0.1:8001/health
```

`workers` is the number of model processes; 3 on a 48 GB machine.

```bash
grep "SikaDeer-OCR loaded" ~/Library/Logs/macos-ocr-gateway/worker.log
```

One line per model process, each ending in `on mps`.

## 8. Issue keys

From your own computer, open an SSH tunnel and browse to <http://127.0.0.1:4000/ui>:

```bash
ssh -L 4000:127.0.0.1:4000 user@server
```

The user is `admin`; read the password on the server:

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

Under **Virtual Keys**, create one key per caller with its models, budget and expiry. Then [switch to a personal admin account](operations.md#switch-to-a-personal-admin-account).

## 9. Send a test image

Put an image named `sample.png` on the server:

```bash
cd ~/macos-ocr-gateway && read -rs "OCR_API_KEY?Virtual key: " && export OCR_API_KEY && echo
```

```bash
uv run --group client python client.py hybrid-ocr sample.png
```

## 10. Open it to the LAN (if needed)

The gateway listens on localhost only. To let the LAN call it directly:

```bash
mkdir -p "$HOME/Library/Application Support/macos-ocr-gateway" && echo 'GATEWAY_HOST=0.0.0.0' >> "$HOME/Library/Application Support/macos-ocr-gateway/settings.env"
```

```bash
cd ~/macos-ocr-gateway && scripts/service.sh restart
```

Keys, passwords and images then cross the LAN as plain HTTP. Use it only on a network you trust, and never expose it to the internet. Callers use `http://server-address:4000/v1` as `base_url`.

## 11. Acceptance

| Check | Passes when |
| :--- | :--- |
| Reboot and recover as chosen in step 2 | `scripts/service.sh status` shows both services `running` |
| `scripts/backup.sh` | It prints the backup file path |
| Run all three models on your real documents | The error rate is acceptable (the [evaluation](evaluation.md) numbers do not represent your documents) |
| [Load test](operations.md#tune-concurrency) | You have settled on `OCR_WORKERS` |
