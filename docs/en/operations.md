# Operations

**English** · [繁體中文](../zh-TW/operations.md)

For running a server set up with [Server deployment](deploy-server.md). Run commands in `~/macos-ai-gateway`; over SSH, run `security unlock-keychain` first.

## Daily checks

```bash
scripts/service.sh status
```

In a service's health, `pending` staying near `slots + queue` or a growing `rejected` means the server cannot keep up. Logs are in `~/Library/Logs/macos-ai-gateway/`.

Nothing here sends alerts. Point an uptime monitor at `/health/readiness`, and check now and then that new backups appear.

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

A person runs the update; nothing schedules it. This machine holds keys and documents, so the administrator decides when new code goes live.

The smoke test runs one real recognition per engine, so an update that starts but cannot recognize is rolled back too. Database migrations cannot be reversed. If the gateway misbehaves after going back, [restore](#restore-the-database) the backup taken just before the update.

The service is down while applying, so pick a quiet time.

## Change settings

| What | Where |
| :--- | :--- |
| Concurrency, listen address and other machine settings | `~/Library/Application Support/macos-ai-gateway/settings.env`, then `scripts/service.sh restart` |
| Model list, log retention and other shared settings | Change, commit and push from a development machine, then `scripts/update.sh` on the server |
| Keys, users, budgets | Admin UI |

Do not edit tracked files on the server; `update.sh` will refuse to run. The variables are listed in [Configuration](configuration.md#settingsenv).

## Tune concurrency

Load test with your own images. Change one setting at a time (`OCR_FAST_WORKERS` for `apple-vision` and `pp-ocr`, `OCR_DUAL_WORKERS` for `hybrid-ocr`), restart, and run again:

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

Every process holds its own copy of its engine, so watch the total. Requests beyond processes plus queue get a 429, counted per pool; `full` is always one process.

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

3. Run `scripts/setup.sh`, then copy the backup file, `models/` and `settings.env` from the old machine.
4. Import with [Restore the database](#restore-the-database). Virtual keys, users and usage come with the database; the `admin` password is the one the new machine generated.

With the bundled Caddy, its authority is not in the backup. The new machine would create its own, and no existing caller could connect. Choose one:

- **Keep it**: before the first `scripts/service.sh install`, copy the whole of `~/Library/Application Support/Caddy/pki/` from the old machine to the same place on the new one over SSH, and delete it from the old one once the new one works. It holds the authority's private key, so keep it out of cloud drives and e-mail. With the same host name, callers change nothing.
- **Replace it**: [hand out the root certificate](deploy-server.md#hand-out-the-root-certificate) and its new fingerprint again. Always do this if the old private key may have leaked.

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
