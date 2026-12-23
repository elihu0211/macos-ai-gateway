import base64
import errno
import http.client
import http.server
import json
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "clients" / "python" / "src"), str(ROOT / "lib")]

from aigw import document  # noqa: E402
from aigw_client import (Document, DocumentLine, GatewayError, InvalidResponse, OcrClient, Page,  # noqa: E402
                         RateLimited, Rejected, Unauthorized, Unavailable, Untrusted)
from aigw_client import ocr  # noqa: E402
from aigw_client.ocr import parse  # noqa: E402

RESULT = {
    "text": "\u91cd\u91cf230", "width": 900, "height": 240, "engine": "pp-ocr", "seconds": 0.5, "review": 0,
    "lines": [{"text": "\u91cd\u91cf", "confidence": 0.98, "bbox": [1, 2, 3, 4],
               "polygon": [[1, 2], [3, 2], [3, 4], [1, 4]], "vertical": False,
               "chars": [{"text": "\u91cd", "confidence": 0.99, "polygon": [[1, 2], [2, 2], [2, 4], [1, 4]]},
                         {"text": "\u91cf", "confidence": 0.97, "polygon": [[2, 2], [3, 2], [3, 4], [2, 4]]}]},
              {"text": "230", "confidence": 0.9, "bbox": [5, 2, 9, 4], "polygon": [], "vertical": False,
               "chars": [{"text": c, "confidence": 0.9, "polygon": [[5, 2], [9, 2], [9, 4], [5, 4]]} for c in "230"]}],
}

SECRET = "\u865b\u69cb\u7684\u5167\u5bb9"  # stands for what a page says: it may not turn up in an error


def file_page(number: int, *lines: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"page": number, "status": "ok", "width": 1654, "height": 2339, "rotation": 0,
            "text": "\n".join(line["text"] for line in lines), "markdown": None, "lines": list(lines), "blocks": [],
            "fields": [], "model_versions": {}, "error": None, "index": number - 1, "images": [], **extra}


def file_line(name: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"id": name, "text": text, "confidence": 0.93, "review": False, "bbox": [37, 142, 544, 199],
            "polygon": None, "writing": None, **extra}


def file_answer(*pages: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """What the gateway's POST /v1/ocr answers: document.v1 and the fields of Mistral's OCR API."""
    return {"schema": "document.v1", "id": None, "status": "completed", "model": "hybrid-ocr",
            "source": {"media_type": "application/pdf", "sha256": "00", "page_count": len(pages)},
            "pages": list(pages), "review": [], "redactions": [], "output": None, "warnings": [],
            "document_annotation": None, "usage_info": {"pages_processed": len(pages), "doc_size_bytes": 3}, **extra}


def completion(result=RESULT, finish="stop"):
    return {"choices": [{"message": {"content": json.dumps(result)}, "finish_reason": finish}]}


class Gateway(http.server.BaseHTTPRequestHandler):
    """Answers from `script`, one reply per call: (status, body, headers). Without a status the body goes out as it
    is, in place of the whole answer, and the connection closes."""

    script: list = []
    seen: list = []

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        Gateway.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, json.loads(self.rfile.read(length))))
        status, body, headers = Gateway.script.pop(0)
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        if status is None:
            self.wfile.write(raw)
            return
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Elsewhere(http.server.BaseHTTPRequestHandler):
    """Where a redirect points: not the gateway, though it answers like one. `seen` is every call that got here."""

    seen: list = []

    def answer(self):
        Elsewhere.seen.append((self.command, {k.lower(): v for k, v in self.headers.items()}))
        raw = json.dumps(completion()).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = answer

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Client(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        elsewhere = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
        threading.Thread(target=elsewhere.serve_forever, daemon=True).start()
        cls.addClassCleanup(elsewhere.server_close)
        cls.addClassCleanup(elsewhere.shutdown)
        cls.elsewhere = f"http://127.0.0.1:{elsewhere.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Gateway.script, Gateway.seen, Elsewhere.seen = [], [], []
        self.slept = []
        self.client = OcrClient(self.url, "key", model="pp-ocr", timeout=5, max_retries=2, backoff=1.0,
                                headers={"CF-Access-Client-Id": "id"}, sleep=self.slept.append, jitter=lambda: 0.5)

    def error(self, status, message="no", headers=None):
        return status, {"error": {"message": message, "type": "x"}}, headers or {}

    def test_a_reading_is_typed(self):
        Gateway.script = [(200, completion(), {})]
        reading = self.client.read(b"png", char_boxes=True, banned_chars="\u51c8")
        self.assertEqual((reading.text, reading.width, reading.engine, reading.truncated), ("\u91cd\u91cf230", 900, "pp-ocr", False))
        first, second = reading.lines
        assert first.chars is not None and second.chars is not None  # asked for char_boxes
        self.assertEqual(first.bbox, (1, 2, 3, 4))
        self.assertEqual([c.text for c in first.chars], ["\u91cd", "\u91cf"])
        self.assertEqual(first.chars[0].polygon, ((1, 2), (2, 2), (2, 4), (1, 4)))
        self.assertEqual("".join(c.text for c in second.chars), "230")
        self.assertIsNone(second.status)

    def test_boxes_that_do_not_match_the_text_are_a_broken_answer(self):
        broken = json.loads(json.dumps(RESULT))
        del broken["lines"][1]["chars"]
        Gateway.script = [(200, completion(broken), {})]
        with self.assertRaises(InvalidResponse):
            self.client.read(b"png", char_boxes=True)
        broken["lines"][1]["chars"] = broken["lines"][0]["chars"]  # boxes of some other text
        Gateway.script = [(200, completion(broken), {})]
        with self.assertRaises(InvalidResponse):
            self.client.read(b"png", char_boxes=True)

    def test_without_char_boxes_a_line_needs_none(self):
        plain = json.loads(json.dumps(RESULT))
        del plain["lines"][1]["chars"]
        Gateway.script = [(200, completion(plain), {})]
        self.assertIsNone(self.client.read(b"png").lines[1].chars)

    def test_layout_regions_are_typed_and_absent_when_the_task_has_none(self):
        self.assertEqual(self.parse_regions(None), ())
        with_regions = {**RESULT, "regions": [
            {"type": "seal", "bbox": [10, 20, 60, 70], "score": 0.93, "text": ""},
            {"type": "text", "bbox": [1, 2, 3, 4], "score": 0.9, "text": "\u91cd\u91cf"}]}
        seal, text = self.parse_regions(with_regions["regions"])
        self.assertEqual((seal.type, seal.bbox, seal.score, seal.text), ("seal", (10, 20, 60, 70), 0.93, ""))
        self.assertEqual((text.type, text.text), ("text", "\u91cd\u91cf"))

    def test_a_region_without_a_box_is_a_broken_answer(self):
        with self.assertRaises(InvalidResponse):
            self.parse_regions([{"type": "seal", "score": 0.9}])

    @staticmethod
    def parse_regions(regions):
        result = dict(RESULT)
        if regions is not None:
            result["regions"] = regions
        return parse(completion(result)).regions

    def test_the_request_carries_what_the_api_documents(self):
        Gateway.script = [(200, completion(), {})]
        self.client.read(b"\x89PNG", "image/png", banned_chars="\u51c8", char_boxes=True)
        path, headers, body = Gateway.seen[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(headers["authorization"], "Bearer key")
        self.assertEqual(headers["cf-access-client-id"], "id")
        self.assertEqual((body["model"], body["banned_chars"], body["char_boxes"]), ("pp-ocr", "\u51c8", True))
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertTrue(body["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_options_not_asked_for_are_not_sent(self):
        Gateway.script = [(200, completion(), {})]
        self.client.read(b"png")
        body = Gateway.seen[0][2]
        self.assertNotIn("banned_chars", body)
        self.assertNotIn("char_boxes", body)

    def test_a_full_queue_is_retried_after_the_time_the_gateway_asked_for(self):
        Gateway.script = [self.error(429, headers={"Retry-After": "7"}), (200, completion(), {})]
        self.client.read(b"png")
        self.assertEqual(self.slept, [7.0])
        self.assertEqual(len(Gateway.seen), 2)

    def test_back_off_doubles_without_a_retry_after(self):
        Gateway.script = [self.error(503), self.error(503), (200, completion(), {})]
        self.client.read(b"png")
        self.assertEqual(self.slept, [1.0, 2.0])  # backoff * 2 ** attempt * (0.5 + 0.5)

    def test_no_wait_is_longer_than_max_wait(self):
        for asked in ("86400", "inf"):  # a day; and what time.sleep() refuses outright
            Gateway.script = [self.error(429, headers={"Retry-After": asked}), (200, completion(), {})]
            self.slept.clear()
            self.client.read(b"png")
            self.assertEqual(self.slept, [60.0], asked)
        hasty = OcrClient(self.url, "key", max_retries=2, backoff=100.0, max_wait=5.0, sleep=self.slept.append,
                          jitter=lambda: 0.5)
        Gateway.script = [self.error(429, headers={"Retry-After": "7"}), self.error(503), (200, completion(), {})]
        self.slept.clear()
        hasty.read(b"png")
        self.assertEqual(self.slept, [5.0, 5.0])  # the gateway's 7, and the client's own 100

    def test_a_redirect_is_refused_and_nothing_goes_where_it_points(self):
        to = {"Location": self.elsewhere + "/v1/chat/completions"}
        calls = [lambda: self.client.read(b"png")] * 5 + [lambda: self.client.read_file(b"%PDF-")]
        for status, call in zip((301, 302, 303, 307, 308, 302), calls):
            with self.subTest(status=status):
                Gateway.script, Gateway.seen = [(status, b"<html>", to)], []
                with self.assertRaises(Rejected) as caught:
                    call()
                self.assertEqual((caught.exception.status, len(Gateway.seen)), (status, 1))
        # neither the key nor the header of the service token, and no reading from an address nobody configured
        self.assertEqual((Elsewhere.seen, self.slept), ([], []))

    def test_a_refused_redirect_names_the_host_and_nothing_else_of_the_address(self):
        token = "a-token-of-the-proxy"
        for status, address, said in (
                (307, f"https://someone:{token}@sign-in.test/login?meta={token}", "redirect (307 to sign-in.test)"),
                # urllib follows http, https and ftp only, and its own error quotes any other address in full
                (302, f"app://sign-in.test/login?meta={token}", "redirect (302 to sign-in.test)"),
                (302, f"http://[sign-in.test/login?meta={token}", "redirect (302)")):  # no address at all
            with self.subTest(address=address):
                Gateway.script = [(status, b"<html>", {"Location": address})]
                with self.assertRaises(Rejected) as caught:
                    self.client.read(b"png")
                self.assertIn(said, str(caught.exception))
                self.assertNotIn("login", str(caught.exception))
                self.assertNotIn(token, "".join(traceback.format_exception(caught.exception)))

    def test_the_last_error_is_raised_when_the_retries_run_out(self):
        Gateway.script = [self.error(429)] * 3
        with self.assertRaises(RateLimited) as caught:
            self.client.read(b"png")
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(len(Gateway.seen), 3)

    def test_what_will_not_change_is_not_retried(self):
        for status, kind in ((400, Rejected), (401, Unauthorized), (403, Unauthorized), (413, Rejected)):
            Gateway.script, Gateway.seen = [self.error(status, "nope")], []
            with self.assertRaises(kind):
                self.client.read(b"png")
            self.assertEqual(len(Gateway.seen), 1, status)
        self.assertEqual(self.slept, [])

    def test_a_gateway_that_cannot_answer_is_unavailable(self):
        for status in (502, 504, 524):
            Gateway.script = [self.error(status)] * 3
            with self.assertRaises(Unavailable):
                self.client.read(b"png")

    def test_no_connection_is_unavailable_and_retried(self):
        dead = OcrClient("http://127.0.0.1:9", "key", timeout=1, max_retries=1, sleep=self.slept.append)
        with self.assertRaises(Unavailable) as caught:
            dead.read(b"png")
        self.assertIsNone(caught.exception.status)
        self.assertEqual(len(self.slept), 1)

    def test_an_answer_cut_off_on_its_way_is_no_answer(self):
        cut = (b"HTTP/1.0 200 OK\r\nContent-Length: 500\r\n\r\n" + b'{"choices"',  # less than it promised
               b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n40\r\n" + b'{"choices"',
               b"not HTTP at all\r\n\r\n")
        for raw in cut:
            with self.subTest(raw=raw):
                Gateway.script, Gateway.seen = [(None, raw, {})] * 3, []
                self.slept.clear()
                with self.assertRaises(Unavailable) as caught:
                    self.client.read(b"png")
                self.assertIsNone(caught.exception.status)
                self.assertEqual((len(Gateway.seen), len(self.slept)), (3, 2))  # asked again, like with no connection
        Gateway.script = [(None, cut[0], {}), (200, file_answer(file_page(1)), {})]
        self.assertEqual(len(self.client.read_file(b"%PDF-").pages), 1)  # and the next try can be the one that works

    def test_a_network_that_fails_while_the_answer_is_read_is_no_answer(self):
        class Reply:
            def __enter__(self):
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self):
                raise OSError(errno.ENETDOWN, "Network is down")  # not a ConnectionError, and outside of URLError

        with mock.patch.object(self.client.opener, "open", return_value=Reply()), self.assertRaises(Unavailable):
            self.client.read(b"png")
        self.assertEqual(len(self.slept), 2)

    def test_a_body_that_is_not_the_result_is_invalid(self):
        for body in (b"<html>", {"choices": []}, completion({"text": "x"}),
                     {"choices": [{"message": {"content": "not json"}}]}):
            Gateway.script = [(200, body, {})]
            with self.assertRaises(InvalidResponse):
                self.client.read(b"png")

    def test_a_cut_off_reading_is_flagged(self):
        Gateway.script = [(200, completion(finish="length"), {})]
        self.assertTrue(self.client.read(b"png").truncated)

    def test_a_file_is_sent_whole_with_its_options_where_the_gateway_keeps_them(self):
        Gateway.script = [(200, file_answer(file_page(1)), {})] * 2
        self.client.read_file(b"%PDF-", task="markdown", dpi=300)
        self.client.read_file(b"\x89PNG", "image/png")
        (path, headers, pdf), (_, _, image) = Gateway.seen
        self.assertEqual(path, "/v1/ocr")
        self.assertEqual((headers["authorization"], headers["cf-access-client-id"]), ("Bearer key", "id"))
        # an option outside of extra_body is dropped by the gateway without a word: docs/en/api.md
        self.assertEqual(pdf, {"model": "pp-ocr", "extra_body": {"task": "markdown", "dpi": 300}, "document": {
            "type": "document_url",
            "document_url": "data:application/pdf;base64," + base64.b64encode(b"%PDF-").decode()}})
        self.assertEqual(image, {"model": "pp-ocr", "extra_body": {"task": "text", "dpi": 200}, "document": {
            "type": "image_url", "image_url": "data:image/png;base64," + base64.b64encode(b"\x89PNG").decode()}})

    def test_the_pages_of_a_file_are_typed(self):
        disputed = {"page": 2, "line_id": "p2-l1", "reason": "readers_disagree", "alternatives": [
            {"text": "230", "source": "pp_ocrv6"}, {"text": "280", "source": "sikadeer_flash"}]}
        doubtful = {"page": 2, "line_id": "p2-l2", "reason": "low_confidence", "alternatives": []}
        Gateway.script = [(200, file_answer(
            file_page(1, file_line("p1-l1", "\u91cd\u91cf")),
            file_page(2, file_line("p2-l1", "230", review=True, status="review"),
                      file_line("p2-l2", "kg", review=True, confidence=None, status=None),
                      rotation=90, width=2339, height=1654),
            review=[disputed, doubtful]), {})]
        self.assertEqual(self.client.read_file(b"%PDF-"), Document(model="hybrid-ocr", pages=(
            Page(page=1, width=1654, height=2339, rotation=0, text="\u91cd\u91cf", review=False, lines=(
                DocumentLine("\u91cd\u91cf", 0.93, (37, 142, 544, 199), False, ()),)),
            Page(page=2, width=2339, height=1654, rotation=90, text="230\nkg", review=False, lines=(
                DocumentLine("230", 0.93, (37, 142, 544, 199), True, ("230", "280"), "review"),
                DocumentLine("kg", None, (37, 142, 544, 199), True, ()))))))

    def test_a_gateway_that_gives_no_status_yet_is_read_all_the_same(self):
        line = file_line("p1-l1", "230")
        self.assertNotIn("status", line)
        Gateway.script = [(200, file_answer(file_page(1, line, {**line, "status": "resolved"})), {})]
        page, = self.client.read_file(b"%PDF-").pages
        self.assertEqual([line.status for line in page.lines], [None, "resolved"])

    def test_a_page_is_for_a_person_when_no_line_can_say_so(self):
        whole = {"line_id": None, "reason": "readers_disagree", "alternatives": [{"text": "1", "source": None}]}
        Gateway.script = [(200, file_answer(
            *(file_page(number) for number in (1, 2, 3, 4)), review=[{"page": 2, **whole}],
            warnings=[{"page": 3, "code": "truncated"}, {"page": 4, "code": "decoder_busy"}]), {})]
        pages = self.client.read_file(b"%PDF-").pages
        self.assertEqual([(page.review, page.lines) for page in pages], [(False, ()), (True, ()), (True, ()), (False, ())])

    def test_what_the_service_builds_is_what_the_client_reads(self):
        line = {"text": "230", "confidence": 0.9, "bbox": [1, 2, 3, 4], "status": "review",
                "readings": {"pp_ocrv6": {"text": "230"}, "sikadeer_flash": {"text": "280"}}}
        read = {"width": 100, "height": 50, "engine": "hybrid-ocr", "text": "\u27e6230|280\u27e7", "lines": [line]}
        full = {"width": 100, "height": 50, "engine": "sikadeer-ocr", "text": "\u27e61|7\u27e7", "stop": "loop"}
        single = {**read, "engine": "pp-ocr", "text": "230", "lines": [{"text": "230", "confidence": 0.9, "bbox": [1, 2, 3, 4]}]}
        for result, task, page in (
                (read, "text", Page(1, 100, 50, 0, "230", (
                    DocumentLine("230", 0.9, (1, 2, 3, 4), True, ("230", "280"), "review"),), False)),
                (single, "text", Page(1, 100, 50, 0, "230", (DocumentLine("230", 0.9, (1, 2, 3, 4), False, ()),), False)),
                (full, "text", Page(1, 100, 50, 0, "1", (), True)),
                ({**full, "text": '{"fields": []}'}, "kv", Page(1, 100, 50, 0, "", (), True))):  # kv has no text
            Gateway.script = [(200, document.ocr([result], "application/pdf", b"%PDF-", task), {})]
            self.assertEqual(self.client.read_file(b"%PDF-", task=task), Document(result["engine"], (page,)))

    def test_a_file_is_retried_and_refused_like_an_image(self):
        Gateway.script = [self.error(429, headers={"llm_provider-retry-after": "7"}), self.error(503),
                          (200, file_answer(file_page(1)), {})]
        self.client.read_file(b"%PDF-")
        self.assertEqual(self.slept, [7.0, 2.0])
        self.assertEqual({path for path, _, _ in Gateway.seen}, {"/v1/ocr"})
        for status, kind in ((413, Rejected), (415, Rejected), (422, Rejected), (401, Unauthorized)):
            Gateway.script, Gateway.seen = [self.error(status)], []
            with self.assertRaises(kind) as caught:
                self.client.read_file(b"%PDF-")
            self.assertEqual((caught.exception.status, len(Gateway.seen)), (status, 1))

    def test_an_answer_that_is_not_the_document_is_invalid_and_not_quoted(self):
        good = file_line("p1-l1", SECRET)
        entry = {"page": 1, "line_id": "p1-l1", "reason": "readers_disagree", "alternatives": []}
        page = file_page(1, good)
        answers = [
            b"<html>" + SECRET.encode(), [], SECRET, completion(), file_answer(), {**file_answer(), "pages": [SECRET]},
            {**file_answer(page), "schema": "document.v2"}, {**file_answer(page), "pages": SECRET},
            {**file_answer(page), "model": None}, {**file_answer(page), "review": None},
            {**file_answer(page), "warnings": [SECRET]}, file_answer({**page, "status": "failed", "text": None}),
            *(file_answer({name: value for name, value in page.items() if name != left}) for left in page
              if left in ("page", "width", "height", "rotation", "text", "lines")),
            *(file_answer({**page, name: SECRET}) for name in ("page", "width", "height", "rotation", "lines")),
            *(file_answer({**page, "lines": [{**good, name: value}]}) for name, value in (
                ("text", None), ("confidence", SECRET), ("bbox", [1, 2, 3]), ("bbox", [1, 2, 3, SECRET]), ("bbox", SECRET),
                ("bbox", [1, 2, 3, float("inf")]), ("review", None), ("id", None), ("status", [SECRET]))),
            *(file_answer(page, review=[{**entry, name: value}]) for name, value in (
                ("page", None), ("line_id", 1), ("alternatives", [SECRET]), ("alternatives", [{"text": 1}]))),
        ]
        for body in answers:
            Gateway.script, Gateway.seen = [(200, body, {})], []
            with self.subTest(body=body), self.assertRaises(InvalidResponse) as caught:
                self.client.read_file(b"%PDF-")
            self.assertEqual(len(Gateway.seen), 1)
            self.assertNotIn(SECRET, "".join(traceback.format_exception(caught.exception)))
        self.assertEqual(self.slept, [])

    def test_every_error_is_a_gateway_error(self):
        for kind in (RateLimited, Unavailable, Untrusted, Unauthorized, Rejected, InvalidResponse):
            self.assertTrue(issubclass(kind, GatewayError))


EXTENSIONS = """
[req]
distinguished_name = name
[name]
[root]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectAltName = IP:127.0.0.1
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
[client]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = clientAuth
"""


def authority(folder: pathlib.Path, name: str) -> tuple[pathlib.Path, pathlib.Path]:
    """A root of its own and a certificate for 127.0.0.1 signed by it: (root, certificate with its key)."""
    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    (folder / "openssl.cnf").write_text(EXTENSIONS)
    for who in ("root", "server"):
        openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{name}-{who}.key")
    # -sha256: the openssl of macOS still signs with SHA-1 unless told otherwise, and Python refuses that
    openssl("req", "-x509", "-new", "-sha256", "-config", "openssl.cnf", "-extensions", "root", "-key", f"{name}-root.key",
            "-subj", f"/CN={name} root", "-days", "2", "-out", f"{name}-root.pem")
    openssl("req", "-new", "-config", "openssl.cnf", "-key", f"{name}-server.key", "-subj", f"/CN={name} server",
            "-out", f"{name}-server.csr")
    openssl("x509", "-req", "-sha256", "-in", f"{name}-server.csr", "-CA", f"{name}-root.pem", "-CAkey", f"{name}-root.key",
            "-set_serial", "1", "-days", "2", "-extfile", "openssl.cnf", "-extensions", "server",
            "-out", f"{name}-server.pem")
    both = folder / f"{name}.pem"
    both.write_text((folder / f"{name}-server.pem").read_text() + (folder / f"{name}-server.key").read_text())
    return folder / f"{name}-root.pem", both


def caller(folder: pathlib.Path, ca: str, name: str) -> tuple[pathlib.Path, pathlib.Path]:
    """A certificate for a caller, signed by the root `ca` that authority() made in `folder`: (certificate, key)."""
    def openssl(*args: str) -> None:
        subprocess.run(["openssl", *args], cwd=folder, check=True, capture_output=True)

    openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", f"{name}.key")
    openssl("req", "-new", "-config", "openssl.cnf", "-key", f"{name}.key", "-subj", f"/CN={name}", "-out", f"{name}.csr")
    openssl("x509", "-req", "-sha256", "-in", f"{name}.csr", "-CA", f"{ca}-root.pem", "-CAkey", f"{ca}-root.key",
            "-set_serial", "2", "-days", "2", "-extfile", "openssl.cnf", "-extensions", "client", "-out", f"{name}.pem")
    return folder / f"{name}.pem", folder / f"{name}.key"


def serve(case: type[unittest.TestCase], certificate: pathlib.Path, callers: pathlib.Path | None = None) -> str:
    """The address of a Gateway behind that certificate, up until the tests of `case` are done. With `callers`, a
    root, it answers only who shows a certificate signed by it."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    server.handle_error = lambda request, client_address: None  # a refused handshake is what is tested
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate)
    if callers:
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(callers)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    case.addClassCleanup(server.server_close)
    case.addClassCleanup(server.shutdown)
    return f"https://127.0.0.1:{server.server_port}"


class Tls(unittest.TestCase):
    """The gateway behind its own authority, and a firewall that answers in its place with a certificate of the
    company's authority. SSL_CERT_FILE stands for the certificates the computer trusts."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.root, ours = authority(pathlib.Path(folder.name), "gateway")
        cls.company, theirs = authority(pathlib.Path(folder.name), "company")
        cls.gateway, cls.firewall = serve(cls, ours), serve(cls, theirs)

    def setUp(self):
        Gateway.script, Gateway.seen = [(200, completion(), {})], []
        self.slept = []

    def read(self, url, trusted, **options):
        # a client loads the certificates the computer trusts when it is made, so it is made in here
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(trusted)}):
            return OcrClient(url, "key", timeout=5, max_retries=2, sleep=self.slept.append, **options).read(b"png")

    def test_the_root_given_is_enough(self):
        self.assertEqual(self.read(self.gateway, self.company, ca_file=self.root).text, RESULT["text"])

    def test_a_firewall_the_computer_trusts_reads_the_page_without_ca_file(self):
        self.read(self.firewall, self.company)
        self.assertEqual(Gateway.seen[0][1]["authorization"], "Bearer key")

    def test_with_ca_file_it_gets_nothing(self):
        with self.assertRaises(Untrusted) as caught:
            self.read(self.firewall, self.company, ca_file=self.root)
        self.assertIsNone(caught.exception.status)
        self.assertEqual((Gateway.seen, self.slept), ([], []))  # neither key nor page was sent, and no retry

    def test_an_unknown_root_is_untrusted_not_unavailable(self):
        with self.assertRaises(Untrusted):
            self.read(self.gateway, self.company)
        self.assertEqual((Gateway.seen, self.slept), ([], []))

    def test_a_root_without_tls_is_refused(self):
        with self.assertRaises(ValueError):
            OcrClient("http://ocr.example.org", "key", ca_file=self.root)


class ClientCertificates(unittest.TestCase):
    """A gateway that answers only callers with a certificate of its client authority (mutual TLS)."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        folder = pathlib.Path(temporary.name)
        cls.root, ours = authority(folder, "gateway")
        callers, _ = authority(folder, "callers")
        authority(folder, "strangers")
        cls.certificate, cls.key = caller(folder, "callers", "alice")
        cls.stranger = caller(folder, "strangers", "mallory")
        cls.both = folder / "alice-both.pem"
        cls.both.write_text(cls.certificate.read_text() + cls.key.read_text())
        cls.gateway = serve(cls, ours, callers)

    def setUp(self):
        Gateway.script, Gateway.seen = [(200, completion(), {})], []
        self.slept = []

    def read(self, **options):
        return OcrClient(self.gateway, "key", timeout=5, max_retries=2, sleep=self.slept.append, ca_file=self.root,
                         **options).read(b"png")

    def refused(self, **options):
        with self.assertRaises(Unauthorized) as caught:
            self.read(**options)
        self.assertIn("client certificate", str(caught.exception))
        self.assertEqual((caught.exception.status, Gateway.seen, self.slept), (None, [], []))  # and no retry

    def test_a_certificate_of_the_client_authority_is_let_in(self):
        self.assertEqual(self.read(client_cert=self.certificate, client_key=self.key).text, RESULT["text"])

    def test_one_file_with_both_will_do(self):
        self.assertEqual(self.read(client_cert=self.both).text, RESULT["text"])

    def test_without_one_the_call_is_refused(self):
        self.refused()

    def test_one_from_somebody_else_is_refused(self):
        self.refused(client_cert=self.stranger[0], client_key=self.stranger[1])

    def test_the_reason_is_not_lost_with_a_large_page(self):
        # the gateway closes while the page is still on its way, and what it said goes with the connection
        with self.assertRaises(Unauthorized):
            OcrClient(self.gateway, "key", timeout=5, max_retries=2, sleep=self.slept.append,
                      ca_file=self.root).read(b"x" * 8_000_000)
        self.assertEqual((Gateway.seen, self.slept), ([], []))

    def test_the_reason_is_not_lost_when_the_gateway_is_faster(self):
        # it has closed before the first byte of the request, which is what happens now and then on a busy computer
        connect = http.client.HTTPSConnection.connect

        def late(connection):
            connect(connection)
            time.sleep(0.1)

        with mock.patch.object(http.client.HTTPSConnection, "connect", late):
            self.refused()
            self.refused(client_cert=self.stranger[0], client_key=self.stranger[1])

    def test_a_connection_that_breaks_for_another_reason_is_retried(self):
        send, broken = http.client.HTTPSConnection.send, [BrokenPipeError(), ConnectionResetError()]

        def breaks(connection, data):
            if broken and not isinstance(connection, ocr._Listener):
                raise broken.pop()
            send(connection, data)

        with mock.patch.object(http.client.HTTPSConnection, "send", breaks), mock.patch.object(ocr, "ALERT_WAIT", 0.1):
            self.assertEqual(self.read(client_cert=self.both).text, RESULT["text"])
        self.assertEqual((len(Gateway.seen), len(self.slept)), (1, 2))  # the questions in between sent nothing

    def test_a_certificate_without_tls_is_refused(self):
        with self.assertRaises(ValueError):
            OcrClient("http://ocr.example.org", "key", client_cert=self.both)

    def test_a_key_without_its_certificate_is_refused(self):
        with self.assertRaises(ValueError):
            OcrClient("https://ocr.example.org", "key", client_key=self.key)


if __name__ == "__main__":
    unittest.main()
