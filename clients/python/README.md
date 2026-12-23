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

## A whole PDF

`read_file` sends the file as it is to [`POST /v1/ocr`](../../docs/en/api.md#the-ocr-endpoint). The gateway renders the
pages and reads them; every engine but `apple-vision` also turns them upright first:

```python
document = client.read_file(pdf_bytes)  # an image: client.read_file(png_bytes, "image/png")
for page in document.pages:
    if page.review:
        print(page.page, "check the whole page")
    for line in page.lines:
        if line.review:
            print(page.page, line.bbox, line.text, line.alternatives)
```

| Type | Fields |
| :--- | :--- |
| `Document` | `model`, the engine that read it; `pages` |
| `Page` | `page`, its number in the file from 1; `width`, `height`, `rotation`; `text`; `lines`; `review`, true when a doubt has no line to point at or the reading was cut off |
| `DocumentLine` | `text`; `confidence`, `None` when the engine gives none; `bbox` in pixels of the page as sent, before it was turned; `review`; `alternatives`, what each reader read when they disagree; `status`, how the two readers of `hybrid-ocr` compare: `agreed`, `resolved` or `review`, and `None` with one reader or a gateway that does not send it yet |

- `task` is `text` unless you say otherwise, and `dpi` (72 to 300, 200 by default) is what a PDF is rendered at.
- A file with more pages than the gateway reads in one call (`OCR_SYNC_MAX_PAGES`, 5 by default) is `Rejected` with
  status 413. The client does not split it: send it in parts, or use the [Documents API](../../docs/en/documents-api.md).
- One page that cannot be read fails the whole call.
- `lines` is empty with `sikadeer-ocr`, which has no lines. `text` is empty with the task `kv`, whose fields
  this client does not return.
- `page.text` is not confirmed while the page or one of its lines has `review`.
- `line.review` says whether a person has to look, not `line.status`. `agreed` does not mean correct, and a `resolved`
  line can be wrong as well: [what the values mean](../../docs/en/document-format.md#the-status-of-a-line).

## From another machine

Use the address published through [Cloudflare Tunnel](../../docs/en/deploy-server.md#10-let-other-machines-in):

```python
client = OcrClient("https://ai.example.com", api_key)
```

Its certificate is public and checked against the system's trust store; a certificate that does not verify raises
`Untrusted` before the key or the page is sent. For a gateway behind a proxy of your own, `ca_file` names the only root
to trust, and `client_cert` and `client_key` are the certificate to show.

The key and the `headers` go to that address and nowhere else. A redirect is never followed: when a rule sends
`http://` to `https://`, or a proxy in front wants a sign-in first, the call raises `Rejected` with the status of the
redirect, and nothing is sent to where it points.

Over [WireGuard](../../docs/en/deploy-server.md#use-wireguard-instead) use the VPN address of the server, such as
`http://192.0.2.1:4000`: the VPN encrypts the call, so there is no certificate.

## Errors

| Class | Status | Retried |
| :--- | :--- | :--- |
| `RateLimited` | 429 | yes, after the `Retry-After` it gives |
| `Unavailable` | 502, 503, 504, 524, no connection, timeout, an answer cut off on its way | yes |
| `Untrusted` | the certificate did not verify; nothing was sent | no |
| `Unauthorized` | 401, 403; or the client certificate was not accepted | no |
| `Rejected` | other 4xx; a redirect (3xx) | no |
| `InvalidResponse` | 200 with a body that is not the documented result | no |

All derive from `GatewayError`, which carries `status` (`None` without an HTTP answer).

No wait before a retry is longer than `max_wait`, 60 seconds unless you set it, whatever `Retry-After` asks for.
