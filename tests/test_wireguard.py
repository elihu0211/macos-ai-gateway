"""scripts/wireguard.sh, scripts/wireguard_watch.py, their LaunchAgent and the template of the configuration.

`wireproxy`, `launchctl`, `security` and `curl` are stubs: no key is made, no tunnel is opened, and nothing on this Mac
is loaded or unloaded.
"""
import base64
import configparser
import importlib.util
import ipaddress
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy" / "wireproxy.example.conf"
PREFIX = "local.macos-ai-gateway."
KEY = base64.b64encode(bytes(range(32))).decode()  # the shape of a key, and nobody's

spec = importlib.util.spec_from_file_location("wireguard_watch", ROOT / "scripts" / "wireguard_watch.py")
assert spec and spec.loader
watch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch)

LAUNCHCTL = """#!/bin/bash
[ "$1" != print ] || exit 113
case "$1" in bootstrap) job="$(basename "$3" .plist)" ;; kickstart) job="${3##*/}" ;; *) job="${2##*/}" ;; esac
echo "$1 ${job#local.macos-ai-gateway.}" >>"$CALLS"
"""
# answers from the third call on, as a gateway that is still starting
CURL = """#!/bin/bash
echo curl >>"$CALLS"
[ "$(grep -c curl "$CALLS")" -ge 3 ]
"""
WIREPROXY = """#!/bin/bash
echo "wireproxy $*" >>"$CALLS"
printf '%s' "$WIREGUARD_PRIVATE_KEY" >"$GIVEN"
"""


class WireGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root, self.agents, self.calls = self.tmp / "server", self.tmp / "agents", self.tmp / "calls"
        self.settings, self.config, self.given = self.tmp / "settings.env", self.tmp / "wireproxy.conf", self.tmp / "given"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester", "AGENT_DIR": str(self.agents),
                    "SETTINGS_FILE": str(self.settings), "LOG_DIR": str(self.tmp / "logs"), "CALLS": str(self.calls),
                    "GIVEN": str(self.given)}
        for name in ("scripts/env.sh", "scripts/service.sh", "scripts/wireguard.sh", "config/defaults.env",
                     "scripts/wireguard_watch.py", "lib/aigw/__init__.py", "lib/aigw/settings.py"):
            self.write(self.root / name, (ROOT / name).read_text())
        self.write(self.root / "services/demo/service.env", "PORT=1\n")
        # env.sh puts this folder first in PATH
        for name, text in (("launchctl", LAUNCHCTL), ("curl", CURL), ("wireproxy", WIREPROXY), ("sleep", "#!/bin/bash\n"),
                           ("litellm", "#!/bin/bash\n"), ("python", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')):
            self.stub(name, text)
        self.keychain(KEY)
        self.config.write_text(TEMPLATE.read_text())
        self.calls.write_text("")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def stub(self, name, text):
        self.write(self.root / "gateway/.venv/bin" / name, text)

    def keychain(self, value):
        self.stub("security", f"#!/bin/bash\necho '{value}'\n" if value else "#!/bin/bash\nexit 44\n")

    def run_script(self, name, *arguments, code=0):
        done = subprocess.run(["bash", str(self.root / "scripts" / name), *arguments], env=self.env, capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def called(self):
        return self.calls.read_text().splitlines()

    def test_it_starts_once_the_gateway_answers_and_the_key_stays_out_of_the_arguments(self):
        output = self.run_script("wireguard.sh")
        *waited, started = self.called()
        self.assertEqual(waited, ["curl"] * 3)
        self.assertRegex(started, rf"^wireproxy -i 127\.0\.0\.1:\d+ -c {re.escape(str(self.config))}$")
        self.assertEqual(self.given.read_text(), KEY)
        self.assertNotIn(KEY, output)

    def test_check_only_reads_the_configuration(self):
        self.run_script("wireguard.sh", "--check")
        self.assertEqual(self.called(), [f"wireproxy -n -c {self.config}"])

    def test_what_is_missing_is_named_and_nothing_starts(self):
        def refused(word):
            output = self.run_script("wireguard.sh", code=1)
            self.assertIn(word, output)
            self.assertEqual(self.called(), [])
            return output

        self.keychain("")
        refused("WIREGUARD_PRIVATE_KEY from the Keychain")
        self.keychain(KEY[:-2])
        self.assertNotIn(KEY[:-2], refused("not a WireGuard key"))  # wireproxy would write it to the log
        self.keychain(KEY)
        self.config.write_text(TEMPLATE.read_text().replace("$WIREGUARD_PRIVATE_KEY", KEY))
        self.assertNotIn(KEY, refused("belongs in the Keychain"))
        self.config.unlink()
        refused("deploy/wireproxy.example.conf")
        self.assertIn("usage", self.run_script("wireguard.sh", "--chek", code=1))

    def test_the_job_is_there_only_when_the_setting_says_true(self):
        job = self.agents / f"{PREFIX}wireguard.plist"
        for text, there in (("", False), ("WIREGUARD=true\n", True), ("WIREGUARD=false\n", False)):
            with self.subTest(settings=text):
                self.settings.write_text(text)
                self.run_script("service.sh", "install")
                self.assertEqual((job.exists(), "wireguard" in self.run_script("service.sh", "status")), (there, there))
                if there:
                    loaded = plistlib.loads(job.read_bytes())
                    self.assertEqual(loaded["ProgramArguments"], ["/bin/bash", str(self.root / "scripts/wireguard.sh")])
                    self.assertTrue(loaded["RunAtLoad"] and loaded["KeepAlive"])

    def test_a_restart_takes_it_after_the_gateway(self):
        self.settings.write_text("WIREGUARD=true\n")
        self.run_script("service.sh", "restart")
        self.assertEqual(self.called(), ["kickstart demo", "kickstart gateway", "kickstart wireguard"])

    def test_the_template_leads_to_the_gateway_on_loopback_and_nowhere_else(self):
        found = configparser.ConfigParser(interpolation=None)
        found.read_string(TEMPLATE.read_text())
        self.assertEqual(found.sections(), ["Interface", "Peer", "TCPServerTunnel"])  # no proxy into this network
        self.assertEqual(dict(found["TCPServerTunnel"]), {"listenport": "4000", "target": "127.0.0.1:4000"})
        self.assertEqual(found["Interface"]["PrivateKey"], "$WIREGUARD_PRIVATE_KEY")
        self.assertNotIn("ListenPort", found["Interface"])
        self.assertEqual(found["Peer"]["PersistentKeepalive"], "25")
        # values for documentation only, in a public repository
        self.assertRegex(found["Peer"]["PublicKey"], r"^<.+>$")
        self.assertRegex(found["Peer"]["Endpoint"], r"^<.+>:\d+$")
        for address in (found["Interface"]["Address"], found["Peer"]["AllowedIPs"]):
            network = ipaddress.IPv4Network(address)
            self.assertEqual(network.prefixlen, 32)
            self.assertTrue(network.subnet_of(ipaddress.IPv4Network("192.0.2.0/24")))

    def test_the_manual_pins_one_release_in_both_languages(self):
        pins = [set(re.findall(r"wireproxy/releases/download/(\S+)|\b([0-9a-f]{64})\b", (ROOT / "docs" / language / "deploy-server.md").read_text()))
                for language in ("en", "zh-TW")]
        self.assertEqual(len(pins[0]), 2)
        self.assertEqual(pins[0], pins[1])


NOW = 1_800_000_000
A, B = ("192.0.2.2", 51820), ("192.0.2.3", 51820)


def metrics(*peers):
    """What wireproxy 1.1.3 answers on /metrics."""
    return "private_key=REDACTED\nlisten_port=50000\n" + "".join(
        f"public_key={'0' * 64}\npreshared_key=REDACTED\nprotocol_version=1\nendpoint={endpoint}\n"
        f"last_handshake_time_sec={handshake}\nlast_handshake_time_nsec=5\ntx_bytes=1\nrx_bytes=1\n"
        f"persistent_keepalive_interval=25\nallowed_ip=192.0.2.9/32\n" for endpoint, handshake in peers)


class Watch(unittest.TestCase):
    """When a restart is of use. It takes every peer down for a moment, so it has to be."""

    def why(self, *peers, since=NOW - 3600, at: tuple | None = (A, B)):
        with mock.patch.object(watch, "addresses", return_value=at):
            return watch.why_restart([watch.Peer(*peer) for peer in peers], since, NOW, "wireproxy.conf")

    def test_it_reads_the_address_and_the_last_handshake_of_every_peer(self):
        self.assertEqual(watch.read(metrics(("192.0.2.2:51820", 7), ("[2001:db8::2]:51820", 0))),
                         [watch.Peer(A, 7), watch.Peer(("2001:db8::2", 51820), 0)])
        self.assertEqual(watch.read(metrics(("[::ffff:192.0.2.2]:51820", 7))), [watch.Peer(A, 7)])  # the same address

    def test_a_tunnel_that_works_is_left_alone(self):
        self.assertIsNone(self.why((A, NOW - 130)))
        self.assertIsNone(self.why((A, NOW - watch.SILENT)))

    def test_it_restarts_when_no_peer_answers_any_more(self):
        self.assertIn("no peer", self.why((A, NOW - watch.SILENT - 1)))
        self.assertIn("no peer", self.why((A, NOW - 900), (B, 0)))

    def test_a_new_start_gets_the_same_time_to_connect(self):
        self.assertIsNone(self.why((A, 0), since=NOW - 60))
        self.assertIn("no peer", self.why((A, 0), since=NOW - watch.SILENT - 1))

    def test_one_silent_peer_does_not_take_the_others_down(self):
        self.assertIsNone(self.why((A, NOW - 60), (B, 0)))
        self.assertIsNone(self.why((A, NOW - 60), (B, NOW - 9000)))

    def test_a_peer_that_moved_to_another_address_is_worth_a_restart(self):
        moved = ("192.0.2.4", 51820)
        self.assertIn("another address", self.why((A, NOW - 60), (B, NOW - 900), at=(A, moved)))
        self.assertIsNone(self.why((A, NOW - 60), (B, NOW - 60), at=(A, moved)))  # it answers where it was
        self.assertIsNone(self.why((A, NOW - 60), (B, NOW - 900), at=None))  # nobody knows where it is
        self.assertIsNone(self.why((A, NOW - 60), (None, 0)))

    def test_no_answer_from_wireproxy_itself_counts_as_silence(self):
        self.assertIsNone(self.why(since=NOW - 60))
        self.assertIn("no peer", self.why())

    def test_the_addresses_of_the_peers_come_from_the_configuration(self):
        text = "[Peer]\nEndpoint = peer.example:51820\n[Peer]\n# Endpoint = 192.0.2.8:1\nendpoint=[2001:db8::2]:7 # b\n"
        found = {"peer.example": [A[0], "2001:db8::9"], "2001:db8::2": ["2001:db8::2"]}

        def look_up(host, port, **_):
            return [(0, 0, 0, "", (ip, int(port))) for ip in found[host]]

        with tempfile.NamedTemporaryFile("w") as file:
            file.write(text)
            file.flush()
            with mock.patch.object(watch.socket, "getaddrinfo", look_up):
                self.assertEqual(watch.addresses(file.name), {A, ("2001:db8::9", 51820), ("2001:db8::2", 7)})
            with mock.patch.object(watch.socket, "getaddrinfo", side_effect=OSError):
                self.assertIsNone(watch.addresses(file.name))
        self.assertIsNone(watch.addresses(file.name))  # the file is gone


# answers /metrics with the file next to it; `-n` is the check of the configuration
SERVER = """#!{python}
import http.server, os, pathlib, sys
here = pathlib.Path(__file__).parent
if sys.argv[1] == "-n":
    sys.exit(int((here / "check").read_text()))
class Metrics(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/metrics" else 404)
        self.end_headers()
        self.wfile.write((here / "metrics").read_bytes())
    def log_message(self, *arguments):
        pass
host, port = sys.argv[sys.argv.index("-i") + 1].split(":")
(here / "pid").write_text(str(os.getpid()))
http.server.HTTPServer((host, int(port)), Metrics).serve_forever()
"""


class Running(unittest.TestCase):
    """The watch around a stub of wireproxy that serves metrics."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "wireproxy").write_text(SERVER.format(python=sys.executable))
        (self.tmp / "wireproxy").chmod(0o755)
        (self.tmp / "check").write_text("0")
        self.config = self.tmp / "wireproxy.conf"
        self.config.write_text("[Peer]\nEndpoint = 192.0.2.2:51820\n")

    def start(self, handshake, silent=1):
        """The watch with a short patience, as a process of its own, the way launchd runs it."""
        (self.tmp / "metrics").write_text(metrics(("192.0.2.2:51820", handshake)))
        code = ("import sys, runpy; watch = runpy.run_path(sys.argv[1]); watch['run'].__globals__.update("
                f"EVERY=0.2, SILENT={silent}); sys.exit(watch['run'](sys.argv[2]))")
        process = subprocess.Popen([sys.executable, "-c", code, str(ROOT / "scripts/wireguard_watch.py"), str(self.config)],
                                   env={**os.environ, "PATH": f"{self.tmp}:{os.environ['PATH']}"},
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(process.kill)
        deadline = time.monotonic() + 20
        while not (self.tmp / "pid").exists() or not (self.tmp / "pid").read_text():
            self.assertLess(time.monotonic(), deadline, "the stub did not start")
            time.sleep(0.05)
        return process, int((self.tmp / "pid").read_text())

    def gone(self, pid):
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_dead_tunnel_ends_it_and_says_why(self):
        process, pid = self.start(handshake=0)
        output, _ = process.communicate(timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertIn("no peer", output)
        self.assertNotIn("192.0.2.2", output)
        self.gone(pid)

    def test_it_stays_while_the_configuration_would_not_start(self):
        (self.tmp / "check").write_text("1")  # such as a name that cannot be looked up while the network is away
        process, _ = self.start(handshake=0)
        with self.assertRaises(subprocess.TimeoutExpired):
            process.wait(timeout=3)
        (self.tmp / "check").write_text("0")
        process.communicate(timeout=20)
        self.assertEqual(process.returncode, 1)

    def test_it_ends_with_wireproxy(self):
        process, pid = self.start(handshake=int(time.time()), silent=600)
        os.kill(pid, signal.SIGKILL)
        process.communicate(timeout=20)
        self.assertNotEqual(process.returncode, 0)

    def test_stopping_it_stops_wireproxy(self):
        process, pid = self.start(handshake=int(time.time()), silent=600)
        process.terminate()
        output, _ = process.communicate(timeout=20)
        self.assertEqual(output, "")
        self.gone(pid)


if __name__ == "__main__":
    unittest.main()
