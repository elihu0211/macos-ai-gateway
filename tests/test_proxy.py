"""scripts/proxy.sh with the real Caddy: who gets through when the proxy asks for client certificates, and
scripts/client-cert.sh, which signs them. Everything is in a temporary folder, so that Caddy makes its authority
there and not in the user's. What needs Caddy is skipped where it is not installed."""
import http.server
import json
import os
import pathlib
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "clients" / "python" / "src")]

from aigw_client import OcrClient, Unauthorized  # noqa: E402
from test_client import RESULT, completion  # noqa: E402

CADDY = shutil.which("caddy") or shutil.which("caddy", path="/opt/homebrew/bin")


class Behind(http.server.BaseHTTPRequestHandler):
    """Stands for the gateway behind the proxy."""

    def reply(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(b"gateway")

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(json.dumps(completion()).encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Repository(unittest.TestCase):
    """A copy of what the two scripts read, under a folder with a space in its name, as the real one has."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name) / "a folder"
        for name in ("scripts/env.sh", "scripts/proxy.sh", "scripts/client-cert.sh", "config/defaults.env",
                     "deploy/Caddyfile"):
            target = self.folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, target)
        python = self.folder / "gateway/.venv/bin/python"  # what checks the settings before a start
        python.parent.mkdir(parents=True)
        python.write_text("#!/bin/sh\nexit 0\n")
        python.chmod(0o755)
        self.settings = self.folder / "settings/settings.env"
        self.authority = self.settings.parent / "client-ca"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.folder), "USER": "tester",
                    "SETTINGS_FILE": str(self.settings)}

    def script(self, name: str, *arguments: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(self.folder / "scripts" / name), *arguments], cwd=self.folder,
                              env={**self.env, **extra}, capture_output=True, text=True, timeout=60)

    def openssl(self, *arguments: str) -> str:
        return subprocess.run(["openssl", *arguments], cwd=self.folder, check=True, capture_output=True,
                              text=True).stdout

    def request(self, name: str, *extra: str, tool: str = "openssl", named: bool = True) -> None:
        """A key and a certificate request, with the command of docs/en/deploy-server.md."""
        curve = ["-pkeyopt", "ec_paramgen_curve:prime256v1"] + (["-pkeyopt", "ec_param_enc:named_curve"] if named else [])
        subprocess.run([tool, "req", "-newkey", "ec", *curve, "-nodes", "-subj", f"/CN={name}", "-keyout",
                        f"{name}.key", "-out", f"{name}.csr", *extra], cwd=self.folder, check=True, capture_output=True)

    def signed(self, name: str, *arguments: str) -> str:
        done = self.script("client-cert.sh", "sign", f"{name}.csr", *arguments)
        self.assertEqual(done.returncode, 0, done.stderr)
        (self.folder / f"{name}.pem").write_text(done.stdout)
        return done.stderr


class Signing(Repository):
    def test_the_authority_is_made_once_and_its_key_is_private(self):
        self.request("alice")
        told = self.signed("alice")
        self.assertIn(f'PROXY_CLIENT_CA="{self.authority / "ca.pem"}"', told)
        self.assertIn("alice", told)  # whose certificate it is, for the one who signs
        first = (self.authority / "ca.pem").read_text()
        self.assertEqual((self.authority / "ca.key").stat().st_mode & 0o777, 0o600)
        self.request("bob")
        self.signed("bob")
        self.assertEqual((self.authority / "ca.pem").read_text(), first)
        self.openssl("verify", "-CAfile", str(self.authority / "ca.pem"), "alice.pem", "bob.pem")

    def test_a_certificate_only_identifies_a_caller_whatever_the_request_asks(self):
        self.request("mallory", "-addext", "basicConstraints=CA:TRUE", "-addext", "extendedKeyUsage=serverAuth")
        self.signed("mallory", "30")
        text = self.openssl("x509", "-in", "mallory.pem", "-noout", "-text")
        self.assertIn("CA:FALSE", text)
        self.assertNotIn("CA:TRUE", text)
        self.assertIn("TLS Web Client Authentication", text)
        self.assertNotIn("TLS Web Server Authentication", text)
        self.openssl("x509", "-in", "mallory.pem", "-checkend", str(29 * 86400), "-noout")
        with self.assertRaises(subprocess.CalledProcessError):
            self.openssl("x509", "-in", "mallory.pem", "-checkend", str(31 * 86400), "-noout")

    def test_a_key_the_proxy_would_not_take_is_refused_when_signing(self):
        """What the openssl of macOS makes unless told to name the curve."""
        self.request("old", tool="/usr/bin/openssl", named=False)
        if "Field Type" not in self.openssl("req", "-in", "old.csr", "-noout", "-text"):
            self.skipTest("this openssl names the curve by itself")
        done = self.script("client-cert.sh", "sign", "old.csr")
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("ec_param_enc:named_curve", done.stderr)

    def test_a_wrong_call_makes_nothing(self):
        for arguments in ((), ("sign",), ("sign", "none.csr"), ("new", "alice")):
            with self.subTest(arguments):
                self.assertEqual(self.script("client-cert.sh", *arguments).returncode, 1)
        (self.folder / "broken.csr").write_text("not a request")
        done = self.script("client-cert.sh", "sign", "broken.csr")
        self.assertEqual((done.returncode, done.stdout), (1, ""))

    def test_an_authority_that_is_missing_stops_the_proxy(self):
        """Starting without the check would open what was meant to be closed."""
        done = self.script("proxy.sh", PROXY_HOSTNAME="localhost", PROXY_CLIENT_CA=str(self.folder / "none.pem"),
                           PATH=f"{self.folder}/gateway/.venv/bin:{os.environ['PATH']}")
        self.assertEqual(done.returncode, 1)
        self.assertIn("PROXY_CLIENT_CA", done.stderr)


@unittest.skipUnless(CADDY, "caddy is not installed")
class Proxy(Repository):
    def setUp(self):
        super().setUp()
        behind = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Behind)
        threading.Thread(target=behind.serve_forever, daemon=True).start()
        self.addCleanup(behind.server_close)
        self.addCleanup(behind.shutdown)
        self.port = free_port()
        self.url = f"https://localhost:{self.port}"
        self.env.update(PROXY_HOSTNAME="localhost", PROXY_PORT=str(self.port), GATEWAY_PORT=str(behind.server_port))
        self.root = self.folder / "Library/Application Support/Caddy/pki/authorities/local/root.crt"

    def trusting_the_proxy(self) -> ssl.SSLContext:
        context = ssl.create_default_context(cafile=str(self.root))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def start(self, **extra: str) -> None:
        log = (self.folder / "caddy.log").open("w")
        self.addCleanup(log.close)
        proxy = subprocess.Popen(["bash", str(self.folder / "scripts/proxy.sh")], env={**self.env, **extra},
                                 stdout=log, stderr=log)
        self.addCleanup(proxy.wait, 20)
        self.addCleanup(proxy.terminate)
        for _ in range(200):
            self.assertIsNone(proxy.poll(), (self.folder / "caddy.log").read_text()[-2000:])
            try:
                context = self.trusting_the_proxy()
                with socket.create_connection(("localhost", self.port), 1) as raw:
                    context.wrap_socket(raw, server_hostname="localhost").close()
                return
            except OSError:
                time.sleep(0.1)
        self.fail((self.folder / "caddy.log").read_text()[-2000:])

    def get(self, certificate: str | None = None) -> bytes:
        context = self.trusting_the_proxy()
        if certificate:
            context.load_cert_chain(self.folder / f"{certificate}.pem", self.folder / f"{certificate}.key")
        with urllib.request.urlopen(f"{self.url}/health/liveliness", context=context, timeout=10) as reply:
            return reply.read()

    def test_without_the_setting_nobody_is_asked_for_a_certificate(self):
        self.start()
        self.assertEqual(self.get(), b"gateway")

    def test_what_the_openssl_of_macos_makes_gets_in(self):
        # env.sh looks here first: without Homebrew's openssl the script uses the system's
        (self.folder / "gateway/.venv/bin/openssl").symlink_to("/usr/bin/openssl")
        self.request("alice", tool="/usr/bin/openssl")
        self.signed("alice")
        self.start(PROXY_CLIENT_CA=str(self.authority / "ca.pem"))
        self.assertEqual(self.get("alice"), b"gateway")

    def test_with_it_only_who_has_a_certificate_of_the_authority_gets_in(self):
        self.request("alice")
        self.signed("alice")
        self.openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                     "-subj", "/CN=stranger", "-days", "2", "-keyout", "stranger.key", "-out", "stranger.pem")
        self.start(PROXY_CLIENT_CA=str(self.authority / "ca.pem"))
        self.assertEqual(self.get("alice"), b"gateway")
        for certificate in (None, "stranger"):
            with self.subTest(certificate), self.assertRaises(OSError):
                self.get(certificate)

        client = OcrClient(self.url, "key", timeout=10, max_retries=0, ca_file=self.root,
                           client_cert=self.folder / "alice.pem", client_key=self.folder / "alice.key")
        self.assertEqual(client.read(b"x" * 1_000_000).text, RESULT["text"])
        for size in (10, 8_000_000):
            with self.subTest(size=size), self.assertRaises(Unauthorized):
                OcrClient(self.url, "key", timeout=10, max_retries=0, ca_file=self.root).read(b"x" * size)


class Manual(unittest.TestCase):
    def test_what_signing_leaves_in_the_folder_does_not_stop_an_update(self):
        """update.sh refuses a folder with files git does not know, and the manual signs in that folder."""
        for name in ("client.csr", "client.pem", "client.key"):
            with self.subTest(name):
                self.assertEqual(subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode, 0)


if __name__ == "__main__":
    unittest.main()
