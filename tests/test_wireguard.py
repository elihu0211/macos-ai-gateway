"""scripts/wireguard.sh, its LaunchAgent and the template of its configuration.

`wireproxy`, `launchctl`, `security` and `curl` are stubs: no key is made, no tunnel is opened, and nothing on this Mac
is loaded or unloaded.
"""
import base64
import configparser
import ipaddress
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy" / "wireproxy.example.conf"
PREFIX = "local.macos-ai-gateway."
KEY = base64.b64encode(bytes(range(32))).decode()  # the shape of a key, and nobody's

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
                     "lib/aigw/__init__.py", "lib/aigw/settings.py"):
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
        self.assertEqual(self.called(), ["curl"] * 3 + [f"wireproxy -c {self.config}"])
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


if __name__ == "__main__":
    unittest.main()
