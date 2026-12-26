# Administrator accounts and tenants

From a freshly installed gateway to tenants that each have their own keys, model list and rate limit. The commands were run against LiteLLM 1.114.3 without an enterprise licence; menu names may differ between versions.

Install the gateway first: [server deployment](deploy-server.md).

## What a tenant is

A tenant is one LiteLLM **Team**, and its callers use keys that belong to that team.

| Feature | Without an enterprise licence |
| :--- | :--- |
| Team: model list, requests per minute, blocking | Available |
| Virtual keys that belong to a team | Available |
| Organization (the level above teams) | Not available, answers 403 |
| Appointing a team administrator | Not available, answers 400 |
| Key tags | Not available |

So you, the gateway administrator, create and maintain every tenant.

## 1. Connect to the server

On your computer, open an SSH tunnel and leave the window open:

```bash
ssh -L 4000:127.0.0.1:4000 user@server
```

Run the commands below in that SSH window (on the server), and open <http://127.0.0.1:4000/ui> on your computer. When port 4000 is taken on your computer, replace the first `4000` and use that port in the address.

## 2. Create your own administrator account

`admin` is the shared bootstrap account; replace it with your own.

1. Read the `admin` password:

   ```bash
   security unlock-keychain && security find-generic-password -a "$USER" -s LITELLM_UI_PASSWORD -w
   ```

2. Open <http://127.0.0.1:4000/ui> and log in as `admin`.
3. **Internal Users** → **Invite User**, enter your email, and choose the role `proxy_admin`.
4. Copy the invitation link, open it in a private window and set a password: at least 12 characters with an upper-case letter, a lower-case letter, a digit and a symbol. The link is valid for 7 days.
5. Log in once with the email and the new password. **Go on only when that works.**

When a password is set, LiteLLM sends the first 5 characters of its hash to haveibeenpwned.com to look for known breaches, and accepts the password when that service cannot be reached.

## 3. Retire the shared account

On the server:

```bash
echo 'DISABLE_ENV_LOGIN=true' >> "$HOME/Library/Application Support/macos-ai-gateway/settings.env"
```

```bash
cd ~/macos-ai-gateway && security unlock-keychain && scripts/service.sh restart
```

`admin` should no longer get in, and your account should. To undo it, delete that line and restart. The master key is not affected.

## 4. Create a tenant

In the UI: **Teams** → **Create Team**. Give it a name, pick under **Models** only what this tenant may use, and set the requests per minute (RPM). **Do not leave Models empty**: that means every model.

With commands, using the made-up tenant `acme`. First define `api` in the same server window; it sends the master key on standard input, so the key does not show in the process list:

```bash
MASTER_KEY=$(security find-generic-password -a "$USER" -s LITELLM_MASTER_KEY -w)
```

```bash
api() { curl -sS -H @- -H 'Content-Type: application/json' "http://127.0.0.1:4000$1" "${@:2}" <<<"Authorization: Bearer $MASTER_KEY"; echo; }
```

```bash
api /team/new -d '{"team_alias": "acme", "models": ["pp-ocr", "hybrid-ocr"], "rpm_limit": 120}'
```

Keep the `team_id` from the answer:

```bash
TEAM_ID=paste_the_team_id
```

## 5. Issue tenant keys

**Give every tenant key a team.** A key without a team may use every model and has no tenant limit.

In the UI: **Virtual Keys** → **Create New Key**, and choose the tenant under **Team**. Or:

```bash
api /key/generate -d "{\"team_id\": \"$TEAM_ID\", \"key_alias\": \"acme-app\", \"duration\": \"90d\"}"
```

`key` is shown once; hand it to the tenant over a safe channel. A key with no model list of its own uses the team's, and naming a model outside that list does not make it callable. The [limits of a new key](configuration.md#gateway-and-access) apply as well.

A tenant that uses the [documents API](documents-api.md) needs `allowed_routes` on the key (do not use `scripts/documents-key.sh new`: its keys belong to no team):

```bash
api /key/generate -d "{\"team_id\": \"$TEAM_ID\", \"key_alias\": \"acme-documents\", \"allowed_routes\": [\"llm_api_routes\", \"info_routes\", \"/v1/documents\", \"/v1/documents/*\"]}"
```

Document jobs belong to the key's `user_id`: without one, each key sees only its own jobs. For the keys of one tenant to see each other's, give them the same `user_id`, **used by that tenant only**.

## 6. Check

```bash
TENANT_KEY=paste_the_key
```

```bash
curl -sS -H @- http://127.0.0.1:4000/v1/models <<<"Authorization: Bearer $TENANT_KEY"
```

Only the tenant's models should be listed. A call to a model outside the list should answer 403:

```bash
curl -sS -H @- -H 'Content-Type: application/json' http://127.0.0.1:4000/v1/chat/completions -d '{"model": "redact", "messages": [{"role": "user", "content": "x"}]}' <<<"Authorization: Bearer $TENANT_KEY"
```

More requests per minute than the team allows answer 429.

## Day-to-day

| Task | Command |
| :--- | :--- |
| Suspend a whole tenant (its keys answer 401) | `api /team/block -d "{\"team_id\": \"$TEAM_ID\"}"` |
| Restore | `api /team/unblock -d "{\"team_id\": \"$TEAM_ID\"}"` |
| Change models or limits | `api /team/update -d "{\"team_id\": \"$TEAM_ID\", \"rpm_limit\": 60}"` |
| Revoke one key | `api /key/delete -d '{"key_aliases": ["acme-app"]}'` |
| Delete the tenant | `api /team/delete -d "{\"team_ids\": [\"$TEAM_ID\"]}"` |

Clear the variables when you are done:

```bash
unset MASTER_KEY TENANT_KEY
```

## When a tenant needs a UI account

A tenant only needs keys, so usually no account.

A new account (other than `proxy_admin`) defaults to `no-default-models`: it can create a personal key, but every model that key calls answers 403, and only keys that belong to a team work. The default is `default_internal_user_params` in `gateway/config.yaml`. **A model list given while creating the account takes precedence**, so give none.

Create the account with **Internal Users** → **Invite User**, or with:

```bash
api /user/new -d '{"user_email": "user@example.com", "user_role": "internal_user", "auto_create_key": false}'
```

```bash
api /invitation/new -d '{"user_id": "paste_the_user_id"}'
```

The invitation link is `http://127.0.0.1:4000/ui/onboarding?invitation_id=` followed by the `id` in the answer. The person needs an SSH tunnel or WireGuard to reach the UI.

**Accounts created before this default are not changed.** Check them under **Internal Users**, or run `api /user/update -d '{"user_id": "paste_the_user_id", "models": ["no-default-models"]}'`.

## How far the separation goes

| Item | Today |
| :--- | :--- |
| Allowed models, keys, blocking | Per tenant |
| Requests per minute | Limited per team |
| Budget (`max_budget`) | **Has no effect**: local models have no price, so spend stays 0 |
| Service queues | **Not per tenant**: the gateway does not pass the caller's headers to the services, so all requests wait in one line; the rate limits of teams and keys are what hold one tenant back |
| Data | One database and one set of service processes; the gateway administrator sees all usage |

When tenants must be fully apart (database, processes, machine), this is not enough: run one gateway for each.
