import http.server
import json
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from typing import Any
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "clients" / "python" / "src"))

from aigw_client import (GatewayError, InvalidResponse, OcrClient, RateLimited, Rejected, Unauthorized,  # noqa: E402
                         Unavailable, Untrusted)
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


def completion(result=RESULT, finish="stop"):
    return {"choices": [{"message": {"content": json.dumps(result)}, "finish_reason": finish}]}


class Gateway(http.server.BaseHTTPRequestHandler):
    """Answers from `script`, one reply per call: (status, body, headers)."""

    script: list = []
    seen: list = []

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        Gateway.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, json.loads(self.rfile.read(length))))
        status, body, headers = Gateway.script.pop(0)
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Client(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Gateway.script, Gateway.seen = [], []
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

    def test_a_body_that_is_not_the_result_is_invalid(self):
        for body in (b"<html>", {"choices": []}, completion({"text": "x"}),
                     {"choices": [{"message": {"content": "not json"}}]}):
            Gateway.script = [(200, body, {})]
            with self.assertRaises(InvalidResponse):
                self.client.read(b"png")

    def test_a_cut_off_reading_is_flagged(self):
        Gateway.script = [(200, completion(finish="length"), {})]
        self.assertTrue(self.client.read(b"png").truncated)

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
        # urllib keeps the certificates it loaded for its first call: start each test without them
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(trusted)}), mock.patch("urllib.request._opener", None):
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

    def test_a_certificate_without_tls_is_refused(self):
        with self.assertRaises(ValueError):
            OcrClient("http://ocr.example.org", "key", client_cert=self.both)

    def test_a_key_without_its_certificate_is_refused(self):
        with self.assertRaises(ValueError):
            OcrClient("https://ocr.example.org", "key", client_key=self.key)


if __name__ == "__main__":
    unittest.main()
