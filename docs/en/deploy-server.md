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

The gateway listens on loopback only. Skip this step if every caller runs on the server. Other machines come in by one of two ways. In both this Mac connects outwards, so no inbound port is opened, and you can use both at once:

- **The caller is a cluster or server of your own: use [WireGuard](#use-wireguard-instead).** The content passes no third party.
- **The caller cannot run a VPN, or you need a public address: use Cloudflare Tunnel**, with the steps below.

| | Cloudflare Tunnel (checked 2026-12) | WireGuard |
| :--- | :--- | :--- |
| What the caller needs | Nothing to install | WireGuard, with a UDP port that this Mac can reach |
| Path of the data | Passes through Cloudflare and is decrypted there | Encrypted from end to end of the VPN; nobody on the way can open it |
| Who can connect | Anyone, to the calling paths only | Only peers whose public key you have; they reach the whole gateway, `/ui` included |
| Address and certificate | `https://` with a public certificate, which [covers the domain and one level below it](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/) only: do not use a name such as `api.ai.example.com` | `http://` and the VPN address, no certificate |
| Limits | [100 MB upload](https://developers.cloudflare.com/cache/concepts/default-cache-behavior/) on Free and Pro; [125 seconds to answer](https://developers.cloudflare.com/fundamentals/reference/connection-limits/), then 524 | None of its own |
| Firewall of this Mac | Only [outbound port 7844](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/configure-tunnels/tunnel-with-firewall/): UDP for QUIC, TCP when that is blocked | Outbound UDP to the peer's port |

**Documents that no third party may see do not belong in Cloudflare Tunnel.** Use WireGuard, process them on the server, or call `http://127.0.0.1:4000` through the SSH tunnel of step 8: the content is then opened only on this Mac.

Cloudflare Tunnel needs a [domain whose DNS Cloudflare manages](https://developers.cloudflare.com/fundamentals/manage-domains/add-site/); the examples use `ai.example.com`.

### Create the tunnel

Run these on the server. `login` prints a URL: open it in the browser of your own computer, pick the domain and authorize:

```bash
brew install cloudflared
```

```bash
cloudflared tunnel login
```

```bash
cloudflared tunnel create macos-ai-gateway
```

```bash
cloudflared tunnel route dns macos-ai-gateway ai.example.com
```

### Publish only the calling paths

```bash
cp ~/macos-ai-gateway/deploy/cloudflared.example.yml ~/.cloudflared/config.yml && chmod 600 ~/.cloudflared/config.yml
```

In `~/.cloudflared/config.yml` fill in the UUID that `create` printed (twice), your user name and the hostname. Then check that the rules are valid and that the Admin UI maps to `http_status:404`:

```bash
cloudflared tunnel ingress validate
```

```bash
cloudflared tunnel ingress rule https://ai.example.com/ui
```

Tell the gateway there is a proxy on this machine, so that it takes the caller's address from it:

```bash
mkdir -p "$HOME/Library/Application Support/macos-ai-gateway" && echo 'TRUST_LOCAL_PROXY=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && scripts/service.sh restart
```

Do not set LiteLLM's `PROXY_BASE_URL` in `settings.env`: with it, signing in to the Admin UI over an SSH tunnel sends you to the public address.

### Run it as a service

```bash
cloudflared service install
```

Leave out `sudo`: with it, `cloudflared` reads `/etc/cloudflared` instead. Without it the service starts at login, like the gateway.

`cloudflared` 2026.12.2 does not write `tunnel run` into the service definition; the service then restarts for ever and logs ``use `cloudflared tunnel run` to start tunnel`` (checked 2026-12). Add the two arguments, once, and load it again:

```bash
plist=~/Library/LaunchAgents/com.cloudflare.cloudflared.plist; plutil -insert ProgramArguments -string tunnel -append "$plist" && plutil -insert ProgramArguments -string run -append "$plist"
```

```bash
launchctl bootout gui/$(id -u)/com.cloudflare.cloudflared; sleep 2; launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.cloudflare.cloudflared.plist
```

The log is `~/Library/Logs/com.cloudflare.cloudflared.err.log`; four lines with `Registered tunnel connection` mean it is connected. After a change to `config.yml`, restart it with `launchctl kickstart -k gui/$(id -u)/com.cloudflare.cloudflared`.

`~/.cloudflared/` holds two credentials ([what each permits](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/local-management/tunnel-permissions/)):

| File | What it can do | What to do with it |
| :--- | :--- | :--- |
| `cert.pem` | Manage **every** tunnel of the account, for at least 10 years | Not needed to run the tunnel: delete it when you are done, and `login` again to manage tunnels. If it leaks, delete the Cloudflare Tunnel API Token under **My Profile → API Tokens** at Cloudflare |
| `<UUID>.json` | Run this one tunnel, nothing else | Keep it on the server; do not hand it out |

### Settings at Cloudflare

Set these on the domain. The first two affect this hostname only:

| Setting | How | Why |
| :--- | :--- | :--- |
| HTTP to HTTPS | **Rules → Create rule → Redirect Rule**, wildcard pattern `http://ai.example.com/*` → `https://ai.example.com/${1}`, 301, preserve the query string ([Cloudflare's example](https://developers.cloudflare.com/rules/url-forwarding/examples/redirect-admin-https/)) | `http://` works too by default. A redirect does not protect the first request: its key has already travelled in plain text and has to be replaced |
| Browser Integrity Check off | **Rules → Create rule → Configuration Rule**, condition `http.host eq "ai.example.com"`, turn **Browser Integrity Check** off ([documentation](https://developers.cloudflare.com/waf/tools/browser-integrity-check/)) | It is on by default and refuses the default User-Agent of Python's `urllib` with 403 `error code: 1010` |
| No Bot Fight Mode | Leave it off | It may stop API calls, and [no rule can exempt them](https://developers.cloudflare.com/bots/get-started/bot-fight-mode/) |
| Minimum TLS version | **SSL/TLS → Edge Certificates → Minimum TLS Version**, 1.2 | The default is 1.0; Cloudflare [recommends 1.2](https://developers.cloudflare.com/ssl/reference/protocols/) for internal business applications. **This changes the whole domain**; a single hostname needs the paid Advanced Certificate Manager |

### Check

From another computer. The answers have to be 401 and 404:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/v1/models
```

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://ai.example.com/ui
```

Callers use `https://ai.example.com/v1`. Anyone can reach this address, so give every caller its own key with a rate limit. To admit only certain machines, Cloudflare can ask for an [Access service token](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/) or a [client certificate](https://developers.cloudflare.com/ssl/client-certificates/) (not tried with this project).

### Use WireGuard instead

This Mac runs [wireproxy](https://github.com/windtf/wireproxy) (ISC licence), which connects out to every peer and passes what a peer sends to TCP 4000 of the VPN address on to the gateway. It runs in user space: no network interface and no administrator rights, and the gateway still listens on `127.0.0.1` only.

First exchange these values with whoever runs the peer. Each private key stays on the machine that made it and is never exchanged:

| You give | You get |
| :--- | :--- |
| The public key of this Mac | The public key of the peer |
| The VPN address of this Mac | The VPN address of the peer |
| | The public address and UDP port of the peer's WireGuard |

For the VPN addresses choose private ones that no network on either side uses, one for each end; `192.0.2.1` below is reserved for documentation. The peer's firewall has to let that UDP port in, and the network of this Mac has to let UDP out.

#### Install

`wireguard-tools` is only for making the key:

```bash
brew install wireguard-tools
```

wireproxy is not in Homebrew. Take the official release and compare its hash, which has to print `OK`:

```bash
curl -fL -o /tmp/wireproxy.tar.gz https://github.com/windtf/wireproxy/releases/download/v1.1.3/wireproxy_darwin_arm64.tar.gz
```

```bash
echo '28d34342c48c309b628d9c06ab4efc05b82fba49821f360605c02139c02547a5  /tmp/wireproxy.tar.gz' | shasum -a 256 -c && mkdir -p ~/.local/bin && tar -xzf /tmp/wireproxy.tar.gz -C ~/.local/bin wireproxy && rm /tmp/wireproxy.tar.gz
```

#### Make the key

The private key goes straight into the Keychain, neither shown nor written to a file ([unlock it](#3-unlock-the-keychain-over-ssh) first over SSH). If there is one already this fails and leaves it alone:

```bash
printf 'add-generic-password -a "%s" -s WIREGUARD_PRIVATE_KEY -w "%s"\n' "$USER" "$(wg genkey)" | security -i
```

Print the public key and give it to the peer:

```bash
security find-generic-password -a "$USER" -s WIREGUARD_PRIVATE_KEY -w | wg pubkey
```

#### Fill in the configuration

```bash
conf="$HOME/Library/Application Support/macos-ai-gateway/wireproxy.conf"; mkdir -p "$(dirname "$conf")" && cp ~/macos-ai-gateway/deploy/wireproxy.example.conf "$conf" && chmod 600 "$conf"
```

In `wireproxy.conf` fill in both VPN addresses and the peer's public key, public address and port, with one `[Peer]` section for each peer. Leave the `PrivateKey` line as it is. Then check that the file is valid; it has to print `Config OK`:

```bash
cd ~/macos-ai-gateway && scripts/wireguard.sh --check
```

#### Run WireGuard as a service

```bash
echo 'WIREGUARD=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

`install` restarts every service, and nothing can be read until the models are loaded:

```bash
cd ~/macos-ai-gateway && scripts/service.sh install
```

#### Check WireGuard

`wireguard` has to be `running` in `scripts/service.sh status`. That only says the program runs; once the two ends have met, the log has this line:

```bash
grep "Received handshake response" ~/Library/Logs/macos-ai-gateway/wireguard.log | tail -3
```

Then call the VPN address of this Mac from the peer. Without a key the answer has to be 401:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://192.0.2.1:4000/v1/models
```

Callers use `http://<VPN address of this Mac>:4000/v1`. That there is no `https://` is as it should be: WireGuard encrypts everything between the two ends. The way from the calling program to the peer's WireGuard is for the peer to protect.

#### Check that it recovers by itself

Do this before callers depend on it. Nobody may have to step in; try the `curl` above from the peer each time:

| Do | Passes when |
| :--- | :--- |
| End the program: `pkill -x wireproxy` | It answers again within a minute |
| Take this Mac off the network for ten minutes, then connect it again | It answers within 7 minutes of that |
| Restart this Mac and log in | It answers within 7 minutes of the gateway being up |
| Have the peer set up its WireGuard anew, with the same keys | It answers within 7 minutes of that |
| With several peers, have one stop | The others keep getting answers |
| Leave it alone for 24 hours | The command below prints nothing from that time |

```bash
grep "starting again" ~/Library/Logs/macos-ai-gateway/wireguard.log
```

#### What to know when using it

- **A peer reaches the whole gateway, `/ui` and the management API included**, with only the login and the keys in between. Restrict on the peer's side who may connect to port 4000, and hand out virtual keys only. No other port can be reached.
- **The gateway sees `127.0.0.1` as the address of every call.** Tell callers apart in the usage records by their keys. When somebody keeps failing to sign in at `/ui`, administrators who come through the SSH tunnel are blocked for a while too. With `TRUST_LOCAL_PROXY=true` it is the other way round, and a peer can claim any address: do not set it unless you use Cloudflare Tunnel.
- **While the gateway is down, a call waits until the caller's own timeout** instead of failing at once: wireproxy 1.1.3 does not close the connection when it cannot reach the gateway, which is [fixed but not released](https://github.com/windtf/wireproxy/pull/223) (checked 2026-12). On an install or a restart `wireguard` starts only after the gateway, so this mostly happens when the gateway itself crashes. Callers need a timeout.
- **It starts again by itself when the tunnel is dead**: when no peer has answered for 5 minutes, or when one that no longer answers has a host name in `Endpoint` that now leads to another address. That takes the tunnels of all peers down for some seconds and breaks the calls under way, so callers should retry. One peer that is merely off is no reason, and leaves the others alone.

After a change to `wireproxy.conf`, such as one more peer, or to the key, restart this job alone:

```bash
launchctl kickstart -k gui/$(id -u)/local.macos-ai-gateway.wireguard
```

To change the key, delete the Keychain item (the first command below), make a new one, give the new public key to the peer, and then restart.

#### Remove WireGuard

Delete `WIREGUARD=true` from `settings.env` and run `scripts/service.sh install` again. Then delete the key, the configuration and the program, and ask the peer to delete the public key of this Mac:

```bash
security delete-generic-password -a "$USER" -s WIREGUARD_PRIVATE_KEY
```

```bash
rm "$HOME/Library/Application Support/macos-ai-gateway/wireproxy.conf" ~/.local/bin/wireproxy && brew uninstall wireguard-tools
```

## 11. Acceptance

| Check | Passes when |
| :--- | :--- |
| Reboot and recover as chosen in step 2 | `scripts/service.sh status` shows every service `running` |
| The four calls of step 9 | All three readings print text, and de-identification writes an image |
| `scripts/backup.sh` | It prints the backup file path |
| Run the models on your real documents | The error rate is acceptable (the [evaluation](ocr-evaluation.md) numbers do not represent your documents) |
| A call from another machine, if step 10 applies | Cloudflare Tunnel: it succeeds over `https://`, and `/ui` is refused. WireGuard: it succeeds from the peer at the VPN address |
| [Load test](operations.md#tune-concurrency) | You have settled on the process counts |
