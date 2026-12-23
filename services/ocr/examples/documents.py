#!/usr/bin/env python3
"""Upload a PDF or an image, follow its progress, print the result and delete it. Standard library only.

    export OCR_API_KEY=sk-...   # a key that may use documents: scripts/documents-key.sh
    python3 services/ocr/examples/documents.py scan.pdf --format markdown

Running it again after an interruption picks up the same document (Idempotency-Key). For a gateway
whose certificate comes from an authority of your own, give the root with --ca-file: it is then the only one trusted.
"""
from __future__ import annotations  # also runs on the Python 3.9 that ships with macOS

import argparse
import hashlib
import http.client
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path


class Client:
    def __init__(self, base: str, key: str, ca_file: str | None = None, client_cert: str | None = None,
                 client_key: str | None = None):
        self.base, self.key = base.rstrip("/"), key
        self.context = ssl.create_default_context(cafile=ca_file) if ca_file or client_cert else None
        if self.context and client_cert:
            self.context.load_cert_chain(client_cert, client_key)

    def open(self, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
        """An open response. A 429 is waited out as long as the server asks."""
        request = urllib.request.Request(self.base + path, data=body, method=method,
                                         headers={"Authorization": f"Bearer {self.key}", **(headers or {})})
        while True:
            try:
                return urllib.request.urlopen(request, timeout=300, context=self.context)
            except urllib.error.HTTPError as error:
                if error.code != 429:
                    sys.exit(f"HTTP {error.code}: {error.read().decode(errors='replace')}")
                time.sleep(int(error.headers.get("Retry-After") or 10))
            except (urllib.error.URLError, ssl.SSLError) as error:
                cause = error.reason if isinstance(error, urllib.error.URLError) else error
                if isinstance(cause, ssl.SSLCertVerificationError):
                    sys.exit(f"nothing sent, the certificate did not verify: {cause.verify_message}")
                # TLS 1.3 refuses a client certificate after the handshake, so this may come outside of URLError
                alert = str(getattr(cause, "reason", ""))
                if "ALERT" in alert and ("CERTIFICATE" in alert or "UNKNOWN_CA" in alert):
                    sys.exit("the gateway did not accept the client certificate, or none was given: --client-cert")
                if isinstance(cause, (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError)):
                    sys.exit("the gateway closed the connection while the file was being sent: is it too large, or is "
                             "a client certificate missing or refused (--client-cert)?")
                raise

    def json(self, *args, **kwargs) -> dict:
        with self.open(*args, **kwargs) as reply:
            return json.load(reply)

    def upload(self, path: Path, fields: dict[str, str]) -> dict:
        data = path.read_bytes()
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
                 for name, value in fields.items()]
        name = path.name.replace('"', "'")
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                     "Content-Type: application/octet-stream\r\n\r\n".encode() + data + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        # the same file and settings give the same key, so a retry does not read the document twice
        key = hashlib.sha256(data + json.dumps(fields, sort_keys=True).encode()).hexdigest()
        return self.json("POST", "/v1/documents", b"".join(parts),
                         {"Content-Type": f"multipart/form-data; boundary={boundary}", "Idempotency-Key": key})

    def follow(self, document_id: str) -> dict:
        """Report progress until the document is finished; reconnect if the stream drops."""
        while True:
            try:
                with self.open("GET", f"/v1/documents/{document_id}/events") as stream:
                    event = None
                    for raw in stream:
                        line = raw.decode().rstrip("\r\n")
                        if line.startswith("event: "):
                            event = line[7:]
                        elif line.startswith("data: "):
                            data = json.loads(line[6:])
                            if event == "progress":
                                pages = data["pages"]
                                print(f"{data['status']}: {pages['completed']}/{pages['total'] or '?'} pages",
                                      file=sys.stderr)
                            elif event == "done":
                                return data
                            elif event == "deleted":
                                sys.exit("the document was deleted")
            except (OSError, http.client.HTTPException) as error:
                print(f"connection lost ({error}), reconnecting", file=sys.stderr)
            time.sleep(3)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", type=Path)
    parser.add_argument("--base", default=os.environ.get("OCR_BASE_URL", "http://127.0.0.1:4000"))
    parser.add_argument("--ca-file", help="the only root certificate to trust, for a gateway with an authority of your own")
    parser.add_argument("--client-cert", help="your certificate (PEM), for a gateway that asks for one")
    parser.add_argument("--client-key", help="its key, unless the same file holds both")
    parser.add_argument("--model", default="hybrid-ocr", choices=["hybrid-ocr", "pp-ocr", "sikadeer-ocr", "apple-vision"])
    parser.add_argument("--task", default="text", choices=["text", "markdown", "json", "kv"])
    parser.add_argument("--dpi", default=200, type=int, help="resolution PDF pages are rendered at")
    parser.add_argument("--format", default="text", choices=["text", "markdown", "json"])
    parser.add_argument("--keep", action="store_true", help="do not delete the document afterwards")
    args = parser.parse_args()
    if (args.ca_file or args.client_cert) and not args.base.lower().startswith("https://"):
        parser.error("--ca-file and --client-cert need an https:// address")
    if args.client_key and not args.client_cert:
        parser.error("--client-key needs --client-cert")
    key = os.environ.get("OCR_API_KEY") or sys.exit("set OCR_API_KEY")

    client = Client(args.base.rstrip("/").removesuffix("/v1"), key, args.ca_file,  # client.py wants /v1
                    args.client_cert, args.client_key)
    document = client.upload(args.file, {"model": args.model, "task": args.task, "dpi": str(args.dpi)})
    document_id = document["id"]
    print(document_id, file=sys.stderr)
    done = client.follow(document_id)
    for page in done["page_status"]:
        if page["status"] == "failed":
            print(f"page {page['page']} failed: {page['error']}", file=sys.stderr)

    result = client.json("GET", f"/v1/documents/{document_id}/result")
    for place in result["review"]:
        print(f"check page {place['page']} line {place['line']}: {place['text']}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        with client.open("GET", f"/v1/documents/{document_id}/result?format={args.format}") as reply:
            print(reply.read().decode())

    if not args.keep:
        client.json("DELETE", f"/v1/documents/{document_id}")
    sys.exit(0 if done["status"] == "completed" else 1)


if __name__ == "__main__":
    main()
