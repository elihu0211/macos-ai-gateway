"""The `update` LaunchAgent of scripts/service.sh: off by default, and not killed by the install it runs itself.

`launchctl` is a stub that keeps the loaded jobs in a folder, so nothing on this Mac is loaded or unloaded.
"""
import fcntl
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "local.macos-ai-gateway."
OTHERS = ["backup", "demo", "gateway"]

# a loaded job is a file named after it; the file holds the pid while the job runs
LAUNCHCTL = """#!/bin/bash
mkdir -p "$JOBS"
job="${2##*/}"
case "$1" in
bootstrap)
  job="$(basename "$3" .plist)"
  [ ! -e "$JOBS/$job" ] || { echo 'Bootstrap failed: 5: Input/output error' >&2; exit 5; }
  : >"$JOBS/$job"
  ;;
bootout) rm "$JOBS/$job" ;;
print)
  [ -e "$JOBS/$job" ] || exit 113
  printf '%s = {\\n\\tstate = x\\n' "$2"
  [ ! -s "$JOBS/$job" ] || printf '\\tpid = %s\\n' "$(cat "$JOBS/$job")"
  printf '\\tlast exit code = 1\\n}\\n'
  ;;
esac
[ "$1" = print ] || echo "$1 ${job#local.macos-ai-gateway.}" >>"$LAUNCHCTL_LOG"
"""


class UpdateJob(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root, self.agents, self.jobs = self.tmp / "server", self.tmp / "agents", self.tmp / "jobs"
        self.calls, self.settings = self.tmp / "calls", self.tmp / "settings.env"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester",
                    "SETTINGS_FILE": str(self.settings), "AGENT_DIR": str(self.agents),
                    "LOG_DIR": str(self.tmp / "logs"), "JOBS": str(self.jobs), "LAUNCHCTL_LOG": str(self.calls)}
        for name in ("env.sh", "service.sh"):
            self.write(self.root / "scripts" / name, (ROOT / "scripts" / name).read_text())
        self.write(self.root / "services/demo/service.env", "PORT=1\n")
        for name in ("config/defaults.env", "lib/aigw/__init__.py", "lib/aigw/settings.py"):
            self.write(self.root / name, (ROOT / name).read_text())
        # env.sh puts this folder first in PATH
        for name, text in (("launchctl", LAUNCHCTL), ("curl", "#!/bin/bash\n"), ("litellm", "#!/bin/bash\n"),
                           ("python", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')):
            self.write(self.root / "gateway/.venv/bin" / name, text)

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def service(self, command, code=0, **extra):
        self.calls.write_text("")
        done = subprocess.run(["bash", str(self.root / "scripts/service.sh"), command], env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def run_the_job(self):
        """The update job holds the lock while it runs, and ends when the returned file is closed."""
        (self.jobs / f"{PREFIX}update").write_text("123")
        lock = (self.root / "var/update.lock").open("w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock

    def end_the_job(self, lock):
        (self.jobs / f"{PREFIX}update").write_text("")
        lock.close()

    def loaded(self):
        return sorted(path.name.removeprefix(PREFIX) for path in self.jobs.iterdir())

    def plist(self):
        return self.agents / f"{PREFIX}update.plist"

    def test_off_unless_the_setting_says_true(self):
        for text in ("", "AUTO_UPDATE=\n", "AUTO_UPDATE=false\n"):
            with self.subTest(settings=text):
                self.settings.write_text(text)
                self.service("install")
                self.assertEqual((self.loaded(), self.plist().exists()), (OTHERS, False))
                self.assertNotIn("update", self.service("status"))

    def test_runs_the_release_mode_once_a_day_and_not_at_load(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.assertEqual(self.loaded(), [*OTHERS, "update"])
        job = plistlib.loads(self.plist().read_bytes())
        self.assertEqual(job["ProgramArguments"], ["/bin/bash", str(self.root / "scripts/update.sh"), "--release"])
        self.assertEqual(job["StartCalendarInterval"], {"Hour": 4, "Minute": 30})
        self.assertFalse({"RunAtLoad", "KeepAlive"} & job.keys())
        backup = plistlib.loads((self.agents / f"{PREFIX}backup.plist").read_bytes())
        self.assertEqual((backup["StartCalendarInterval"], len(backup["ProgramArguments"])), ({"Hour": 3, "Minute": 30}, 2))

    def test_its_own_install_reloads_everything_else(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        lock = self.run_the_job()
        self.plist().write_text("the definition of the version before")
        self.service("install", UPDATE_RUNNING="yes")
        calls = self.calls.read_text().splitlines()
        self.assertEqual(sorted(calls), [f"{verb} {name}" for verb in ("bootout", "bootstrap") for name in OTHERS])
        self.assertEqual(plistlib.loads(self.plist().read_bytes())["Label"], f"{PREFIX}update")
        # and once it has ended, an install reloads it as well
        self.end_the_job(lock)
        self.service("install")
        self.assertIn("bootout update\n", self.calls.read_text())
        self.assertIn("bootstrap update\n", self.calls.read_text())

    def test_an_update_by_hand_reloads_the_job_too(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install", UPDATE_RUNNING="yes")
        self.assertEqual(self.loaded(), [*OTHERS, "update"])
        self.service("install", UPDATE_RUNNING="yes")
        self.assertIn("bootstrap update\n", self.calls.read_text())

    def test_the_update_of_the_version_before_can_still_install(self):
        """It holds the lock and does not set UPDATE_RUNNING. Refused, it goes back and never gets past this version."""
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.run_the_job()
        update = self.root / "scripts/update.sh"
        self.write(update, '#!/bin/bash\n"$(dirname "$0")/service.sh" install && echo applied\n')
        for arguments in ([], ["--release"]):
            with self.subTest(arguments=arguments):
                self.calls.write_text("")
                done = subprocess.run(["/bin/bash", str(update), *arguments], env=self.env, capture_output=True,
                                      text=True, timeout=60)
                self.assertIn("applied\n", done.stdout, done.stderr)
                self.assertEqual(self.loaded(), [*OTHERS, "update"])
                self.assertNotIn("bootout update\n", self.calls.read_text())

    def test_nobody_else_installs_or_restarts_while_it_runs(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.run_the_job()
        for command in ("install", "restart"):
            with self.subTest(command=command):
                self.assertIn("an update or an install is running", self.service(command, code=1))
                self.assertEqual(self.calls.read_text(), "")

    def test_goes_when_the_setting_goes(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.settings.write_text("")
        # switched off while it runs: it finishes, and the install by hand that the manual asks for removes it
        lock = self.run_the_job()
        self.service("install", UPDATE_RUNNING="yes")
        self.assertEqual(self.loaded(), [*OTHERS, "update"])
        self.service("install", code=1)
        self.end_the_job(lock)
        self.service("install")
        self.assertEqual((self.loaded(), self.plist().exists()), (OTHERS, False))

    def test_uninstall_ends_it_before_it_can_install_the_others_again(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.run_the_job()
        self.service("uninstall")
        self.assertTrue(self.calls.read_text().startswith("bootout update\n"), self.calls.read_text())
        self.assertEqual((self.loaded(), list(self.agents.iterdir())), ([], []))

    def test_status_shows_how_the_last_run_ended(self):
        self.settings.write_text("AUTO_UPDATE=true\n")
        self.service("install")
        self.assertIn("last automatic update: none yet\n", self.service("status"))
        line = "failed 2026-12-22 04:31:07 v1.0.0: rolled back to 1234567"
        self.write(self.root / "var/release-result", line + "\n")
        status = self.service("status")
        self.assertIn(f"last automatic update: {line}\n", status)
        self.assertRegex(status, r"update +x +last exit 1\n")


if __name__ == "__main__":
    unittest.main()
