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

## A gateway with its own authority

Behind the bundled Caddy the gateway has a certificate of its own authority. Give the client the root certificate,
after [comparing its fingerprint](../../docs/en/deploy-server.md#hand-out-the-root-certificate):

```python
client = OcrClient("https://<name>.local", api_key, ca_file="root.crt")
```

That root is then the only one trusted. A firewall that inspects TLS cannot stand in for the gateway, even on a
computer that trusts the firewall's root: the call fails with `Untrusted` before the key or the page is sent.
`SSL_CERT_FILE=root.crt` is weaker: certificates in the folder of `SSL_CERT_DIR`, or in OpenSSL's default one, are still trusted.

## A gateway that asks for a client certificate

With [client certificates](../../docs/en/deploy-server.md#client-certificates-mtls-optional) turned on, give the client yours:

```python
client = OcrClient("https://<name>.local", api_key, ca_file="root.crt", client_cert="client.pem", client_key="client.key")
```

`client_key` can be left out when one file holds both. A certificate the gateway does not accept, or none where one is
asked for, raises `Unauthorized` with `status` `None`; it is not retried.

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
