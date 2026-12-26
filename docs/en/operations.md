# Operations

**English** · [繁體中文](../zh-TW/operations.md)

For running a server set up with [Server deployment](deploy-server.md). Run commands in `~/macos-ai-gateway`; over SSH, run `security unlock-keychain` first.

## Daily checks

```bash
scripts/service.sh status
```

In a service's health, `pending` staying near `slots + queue` or a growing `rejected` means the server cannot keep up. Logs are in `~/Library/Logs/macos-ai-gateway/`.

For a one-shot snapshot or long-run soak monitoring (read-only, logs no document contents):

```bash
python3 scripts/soak.py --once
```

```bash
python3 scripts/soak.py --interval 60 --duration 3600 --fail-on-rejected
```

For release regression benchmarking against the committed M5 Max 48 GB baseline (`services/ocr/baselines/m5-max-48gb.json`):

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/regression.py --mode quick --check
```

Offline preprocessing check and 34-job mixed burst regression:

```bash
uv run --project services/ocr python services/ocr/regression.py --mode preprocess
```

```bash
OCR_API_KEY=unused OCR_BASE_URL=http://127.0.0.1:8001/v1 uv run --project services/ocr --group client python services/ocr/regression.py --mode burst --check
```

11-scenario Taiwan Traditional Chinese enterprise golden benchmark (CER, accounting Field EMR, Simplified leakage):

```bash
uv run --project services/ocr python services/ocr/comparison/golden.py --models hybrid-ocr,pp-ocr,paddleocr-vl,uzhi-ocr
```

Nothing here sends alerts. Point an uptime monitor at the public `/health/liveliness`; it does not cover the database, whose state is in `/health/readiness`, open on the server itself only. Check now and then that new backups appear.

## Update

```bash
scripts/update.sh
```

```mermaid
---
config:
  look: neo
---
flowchart LR
  subgraph check["Checks: any failure changes nothing"]
    direction TB
    S["Run update.sh"] --> D{{"Local<br/>changes?"}}
    D -->|"no"| N{{"New<br/>commits?"}}
    N -->|"yes"| C{{"CI<br/>passed?"}}
    D -->|"yes"| X["Refuse"]
    N -->|"no"| E["Stop"]
    C -->|"no"| X
  end
  subgraph apply["Apply: the service is down meanwhile"]
    direction TB
    B["List commits<br/>back up database"] --> AP["Install dependencies<br/>reinstall services"]
    AP --> H{{"Health and<br/>smoke tests?"}}
    H -->|"pass"| OK["Done"]
    H -->|"fail"| RB["Restore old version<br/>apply again"]
  end
  check -->|"CI passed"| apply
  style check fill:transparent,stroke:#64748b,stroke-width:1.5px
  style apply fill:transparent,stroke:#10b981,stroke-width:1.5px
```

Only a commit that passed the `ci` job of [CI](development.md#what-ci-does) is deployed: a version pushed a moment ago has to wait for its run, and a failed one leaves the server as it is. The question goes to GitHub's public API and needs no token. If GitHub is unreachable and you have to update, set `REQUIRE_CI=false` in `settings.env` and remove it afterwards.

By default a person runs the update: this machine holds keys and documents, so the administrator decides when new code goes live. To have it applied at night, see [Automatic updates](#automatic-updates).

The smoke test runs one real recognition per engine, so an update that starts but cannot recognize is rolled back too. Database migrations cannot be reversed. If the gateway misbehaves after going back, [restore](#restore-the-database) the backup taken just before the update.

The service is down while applying, so pick a quiet time. Only one update, `service.sh install` or `restart` runs at a time; a second one stops and says so.

## Automatic updates

Optional and off by default. Once on, the server looks at the newest version tag (named like `v1.2.3`) every day at 04:30. It deploys the tag only when all three hold, and otherwise stays as it is and records why:

- The tag has an SSH signature from a key listed in `allowed_signers` on the server. The list is not in the repository, so someone who can push cannot change it.
- It points to a commit on `main` whose CI passed there; the `ci` of a pull request only runs `lint` and is not enough. `REQUIRE_CI=false` does not count here.
- That commit descends from the running version.

Commits pushed to `main` without a tag are not deployed. The backup, the smoke tests, the rollback and the downtime are the same as with `update.sh`.

### Turn it on

1. On a development machine, make a key that only signs releases, and give it a passphrase. Whoever can use this private key can run code on the server: keep it off the server and GitHub, and do not reuse the key you push with.

```bash
ssh-keygen -t ed25519 -C "macos-ai-gateway release" -f ~/.ssh/aigw_release
```

2. On the server, add the public key (`~/.ssh/aigw_release.pub` on the development machine) to the list, one key per line:

```bash
echo 'release namespaces="git" ssh-ed25519 PUBLIC_KEY' >> "$HOME/Library/Application Support/macos-ai-gateway/allowed_signers"
```

3. Turn it on and reinstall the services, which interrupts them briefly:

```bash
echo 'AUTO_UPDATE=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh install
```

To run the same checks and deployment without waiting for the night:

```bash
scripts/update.sh --release
```

To turn it off, delete the `AUTO_UPDATE` line and run `scripts/service.sh install` again.

### Release a version

Work in the project folder on the development machine. The first time, name the signing key:

```bash
git config gpg.format ssh && git config user.signingKey ~/.ssh/aigw_release
```

Once the pull request is merged and CI passed on `main`, release and deploy at once:

```bash
scripts/release.sh v1.0.0 <user>@<server>
```

It signs a tag on the newest commit of `main`, pushes it, starts the server's `update` job over SSH and prints the result when the job ends. The signature is the approval, and the passphrase of the signing key is all it asks for: launchd runs the job in the login session, which can read the keychain. It makes no tag when CI has not passed, the version is not higher or no signing key is set. It needs the GitHub CLI (`gh`).

Without a server it only releases, and the server deploys at 04:30.

The server only looks at the tag with the highest version. Names such as `v1.0.0-rc1` or `client-v0.1.0` do not count. A `v*` tag cannot be moved or deleted once it is pushed; to correct a mistake, release the next version number.

### See the result

`last automatic update` in `scripts/service.sh status` is the result of the latest run; the whole run is in `~/Library/Logs/macos-ai-gateway/update.log`. A failure sends no notice, so look for it.

| Message | Meaning | What to do |
| :--- | :--- | :--- |
| `updated to`, `already up to date`, `no release yet` | All is well | Nothing |
| `not signed by anyone in …` | The newest tag has no trusted signature and was not deployed | Find out who pushed it; if you forgot to sign, release the next version number |
| `did not land on origin/main itself` | The tag is on a commit of a branch, for which CI did not run in full | Release the next version number from a commit of `main` |
| `CI has not passed`, `cannot read the CI result` | Not deployed; tried again the next day | Wait for CI, or fix it and release a new version |
| `rolled back to` | Applying failed and the old version is back | Read `update.log`, fix it and release a new version |
| `it failed before and is not tried again` | This tag failed once and is not retried | As above. If the machine was at fault, fix it, delete `var/release-attempt` and run `scripts/update.sh --release` |
| `git could not switch to` | git could not change the version; nothing was applied, and it is tried again the next day | Read what git says in `update.log` |
| `being applied` | It is being applied, or power or the login session ended halfway | Wait for it to end. If no update is running, see the next row |
| `was cut off, or going back failed` | The update ended halfway, or the server was still unhealthy after going back. Nothing has checked the version that runs now, and no release is deployed until you do | Finish with the commands in the message. If that version cannot be installed, first go back to the one before it, named in the message, with `git reset --keep` |

### Replace the signing key

The list is read on every run, so a change needs no restart.

- **Routine change:** add the new public key to `allowed_signers`, sign the next version with the new key, and delete the old line once that version is deployed.
- **Leaked key:** delete its line at once, then use the `Good "git" signature` lines in `update.log` to check that you signed every version that was deployed. Until the new key signs the next version, the status shows `not signed by anyone in …`.

Do not rely on `valid-before` to expire an old key: it is compared with the date in the tag, which whoever holds the key can set back (checked 2026-12).

## Change settings

| What | Where |
| :--- | :--- |
| Concurrency, listen address and other machine settings | `~/Library/Application Support/macos-ai-gateway/settings.env`, then `scripts/service.sh restart` |
| Model list, log retention and other shared settings | Change, commit and push from a development machine, then `scripts/update.sh` on the server (or [release a version](#release-a-version) for the [automatic update](#automatic-updates)) |
| Keys, users, budgets | Admin UI |

Do not edit tracked files on the server; `update.sh` will refuse to run. The variables are listed in [Configuration](configuration.md#settingsenv).

## Tune concurrency

Load test with your own images, and with a key whose limits are above the load: a new one gets [16 requests at a time](configuration.md#gateway-and-access). Change one setting at a time (`OCR_FAST_WORKERS` for `apple-vision` and `pp-ocr`, `OCR_DUAL_WORKERS` for `hybrid-ocr`), restart, and run again:

```bash
read -rs "OCR_API_KEY?Virtual key: " && export OCR_API_KEY && echo
```

```bash
scripts/service.sh restart
```

```bash
uv run --project services/ocr --group client python services/ocr/bench.py hybrid-ocr sample1.jpg sample2.jpg -c 8 -n 40
```

Pick the highest throughput with an acceptable p95. Wait until the models have loaded after a restart (see `ocr.log`). Watch peak memory too:

```bash
footprint $(pgrep -f spawn_main) | grep phys_footprint
```

Every process holds its own copy of its engine, so watch the total. Requests beyond processes plus queue get a 429, counted per pool; `full` defaults to 2 processes on Macs with 48 GB or more and 1 otherwise (`OCR_FULL_WORKERS`).

## Switch to a personal admin account

`admin` is a shared bootstrap account.

1. Admin UI → **Internal Users** → **Invite User**, role `proxy_admin`, then open the invitation link and set a password.
2. Sign out and confirm that the new account can sign in.
3. Disable the shared account:

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
scripts/service.sh restart
```

Do not reverse the order: disabling it without a personal account locks you out of the UI. Remove the line and restart to undo.

## Backups

The database is backed up daily at 03:30 to `~/Library/Application Support/macos-ai-gateway/backups/`, keeping the latest 14 (`BACKUP_KEEP`). To run one now:

```bash
scripts/backup.sh
```

Only the database is included, and it sits on the same disk. For off-machine copies, let Time Machine or a sync tool cover the `backups/` folder; keep a sync tool away from `documents/` next to it, which holds the callers' documents: a copy made there does not expire with the original. Also keep the salt key in a password manager; `models/` can be downloaded again.

## Restore the database

This deletes the current database. If you may still need it, run `scripts/backup.sh` first.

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
pg_restore --no-owner --role=litellm -d litellm "path-to-backup-file"
```

```bash
scripts/service.sh install
```

## Move to another machine

1. On the new machine follow [Server deployment](deploy-server.md) up to step 4 and clone the repository.
2. Put the original salt key back first, otherwise `setup.sh` creates a new one and stored credentials cannot be decrypted:

```bash
read -rs "KEY?LITELLM_SALT_KEY: " && echo && printf 'add-generic-password -a "%s" -s LITELLM_SALT_KEY -U -w "%s"\n' "$USER" "$KEY" | security -i; unset KEY
```

3. Copy the backup file, `models/` and `settings.env` from the old machine, then run `scripts/setup.sh`; with `models/` there it downloads nothing.
4. Import with [Restore the database](#restore-the-database). Virtual keys, users and usage come with the database; the `admin` password is the one the new machine generated.

With Cloudflare Tunnel, keep the hostname and the tunnel; callers change nothing:

1. Copy `config.yml` and `<UUID>.json` from `~/.cloudflared/` on the old machine to the same place on the new one over SSH, and correct the user name in `config.yml`. `<UUID>.json` is a credential: keep it out of cloud drives and e-mail.
2. [Run it as a service](deploy-server.md#run-it-as-a-service) on the new machine.
3. Once that works, stop it on the old machine and delete `~/.cloudflared/` there. While both run, a request can reach either:

```bash
cloudflared service uninstall
```

With WireGuard, install it and make a new key on the new machine as in [Use WireGuard instead](deploy-server.md#use-wireguard-instead), and copy `wireproxy.conf` from the old one. Have the peers replace the old public key with the new one. The VPN address stays, so callers change nothing.

## Upgrade dependencies

Do it on a development machine, see [Development](development.md#upgrade-litellm); after pushing, the server only runs `scripts/update.sh`.

## Uninstall

```bash
scripts/service.sh uninstall
```

This removes the services only; the database, Keychain items, weights and backups stay. So do the uploads and results of the documents API, and nothing expires them while the service is off. To delete them too, which cannot be undone:

```bash
scripts/service.sh uninstall --documents
```

This also deletes the [deletion records](documents-api.md#deletion-records) and their signing key, and the documents removed by it get no record. To keep the records, first copy `documents.db*` and `record-key*` out of the documents folder.
