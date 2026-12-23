# macos-ai-gateway-client

The client of the OCR interface for applications that read pages through the gateway. It speaks the
[API](../../docs/en/api.md) and nothing else: typed results, retries with back-off, and errors a caller can
branch on. Standard library only, Python 3.11 or later.

```python
from aigw_client import OcrClient

client = OcrClient("https://ocr.example.org", api_key, model="hybrid-ocr")
reading = client.read(png_bytes, banned_chars="凈", char_boxes=True)
for line in reading.lines:
    print(line.text, line.status, [c.polygon for c in line.chars])
```

With `task="json"` (or `"markdown"`) on `pp-ocr` or `hybrid-ocr`, `reading.regions` lists the layout regions
(`text`, `table`, `seal`, `image`, ...) with their boxes in the coordinates of the image as sent.

Install it pinned to a tag: `macos-ai-gateway-client @ git+https://github.com/<owner>/macos-ai-gateway@<tag>#subdirectory=clients/python`.

What stays with the application, because it depends on the application's data and policy: the cache by image
hash, the budget per case, the circuit breaker, what an unreadable page means, and the audit record.

## From another machine

Use the address published through [Cloudflare Tunnel](../../docs/en/deploy-server.md#10-let-other-machines-in):

```python
client = OcrClient("https://ai.example.com", api_key)
```

Its certificate is public and checked against the system's trust store; a certificate that does not verify raises
`Untrusted` before the key or the page is sent. For a gateway behind a proxy of your own, `ca_file` names the only root
to trust, and `client_cert` and `client_key` are the certificate to show.

Over [WireGuard](../../docs/en/deploy-server.md#use-wireguard-instead) use the VPN address of the server, such as
`http://192.0.2.1:4000`: the VPN encrypts the call, so there is no certificate.

## Errors

| Class | Status | Retried |
| :--- | :--- | :--- |
| `RateLimited` | 429 | yes, honouring `Retry-After` |
| `Unavailable` | 502, 503, 504, 524, no connection, timeout | yes |
| `Untrusted` | the certificate did not verify; nothing was sent | no |
| `Unauthorized` | 401, 403; or the client certificate was not accepted | no |
| `Rejected` | other 4xx | no |
| `InvalidResponse` | 200 with a body that is not the documented result | no |

All derive from `GatewayError`, which carries `status` (`None` without an HTTP answer).
