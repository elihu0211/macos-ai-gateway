"""scripts/update.sh against a throwaway checkout: what it deploys, refuses and rolls back.

setup, service and backup are stand-ins, and `curl` is a stub that plays GitHub and the health endpoints.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = "https://github.com/owner/project.git"

CURL = """#!/bin/bash
for url; do :; done
echo "$url" >>"$CURL_LOG"
case "$url" in
https://api.github.com/*) [ -f "$CI_REPLY" ] && cat "$CI_REPLY" || exit 22 ;;
esac
"""
SETUP = """#!/bin/bash
# a commit that adds the file `broken` cannot be applied
[ ! -f "$(dirname "$0")/../broken" ]
"""
NOTHING = "#!/bin/bash\n"


def runs(*conclusions):
    return {"check_runs": [{"conclusion": conclusion} for conclusion in conclusions]}


class Update(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.origin, self.server, author = self.tmp / "origin.git", self.tmp / "server", self.tmp / "author"
        self.reply, self.calls = self.tmp / "ci.json", self.tmp / "calls"
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "SETTINGS_FILE": str(self.tmp / "none"), "LOG_DIR": str(self.tmp / "logs"),
            "CI_REPLY": str(self.reply), "CURL_LOG": str(self.calls),
        }
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(author))
        for name in ("env.sh", "update.sh", "healthcheck.sh"):
            self.write(author / "scripts" / name, (ROOT / "scripts" / name).read_text())
        self.write(author / "scripts/setup.sh", SETUP)
        self.write(author / "scripts/service.sh", NOTHING)
        self.write(author / "scripts/backup.sh", NOTHING)
        self.write(author / "config/defaults.env", (ROOT / "config/defaults.env").read_text())
        self.write(author / "services/demo/service.env", "PORT=1\n")
        for name in ("__init__.py", "settings.py"):
            self.write(author / "lib/aigw" / name, (ROOT / "lib/aigw" / name).read_text())
        self.write(author / ".gitignore", ".venv/\n__pycache__/\n")
        self.old = self.commit(author, "first")
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.server))
        # the checkout names GitHub, and git reaches the local repository in its place
        self.git(self.server, "config", "remote.origin.url", URL)
        self.git(self.server, "config", f"url.{self.origin}.insteadOf", URL)
        # env.sh puts this folder first in PATH
        self.write(self.server / "gateway/.venv/bin/curl", CURL)
        self.write(self.server / "gateway/.venv/bin/python", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
        self.author = author

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def git(self, folder, *arguments):
        return subprocess.run(["git", *arguments], cwd=folder, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, folder, message):
        self.git(folder, "add", "-A")
        self.git(folder, "commit", "-qm", message)
        self.git(folder, "push", "-q", "origin", "HEAD:main")
        return self.git(folder, "rev-parse", "HEAD")

    def release(self, name="change"):
        self.write(self.author / name, "x\n")
        return self.commit(self.author, name)

    def update(self, ci=None, **extra):
        if ci is not None:
            self.reply.write_text(json.dumps(ci))
        done = subprocess.run(["bash", "scripts/update.sh"], cwd=self.server, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr

    def head(self):
        return self.git(self.server, "rev-parse", "HEAD")

    def test_deploys_a_commit_whose_ci_passed(self):
        new = self.release()
        code, output = self.update(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)
        self.assertIn(f"/repos/owner/project/commits/{new}/check-runs", self.calls.read_text())

    def test_refuses_a_commit_without_a_passing_ci(self):
        self.release()
        for ci in (runs(), runs(None), runs("failure"), runs("success", "cancelled")):
            with self.subTest(ci=ci):
                code, output = self.update(ci)
                self.assertEqual((code, self.head()), (1, self.old), output)
                self.assertIn("CI has not passed", output)

    def test_refuses_when_github_does_not_answer(self):
        self.release()
        code, output = self.update()
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("cannot read the CI result", output)

    def test_can_be_told_not_to_ask(self):
        new = self.release()
        code, output = self.update(REQUIRE_CI="false")
        self.assertEqual((code, self.head()), (0, new), output)
        self.assertNotIn("api.github.com", self.calls.read_text())

    def test_a_switch_that_is_neither_true_nor_false_does_not_skip_the_check(self):
        self.release()
        code, output = self.update(REQUIRE_CI="yes")
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("REQUIRE_CI must be true or false", output)

    def test_rolls_back_what_cannot_be_applied(self):
        self.release("broken")
        code, output = self.update(runs("success"))
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("rolled back to", output)


if __name__ == "__main__":
    unittest.main()
