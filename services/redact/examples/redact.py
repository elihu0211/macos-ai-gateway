#!/usr/bin/env python3
"""Paint the personal data out of an image or a PDF with the gateway's `redact` model. Standard library only.

    export OCR_API_KEY=sk-...
    python3 services/redact/examples/redact.py scan.png scan.redacted.png
    python3 services/redact/examples/redact.py scan.png scan.redacted.png --visual seal,faces,barcodes
    python3 services/redact/examples/redact.py contract.pdf contract.redacted.pdf
    python3 services/redact/examples/redact.py scan.png --dry-run     # only report what would be painted

For a gateway whose certificate comes from an authority of your own, give the root with --ca-file: it is then the
only one trusted.
A PDF comes back as a new PDF of pictures: its text layer and metadata are gone. The page goes to your own
gateway and nowhere else. The report names the kinds and the number of boxes,
never the values. Rules cannot find what has no label or format, such as a bare name or a street address, and
the reading can miss a line: a page that matters still needs a person's eyes on the result.
"""
from __future__ import annotations  # also runs on the Python 3.9 that ships with macOS

import argparse
import base64
import json
import mimetypes
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def ask(url: str, key: str, body: dict[str, Any], ca_file: str | None = None, client_cert: str | None = None,
        client_key: str | None = None) -> dict[str, Any]:
    """The JSON document of the answer. A full queue (429) is waited out as long as the service asks."""
    request = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    context = ssl.create_default_context(cafile=ca_file) if ca_file or client_cert else None
    if context and client_cert:
        context.load_cert_chain(client_cert, client_key)
    while True:
        try:
            with urllib.request.urlopen(request, timeout=900, context=context) as reply:
                return json.loads(json.load(reply)["choices"][0]["message"]["content"])
        except urllib.error.HTTPError as error:
            if error.code != 429:
                sys.exit(f"not redacted: HTTP {error.code}: {error.read().decode(errors='replace')}")
            time.sleep(int(error.headers.get("Retry-After") or 5))
        except (urllib.error.URLError, ssl.SSLError) as error:
            cause = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(cause, ssl.SSLCertVerificationError):
                sys.exit(f"not redacted, nothing sent: the certificate did not verify: {cause.verify_message}")
            # TLS 1.3 refuses a client certificate after the handshake, so this may come outside of URLError
            alert = str(getattr(cause, "reason", ""))
            if "ALERT" in alert and ("CERTIFICATE" in alert or "UNKNOWN_CA" in alert):
                sys.exit("not redacted: the gateway did not accept the client certificate, or none was given: "
                         "--client-cert")
            if isinstance(cause, (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError)):
                sys.exit("not redacted: the gateway closed the connection while the page was being sent: is it too "
                         "large, or is a client certificate missing or refused (--client-cert)?")
            raise


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("image", type=Path, help="an image or a PDF")
    parser.add_argument("output", type=Path, nargs="?",
                        help="where the redacted PNG (or PDF, for a PDF) is written; not with --dry-run")
    parser.add_argument("--url", default=os.environ.get("OCR_URL", "http://127.0.0.1:4000"), help="the gateway")
    parser.add_argument("--ca-file", help="the only root certificate to trust, for a gateway with an authority of your own")
    parser.add_argument("--client-cert", help="your certificate (PEM), for a gateway that asks for one")
    parser.add_argument("--client-key", help="its key, unless the same file holds both")
    parser.add_argument("--entities", help="kinds of text to find, comma separated (default: all); none: only --visual")
    parser.add_argument("--visual", help="also paint what is not text: seal, image, red_seal, faces, barcodes (comma separated)")
    parser.add_argument("--ocr-model", default="pp-ocr", help="pp-ocr, hybrid-ocr or apple-vision (paints whole lines)")
    parser.add_argument("--mask-review", action="store_true", help="hybrid-ocr: paint lines it left marked for review")
    parser.add_argument("--pad", type=int, default=4, help="pixels added around every box")
    parser.add_argument("--fill", default="black", help="black, #RRGGBB, or background: make the boxes look like the paper")
    parser.add_argument("--dpi", type=int, help="PDF only: the resolution its pages are read at (72 to 300)")
    parser.add_argument("--dry-run", action="store_true", help="report only; write nothing")
    args = parser.parse_args()
    if not args.dry_run and not args.output:
        parser.error("give an output file, or --dry-run")
    if (args.ca_file or args.client_cert) and not args.url.lower().startswith("https://"):
        parser.error("--ca-file and --client-cert need an https:// address")
    if args.client_key and not args.client_cert:
        parser.error("--client-key needs --client-cert")
    key = os.environ.get("OCR_API_KEY")
    if not key:
        print("set OCR_API_KEY", file=sys.stderr)
        return 2

    mime = mimetypes.guess_type(args.image.name)[0] or "image/png"
    page = f"data:{mime};base64," + base64.b64encode(args.image.read_bytes()).decode()
    body: dict[str, Any] = {"model": "redact", "ocr_model": args.ocr_model, "pad": args.pad, "dry_run": args.dry_run,
                  "mask_review": args.mask_review, "fill": args.fill,
                  "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": page}}]}]}
    if args.entities is not None:
        body["entities"] = [kind for kind in args.entities.split(",") if kind and kind != "none"]
    if args.visual:
        body["visual"] = args.visual.split(",")
    if args.dpi:
        body["dpi"] = args.dpi
    result = ask(args.url, key, body, args.ca_file, args.client_cert, args.client_key)

    if result["truncated"]:
        print("note: the reading ran too long, so lines may be missing; check the result", file=sys.stderr)
    if result["review"] and not args.mask_review:
        print(f"note: {result['review']} line(s) still marked for review; --mask-review paints them", file=sys.stderr)
    report: dict[str, Any] = {"found": result["counts"], "ocr_model": result["ocr_model"], "seconds": result["seconds"]}
    if result["pages"]:
        report["pages"] = len(result["pages"])
    if result["image"] or result["pdf"]:
        args.output.write_bytes(base64.b64decode((result["image"] or result["pdf"]).partition(",")[2]))
        report["output"] = str(args.output)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
