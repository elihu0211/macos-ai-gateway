# Server deployment

**English** · [繁體中文](../zh-TW/deploy-server.md)

Take an Apple Silicon Mac from a fresh install to serving requests. You need an administrator account, a network, a Hugging Face account (skip step 6 if you only use `apple-vision` and `pp-ocr`) and, to be safe, 10 GB of free disk or more (about 3 GB of weights, plus the Python environments and database backups). See [Architecture](architecture.md) for how the parts fit and [how much memory they take](architecture.md#memory-size-for-the-peak), and [Troubleshooting](troubleshooting.md) when something fails.

Commands run in zsh, the macOS default. Everything except steps 1 and 2 works over SSH.

## 1. System settings

In System Settings → General → Sharing, turn on **Remote Login** (SSH) and **Screen Sharing**.

Under General → Software Update → Automatic updates, turn off **Install macOS updates**: an unattended restart leaves the services waiting for a login. Update in a maintenance window instead.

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

Homebrew's PostgreSQL accepts local connections without a password (`trust`). On a machine others can log in to, require passwords: set one for yourself, store it in `~/.pgpass`, then change `trust` to `scram-sha-256` in `pg_hba.conf`. `setup.sh` reads `~/.pgpass`. `healthcheck.sh` tries to connect without a password and warns when it can.

```bash
export PATH="/opt/homebrew/opt/postgresql@18/bin:$PATH"
```

```bash
psql -d postgres -c '\password'
```

```bash
read -rs "PW?Same password again: " && echo && printf '*:*:*:%s:%s\n' "$USER" "$PW" >> ~/.pgpass && chmod 600 ~/.pgpass; unset PW
```

```bash
sed -i '' -E 's/trust$/scram-sha-256/' /opt/homebrew/var/postgresql@18/pg_hba.conf && brew services restart postgresql@18
```

## 5. Get the code and build

```bash
git clone https://github.com/elihu0211/macos-ai-gateway.git ~/macos-ai-gateway
```

Do not put it in `~/Documents`, `~/Desktop` or `~/Downloads`; launchd services cannot read those.

```bash
cd ~/macos-ai-gateway && scripts/setup.sh
```

It installs from the lockfiles, creates four Keychain items and the `litellm` database, and ends with `Done.` It is safe to run again; existing keys and data are kept.

**Save the salt key in your password manager now.** Without it, credentials stored in the database cannot be decrypted:

```bash
security find-generic-password -a "$USER" -s LITELLM_SALT_KEY -w
```

## 6. Download the SikaDeer weights

`setup.sh` already fetched PP-OCRv6 in step 5. Both SikaDeer models need you to accept their terms on the model page (approved automatically): [sikadeer-flash-ocr](https://huggingface.co/OpenFormosa/sikadeer-flash-ocr) (required by `hybrid-ocr`) and [sikadeer-ocr](https://huggingface.co/OpenFormosa/sikadeer-ocr) (third reading of disputed lines, `sikadeer-ocr` and structured tasks). Create a fine-grained token with only "Read contents of gated repos you can access" and store it in the Keychain (paste, then press Enter; nothing is shown):

```bash
read -rs "KEY?HF_TOKEN: " && echo && printf 'add-generic-password -a "%s" -s HF_TOKEN -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

The script downloads Flash (about 130 MB) and checks its hash:

```bash
cd ~/macos-ai-gateway && services/ocr/fetch.sh
```

The full model is about 2.5 GB. Keep the pinned `--revision`: `barbet/` in the weights repository is Python code that runs on load.

```bash
cd ~/macos-ai-gateway && HF_TOKEN="$(security find-generic-password -a "$USER" -s HF_TOKEN -w)" uv run --project services/ocr hf download OpenFormosa/sikadeer-ocr --revision e6c04dcb17a9a38ddc8fbdcb53152b5087dc5012 --local-dir models/sikadeer-ocr
```

```bash
cd ~/macos-ai-gateway/models/sikadeer-ocr && shasum -a 256 -c SHA256SUMS
```

Every line should say `OK`. If another machine already has the weights, just copy `models/sikadeer-ocr`.

## 7. Install the services

With the account logged in to the desktop:

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

The first start loads the models. This waits until everything answers, runs one real recognition per engine and prints `healthy`:

```bash
cd ~/macos-ai-gateway && scripts/healthcheck.sh
```

Then look at the jobs:

```bash
cd ~/macos-ai-gateway && scripts/service.sh status
```

`ocr`, `redact` and `gateway` should be `running`, the health of both `ocr` and `redact` should show `"status":"ok"`, the OCR's `fast`, `dual` and `full` should all be `ready`, and readiness `healthy`; `backup` not running is normal. `full` as `absent` means the full weights are missing: `hybrid-ocr` still works and only marks disputed lines.

```bash
grep "SikaDeer-OCR loaded" ~/Library/Logs/macos-ai-gateway/ocr.log
```

One line from the `full` process, ending in `on mps` (`on cpu` when `full.device` is `cpu` or there is no Apple GPU).

## 8. Issue keys

From your own computer, open an SSH tunnel and browse to <http://127.0.0.1:4000/ui>:

```bash
ssh -L 4000:127.0.0.1:4000 user@server
```

The user is `admin`; read the password on the server:

```bash
security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
```

Under **Virtual Keys**, create one key per caller with its models, budget, rate limit and expiry. A key without limits gets [the defaults](configuration.md#gateway-and-access): 16 requests at a time, 600 a minute. Then [switch to a personal admin account](operations.md#switch-to-a-personal-admin-account).

## 9. Try the four kinds of call

Make one more key for this test. It can use every model and the [documents API](documents-api.md). An alias can be used once, so delete the old key in the Admin UI before running this again:

```bash
cd ~/macos-ai-gateway && OCR_API_KEY="$(scripts/documents-key.sh new acceptance)" && export OCR_API_KEY
```

Read one image; the text on the sample is printed:

```bash
cd ~/macos-ai-gateway && uv run --project services/ocr --group client python services/ocr/client.py hybrid-ocr samples/hello.png
```

Upload the same image to `/v1/ocr`; JSON is printed, with the text in `pages[0].text`:

```bash
cd ~/macos-ai-gateway && curl -s http://127.0.0.1:4000/v1/ocr -H "Authorization: Bearer $OCR_API_KEY" -F model=hybrid-ocr -F file=@samples/hello.png
```

Send the same image through the documents API (upload, wait, delete); the result is printed:

```bash
cd ~/macos-ai-gateway && python3 services/ocr/examples/documents.py samples/hello.png
```

De-identify it: one line of JSON is printed and `/tmp/redacted.png` is written. The sample has no personal data, so `found` is empty:

```bash
cd ~/macos-ai-gateway && python3 services/redact/examples/redact.py samples/hello.png /tmp/redacted.png
```

Without the SikaDeer weights, give `client.py` and `curl` the model `pp-ocr` and add `--model pp-ocr` to `documents.py`. When you are done, delete `acceptance` under **Virtual Keys** in the Admin UI.

## 10. Let other machines in

The gateway listens on loopback only. Skip this step if every caller runs on the server. Otherwise put TLS in front of it:

| | Caddy (bundled) | Cloudflare Tunnel |
| :--- | :--- | :--- |
| Reach | LAN or VPN | Internet, no open ports |
| Certificate | Caddy's own authority; the calling program is given its root | Public, nothing to install |
| Path of the data | Stays on your network | Passes through Cloudflare and is decrypted there |
| Limits | Your own (32 MB) | 100 MB upload on Free and Pro, 125 s to answer ([Cloudflare](https://developers.cloudflare.com/fundamentals/reference/connection-limits/), checked 2026-12) |

One of the two is enough: with Cloudflare Tunnel you do not need Caddy.

### Caddy, for a LAN

```bash
brew install caddy
```

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo "PROXY_HOSTNAME=$(scutil --get LocalHostName).local" >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

Check from the server:

```bash
curl --cacert "$HOME/Library/Application Support/Caddy/pki/authorities/local/root.crt" "https://$(scutil --get LocalHostName).local/health/readiness"
```

#### Hand out the root certificate

Callers use `https://<name>.local/v1` and recognise this server by Caddy's root certificate. The root is no secret, but nobody may swap it on the way, so the file and its fingerprint travel by **different channels**:

1. Read the fingerprint on the server:

```bash
cd ~/macos-ai-gateway && scripts/ca-fingerprint.sh
```

2. Give `~/Library/Application Support/Caddy/pki/authorities/local/root.crt` to the caller in any way you like. `root.key` in the same folder is the private key: never hand it out.
3. Give the fingerprint separately: in the contract or handover document, in person, or read out over a phone number you already knew. In the same e-mail as the file it proves nothing, because whoever can swap the file can swap the fingerprint.
4. The caller computes it from the file received, and uses the file only if everything after the equals sign is identical:

```bash
openssl x509 -in root.crt -noout -fingerprint -sha256
```

5. Give the file to the **program**, not to the system's trust store: `ca_file="root.crt"` in the [Python client](../../clients/python/README.md), `--ca-file root.crt` with the examples `documents.py` and `redact.py`, `SSL_CERT_FILE=root.crt` for the OpenAI SDK.

A program that trusts only this root cannot be fooled by a corporate firewall that inspects TLS: the connection fails and nothing leaks. Ask their IT to exclude this host from decryption. In the system's trust store that protection is gone, because the company's own root is there too; and whoever obtains `root.key` could pose as any website to that computer.

The `curl` that ships with macOS accepts certificates the system trusts even with `--cacert` (checked 2026-12), so the `curl` above shows that the server answers, not that nobody inspects the connection.

The root is valid for 10 years, so it is compared once. The server certificate lasts 12 hours and gets a new key at every renewal: do not compare that one.

#### Client certificates (mTLS, optional)

By default any computer that has a key can call. With this on, the proxy answers only computers that show a certificate you signed; without one, or with somebody else's, no request is read.

1. The caller makes a private key and a request on their own computer and gives you `client.csr` only. The key does not travel:

```bash
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -pkeyopt ec_param_enc:named_curve -nodes -subj "/CN=alice-laptop" -keyout client.key -out client.csr && chmod 600 client.key
```

Do not leave out `ec_param_enc:named_curve`: what the `openssl` of macOS makes without it, the proxy refuses.

2. Sign it on the server, valid for 365 days unless a second argument says otherwise:

```bash
cd ~/macos-ai-gateway && scripts/client-cert.sh sign client.csr > client.pem
```

The first run makes the authority that signs, `client-ca/` next to `settings.env`, and prints the line to add to the settings. Give `client.pem` back to the caller.

3. Turn it on **once every caller has a certificate**: add the printed `PROXY_CLIENT_CA="…"` to `settings.env` and restart. From then on a caller without one cannot connect.

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

4. Callers show the certificate: the Python client takes `client_cert="client.pem", client_key="client.key"`, the examples `documents.py` and `redact.py` take `--client-cert client.pem --client-key client.key`, and `curl` takes `--cert client.pem --key client.key`. The OpenAI SDK takes the same through its HTTP client (as in the [README of openai-python](https://github.com/openai/openai-python#mutual-tls), read 2026-12, not tried here):

```python
context = ssl.create_default_context(cafile="root.crt")
context.load_cert_chain("client.pem", "client.key")
client = OpenAI(base_url="https://<name>.local/v1", api_key=key,
                http_client=DefaultHttpx2Client(verify=context, follow_redirects=False))
```

Limits:

- **Only what goes through Caddy is protected.** A Cloudflare Tunnel, and this machine itself (an SSH tunnel included), reach the gateway without it.
- **A certificate is not bound to a key.** Whoever steals a key and has any valid certificate can call.
- **Caddy checks no revocation list.** When a computer is lost, block that person's virtual key. To make certificates themselves invalid, delete `client-ca/`, make it again and sign everyone anew.
- `client-ca/ca.key` can sign any certificate; do not copy it anywhere. Sign a new one before a certificate runs out.
- A browser needs a certificate too for an Admin UI that Caddy opens to `PROXY_ADMIN_RANGES`; or use an SSH tunnel.

#### Limits and open paths

Document uploads have their own size limit (51 MB). A key needs extra access for the [Documents API](documents-api.md).

Only the calling and health paths are open to everyone. The Admin UI and management routes answer 403 unless the source is in `PROXY_ADMIN_RANGES`; keep using the SSH tunnel, or add your computer's address.

### Cloudflare Tunnel, for the internet

Create the tunnel and its DNS name as in [Cloudflare's guide](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/), then copy `deploy/cloudflared.example.yml`, set your hostname, and run `cloudflared` with it. The example publishes only the calling paths, so the Admin UI stays off the internet. Tell the gateway there is a proxy on this machine:

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo 'TRUST_LOCAL_PROXY=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

Do not set LiteLLM's `PROXY_BASE_URL` in `settings.env`: with it, signing in to the Admin UI over an SSH tunnel sends you to the public address.

Callers use `https://your-hostname/v1`. Give every caller its own key with a rate limit: the endpoint is now reachable by anyone.

Cloudflare opens the TLS connection and can see files, keys and results. Documents that no third party may see go over a VPN to Caddy instead, where TLS ends on this Mac.

## 11. Acceptance

| Check | Passes when |
| :--- | :--- |
| Reboot and recover as chosen in step 2 | `scripts/service.sh status` shows every service `running` |
| The four calls of step 9 | All three readings print text, and de-identification writes an image |
| `scripts/backup.sh` | It prints the backup file path |
| Run the models on your real documents | The error rate is acceptable (the [evaluation](ocr-evaluation.md) numbers do not represent your documents) |
| A call from another machine, if step 10 applies | It succeeds over `https://`, and `/ui` is refused |
| [Load test](operations.md#tune-concurrency) | You have settled on the process counts |
