"""What scripts/service.sh leaves behind when the services go, and the advice of scripts/healthcheck.sh.

Everything points at a temporary folder: no LaunchAgent, no real documents. The macOS tools are stubs.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORED = ("documents.db", "documents.db-wal", "documents.db-shm", "files/doc_1/source", "incoming/half",
          "record-key", "record-key.pub")


class Scripts(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.documents = self.tmp / "my documents"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester",
                    "SETTINGS_FILE": str(self.tmp / "none"), "AGENT_DIR": str(self.tmp / "agents"),
                    "LOG_DIR": str(self.tmp / "logs"), "DOCUMENTS_DIR": str(self.documents)}

    def run_script(self, script, *arguments, **extra):
        done = subprocess.run(["bash", str(script), *arguments], env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr


class Uninstall(Scripts):
    def setUp(self):
        super().setUp()
        for name in (*STORED, "not ours.txt"):
            path = self.documents / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")

    def uninstall(self, *arguments):
        return self.run_script(ROOT / "scripts/service.sh", "uninstall", *arguments)

    def left(self):
        return sorted(str(path.relative_to(self.documents)) for path in self.documents.rglob("*") if path.is_file())

    def test_says_that_documents_stay_and_how_to_delete_them(self):
        code, output = self.uninstall()
        self.assertEqual((code, len(self.left())), (0, 8), output)
        self.assertIn(str(self.documents), output)
        self.assertIn("uninstall --documents", output)

    def test_deletes_only_what_the_service_wrote(self):
        code, output = self.uninstall("--documents")
        self.assertEqual((code, self.left()), (0, ["not ours.txt"]), output)

    def test_the_folder_goes_when_nothing_else_is_in_it(self):
        (self.documents / "not ours.txt").unlink()
        self.uninstall("--documents")
        self.assertFalse(self.documents.exists())
        code, output = self.uninstall()
        self.assertEqual(code, 0, output)
        self.assertNotIn("--documents", output)

    def test_a_mistyped_option_deletes_nothing(self):
        code, _ = self.uninstall("--document")
        self.assertEqual((code, len(self.left())), (1, 8))


class Advice(Scripts):
    def setUp(self):
        super().setUp()
        # a checkout without services, whose env.sh puts gateway/.venv/bin first in PATH
        for name in ("env.sh", "healthcheck.sh"):
            self.write(self.tmp / "scripts" / name, (ROOT / "scripts" / name).read_text())
        self.write(self.tmp / "config/defaults.env", (ROOT / "config/defaults.env").read_text())
        self.write(self.tmp / "services/demo/service.env", "PORT=1\n")
        self.documents.mkdir()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def check(self, filevault, backup, sleep, open_to="nobody"):
        # open_to: the connection that PostgreSQL takes without a password
        takes = f'[ "$PGPASSFILE" = /dev/null ] && [ -z "${{PGPASSWORD:-}}" ] && case "$*" in *{open_to}*) exit 0 ;; esac; exit 2'
        for name, body in (("curl", ""), ("psql", takes), ("fdesetup", f"exit {filevault}"), ("tmutil", f"echo '[{backup}]  x'"),
                           ("pmset", f"echo ' displaysleep 10'; echo ' sleep                {sleep} (sleep prevented by x)'")):
            self.write(self.tmp / "gateway/.venv/bin" / name, f"#!/bin/bash\n{body}\n")
        return self.run_script(self.tmp / "scripts/healthcheck.sh")

    def test_a_mac_set_up_as_documented_gets_none(self):
        self.assertEqual(self.check(0, "Excluded", 0), (0, "healthy\n"))

    def test_every_missing_setting_is_named_and_none_fails_the_check(self):
        code, output = self.check(1, "Included", 1)
        self.assertEqual((code, output.count("warning:")), (0, 3), output)
        for word in ("FileVault", "tmutil addexclusion", "sleep"):
            self.assertIn(word, output)

    def test_a_database_that_asks_no_password_is_named(self):
        # as the superuser over TCP, as the gateway over TCP, and as the gateway over the socket
        for open_to in ('"-h 127.0.0.1 -U "*" -d postgres "', '"-h 127.0.0.1 -U litellm "', '"-w -U litellm "'):
            code, output = self.check(0, "Excluded", 0, open_to)
            self.assertEqual((code, output.count("warning:")), (0, 1), f"{open_to}: {output}")
            self.assertIn("without a password", output)


if __name__ == "__main__":
    unittest.main()
