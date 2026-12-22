"""The root certificate of the bundled Caddy: the script that prints its fingerprint, and the examples that trust
nothing else when they are given it. The client library has the same tests in test_client.py."""
import hashlib
import importlib.util
import os
import pathlib
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_client import Gateway, authority, caller, completion, serve  # noqa: E402

DOCUMENTS = ROOT / "services/ocr/examples/documents.py"
REDACT = ROOT / "services/redact/examples/redact.py"


def load(path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(f"example_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Fingerprint(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = pathlib.Path(folder.name)

    def run_script(self):
        return subprocess.run(["bash", str(ROOT / "scripts/ca-fingerprint.sh")], capture_output=True, text=True, timeout=30,
                              env={"PATH": os.environ["PATH"], "HOME": str(self.home), "USER": "tester",
                                   "SETTINGS_FILE": str(self.home / "none")})

    def test_it_is_the_one_of_caddys_root(self):
        root, _ = authority(self.home, "caddy")
        place = self.home / "Library/Application Support/Caddy/pki/authorities/local/root.crt"
        place.parent.mkdir(parents=True)
        place.write_bytes(root.read_bytes())
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        digest = hashlib.sha256(ssl.PEM_cert_to_DER_cert(root.read_text())).hexdigest().upper()
        self.assertEqual(done.stdout.strip().rpartition("=")[2].replace(":", ""), digest)

    def test_without_a_root_it_says_where_one_comes_from(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROXY_HOSTNAME", done.stderr)


class Examples(unittest.TestCase):
    """SSL_CERT_FILE stands for the certificates the computer trusts, the company's own among them."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        root, ours = authority(pathlib.Path(folder.name), "gateway")
        company, theirs = authority(pathlib.Path(folder.name), "company")
        cls.root, cls.company = str(root), str(company)
        cls.gateway, cls.firewall = serve(cls, ours), serve(cls, theirs)
        documents, redact = load(DOCUMENTS), load(REDACT)
        cls.calls = {
            "documents.py": lambda url, ca: documents.Client(url, "key", ca).json("POST", "/v1/documents", b"{}"),
            "redact.py": lambda url, ca: redact.ask(url, "key", {}, ca)}

    def setUp(self):
        Gateway.seen = []
        # urllib keeps the certificates it loaded for its first call: start each test without them
        for patch in (mock.patch.dict(os.environ, {"SSL_CERT_FILE": self.company}),
                      mock.patch("urllib.request._opener", None)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_root_given_is_enough(self):
        for name, call in self.calls.items():
            with self.subTest(name):
                Gateway.script = [(200, completion({"ok": True}), {})]
                self.assertTrue(call(self.gateway, self.root))

    def test_a_firewall_the_computer_trusts_gets_nothing(self):
        for name, call in self.calls.items():
            with self.subTest(name):
                Gateway.script = [(200, completion({"ok": True}), {})]
                with self.assertRaises(SystemExit) as caught:
                    call(self.firewall, self.root)
                self.assertIn("did not verify", str(caught.exception.code))
                self.assertEqual(Gateway.seen, [])

    def test_a_root_without_tls_is_refused(self):
        for script, arguments in ((DOCUMENTS, ["--base"]), (REDACT, ["--dry-run", "--url"])):
            with self.subTest(script.name):
                done = subprocess.run([sys.executable, str(script), "scan.png", "--ca-file", self.root, *arguments,
                                       "http://ocr.example.org"], capture_output=True, text=True, timeout=30,
                                      env={**os.environ, "OCR_API_KEY": "key"})
                self.assertEqual(done.returncode, 2, done.stderr)
                self.assertIn("https://", done.stderr)


class ExamplesWithClientCertificate(unittest.TestCase):
    """A gateway that asks for a certificate of the caller: the examples take one, and say when it is refused."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        folder = pathlib.Path(temporary.name)
        root, ours = authority(folder, "gateway")
        callers, _ = authority(folder, "callers")
        cls.root = str(root)
        cls.certificate, cls.key = map(str, caller(folder, "callers", "alice"))
        cls.gateway = serve(cls, ours, callers)
        documents, redact = load(DOCUMENTS), load(REDACT)
        cls.calls = {
            "documents.py": lambda url, ca, *own: documents.Client(url, "key", ca, *own).json("POST", "/v1/documents", b"{}"),
            "redact.py": lambda url, ca, *own: redact.ask(url, "key", {}, ca, *own)}

    def setUp(self):
        Gateway.seen = []

    def test_with_its_certificate_the_caller_is_answered(self):
        for name, call in self.calls.items():
            with self.subTest(name):
                Gateway.script = [(200, completion({"ok": True}), {})]
                self.assertTrue(call(self.gateway, self.root, self.certificate, self.key))

    def test_without_one_they_say_why(self):
        for name, call in self.calls.items():
            with self.subTest(name), self.assertRaises(SystemExit) as caught:
                call(self.gateway, self.root)
            self.assertIn("client certificate", str(caught.exception.code))
        self.assertEqual(Gateway.seen, [])


if __name__ == "__main__":
    unittest.main()
