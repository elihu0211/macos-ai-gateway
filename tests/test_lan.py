"""scripts/lan.sh、deploy/Caddyfile 與 `lan` LaunchAgent。

Caddy 是真的（沒裝就略過那幾項），只監聽 loopback；閘道是回報收到內容的替身。CA 產生在暫存資料夾，不動本機的信任區。
"""
import http.server
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = "/v1/documents/doc_0123456789abcdef01234567"


class Gateway(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"path": self.path, "forwarded": self.headers.get_all("X-Forwarded-For")}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


def trusting(ca=None):
    """驗憑證的用戶端。ca 為 None 時只信任系統的 CA。"""
    context = ssl.create_default_context(cafile=None if ca is None else str(ca))
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def free_port():
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


class Tree(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root, self.settings = self.tmp / "server", self.tmp / "settings.env"
        for name in ("scripts/env.sh", "scripts/lan.sh", "scripts/service.sh", "config/defaults.env", "config/jobs.env", "deploy/Caddyfile",
                     "lib/aigw/__init__.py", "lib/aigw/settings.py"):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, target)
        python = self.root / "var/bin/python3"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester",
                    "SETTINGS_FILE": str(self.settings), "LOG_DIR": str(self.tmp / "logs")}

    def configure(self, **values):
        self.settings.write_text("".join(f"{name}='{value}'\n" for name, value in values.items()))

    def script(self, *args):
        return subprocess.run(["/bin/bash", *args], env=self.env, capture_output=True, text=True, timeout=60)


class Settings(Tree):
    def test_nothing_runs_without_an_address(self):
        self.configure()
        done = self.script(str(self.root / "scripts/lan.sh"))
        self.assertIn("set LAN_ADDRESS", done.stderr)
        self.assertNotEqual(done.returncode, 0)

    def test_a_value_that_cannot_be_used_is_refused(self):
        for name, value in (("LAN_ADDRESS", "0.0.0.0"), ("LAN_ADDRESS", "server.local"), ("LAN_ALLOW", "everyone")):
            self.configure(**{"LAN_ADDRESS": "127.0.0.1", name: value})
            done = self.script(str(self.root / "scripts/lan.sh"), "--check")
            self.assertIn(name, done.stderr)
            self.assertNotEqual(done.returncode, 0)


class Service(Tree):
    def test_the_job_follows_the_setting(self):
        agents, bifrost = self.tmp / "agents", self.root / "var/bifrost-http"
        bifrost.parent.mkdir(parents=True, exist_ok=True)
        bifrost.write_text("#!/bin/bash\n")
        bifrost.chmod(0o755)
        # 不載入任何東西。env.sh 把 ~/.local/bin 放在 /bin 前面，替身放在那裡
        stub = self.tmp / ".local/bin/launchctl"
        stub.parent.mkdir(parents=True)
        stub.write_text('#!/bin/bash\n[ "$1" != print ]\n')
        stub.chmod(0o755)
        service = self.root / "scripts/service.sh"
        self.env["AGENT_DIR"] = str(agents)
        for settings, expected in ((dict(LAN_ADDRESS="127.0.0.1"), True), ({}, False)):
            self.configure(**settings)
            done = self.script(str(service), "install")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual((agents / "local.macos-ai-gateway.lan.plist").exists(), expected)


@unittest.skipUnless(shutil.which("caddy"), "caddy is not installed")
class Entry(Tree):
    def setUp(self):
        super().setUp()
        self.gateway = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.addCleanup(self.gateway.server_close)
        self.addCleanup(self.gateway.shutdown)

    def start(self, **values):
        self.port = free_port()
        self.configure(LAN_ADDRESS="127.0.0.1", LAN_PORT=self.port, GATEWAY_PORT=self.gateway.server_address[1], **values)
        log = (self.tmp / "caddy.log").open("w")
        process = subprocess.Popen(["/bin/bash", str(self.root / "scripts/lan.sh")], env=self.env, stdout=log, stderr=log)
        self.addCleanup(log.close)
        self.addCleanup(process.wait, 30)
        self.addCleanup(process.terminate)
        self.ca = self.tmp / "caddy/pki/authorities/local/root.crt"
        # 埠一開就連得上，但憑證可能還在簽發：等到握手成功
        for _ in range(200):
            try:
                context = trusting(self.ca)
                with socket.create_connection(("127.0.0.1", self.port), 1) as plain:
                    context.wrap_socket(plain, server_hostname="127.0.0.1").close()
                return
            except OSError:  # ssl.SSLError 也是
                time.sleep(0.1)
        self.fail((self.tmp / "caddy.log").read_text())

    def get(self, path, context=None, headers={}):
        context = context or trusting(self.ca)
        request = urllib.request.Request(f"https://127.0.0.1:{self.port}{path}", headers=headers)
        try:
            with urllib.request.urlopen(request, context=context, timeout=10) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, None

    def test_calls_pass_and_nothing_else_does(self):
        self.start()
        for path in ("/v1/models", "/v1/chat/completions", DOC, DOC + "/events", "/health/liveliness"):
            self.assertEqual(self.get(path)[0], 200, path)
        for path in ("/ui", "/key/generate", "/health/readiness", "/v1/documents/../ui", DOC + "/../../../ui",
                     "/openai/../v1/models", "/key/info/../../v1/models", "/openai/%2e%2e/v1/models", "//v1/models"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_the_certificate_is_checked_against_the_internal_ca(self):
        self.start()
        with self.assertRaises(urllib.error.URLError) as caught:
            self.get("/v1/models", context=trusting())
        self.assertIsInstance(caught.exception.reason, ssl.SSLCertVerificationError)

    def test_nothing_older_than_tls_1_3_gets_in(self):
        self.start()
        old = trusting(self.ca)
        old.maximum_version = ssl.TLSVersion.TLSv1_2
        with self.assertRaises((urllib.error.URLError, ssl.SSLError, ConnectionError)):
            self.get("/v1/models", context=old)

    def test_the_gateway_is_told_the_real_source_only(self):
        self.start()
        forged = {"X-Forwarded-For": "203.0.113.9"}
        body = self.get("/v1/models", headers=forged)[1]
        assert body
        self.assertEqual(body["forwarded"], ["127.0.0.1"])

    def test_a_source_outside_the_allowed_networks_is_refused(self):
        self.start(LAN_ALLOW="192.0.2.0/24")
        self.assertEqual(self.get("/v1/models")[0], 404)

    def test_with_a_client_ca_only_its_certificates_get_in(self):
        def openssl(*args):
            subprocess.run(["openssl", *args], cwd=self.tmp, check=True, capture_output=True)

        key = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
        openssl("req", "-x509", *key, "-keyout", "ca.key", "-out", "ca.crt", "-days", "1", "-subj", "/CN=test ca")
        openssl("req", *key, "-keyout", "client.key", "-out", "client.csr", "-subj", "/CN=caller")
        (self.tmp / "client.ext").write_text("extendedKeyUsage=clientAuth\n")
        openssl("x509", "-req", "-in", "client.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
                "-out", "client.crt", "-days", "1", "-extfile", "client.ext")
        self.start(LAN_CLIENT_CA=str(self.tmp / "ca.crt"))
        with self.assertRaises((urllib.error.URLError, ssl.SSLError, ConnectionError)):
            self.get("/v1/models")
        context = trusting(self.ca)
        context.load_cert_chain(self.tmp / "client.crt", self.tmp / "client.key")
        self.assertEqual(self.get("/v1/models", context=context)[0], 200)


if __name__ == "__main__":
    unittest.main()
