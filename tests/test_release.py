"""scripts/release.sh: what it signs, what it refuses, and how it has the server deploy.

`gh`, `ssh` and `launchctl` are stubs: ssh runs the command here, and launchctl plays the server's `update` job.
"""
import re
import subprocess
import unittest

from test_update import ROOT, Checkout

GH = """#!/bin/bash
echo "$*" >>"$GH_LOG"
[ "$CI_PASSED" != unknown ] || exit 1
echo "$CI_PASSED"
"""
SSH = """#!/bin/bash
echo "$1" >>"$SSH_LOG"
shift
exec "$@"
"""
# the job runs for two looks, and leaves the line it was told to
LAUNCHCTL = """#!/bin/bash
[ -n "$JOB_INSTALLED" ] || exit 113
case "$1" in
kickstart) echo 2 >"$SERVER/looks" ;;
print)
  printf '\\targuments = {\\n\\t\\t/bin/bash\\n\\t\\t%s/scripts/update.sh\\n\\t\\t--release\\n\\t}\\n' "$SERVER"
  looks="$(cat "$SERVER/looks" 2>/dev/null || echo 0)"
  if [ "$looks" -gt 0 ]; then
    printf '\\tpid = 7\\n'
    echo $((looks - 1)) >"$SERVER/looks"
    [ "$looks" -gt 1 ] || [ -z "$JOB_SAYS" ] || echo "$JOB_SAYS" >"$SERVER/var/release-result"
  fi
  ;;
esac
"""


class ReleaseScript(Checkout):
    def setUp(self):
        super().setUp()
        self.write(self.author / "scripts/release.sh", (ROOT / "scripts/release.sh").read_text())
        self.main = self.commit(self.author, "the release script")
        for name, text in (("gh", GH), ("ssh", SSH), ("launchctl", LAUNCHCTL)):
            self.write(self.author / "gateway/.venv/bin" / name, text)  # env.sh puts this folder first in PATH
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        self.git(self.author, "config", "gpg.format", "ssh")
        self.git(self.author, "config", "user.signingKey", str(self.key))
        (self.server / "var").mkdir()
        (self.server / "var/release-result").write_text("ok 2026-01-01 04:30:00 v0.9.0: an older run\n")
        self.gh_log, self.ssh_log = self.tmp / "gh.log", self.tmp / "ssh.log"
        self.env.update(GH_LOG=str(self.gh_log), SSH_LOG=str(self.ssh_log), SERVER=str(self.server),
                        CI_PASSED="true", JOB_INSTALLED="yes", JOB_SAYS="", POLL="0")

    def run_it(self, *arguments, **extra):
        done = subprocess.run(["bash", "scripts/release.sh", *arguments], cwd=self.author, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr

    def tags(self):
        return self.git(self.origin, "tag", "--list").split()

    def refused(self, reason, *arguments, **extra):
        before = self.tags()
        code, output = self.run_it(*arguments, **extra)
        self.assertEqual((code, self.tags()), (1, before), output)
        self.assertIn(reason, output)

    def test_signs_the_newest_commit_of_main_and_the_server_takes_it(self):
        self.git(self.author, "switch", "-qc", "something-else")  # what is checked out does not matter
        self.write(self.author / "unfinished", "x\n")
        code, output = self.run_it("v1.0.0")
        self.assertEqual((code, self.tags()), (0, ["v1.0.0"]), output)
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.0.0^{commit}"), self.main)
        self.assertIn(self.main, self.gh_log.read_text())
        self.assertFalse(self.ssh_log.exists(), "no server was named")
        # the other half, with the real update.sh and nothing but the key in common
        (self.tmp / "allowed_signers").write_text(f'release namespaces="git" {self.key.with_suffix(".pub").read_text()}')
        code, output = self.update({"check_runs": [{"conclusion": "success"}]}, "--release")
        self.assertEqual((code, self.head()), (0, self.main), output)

    def test_shows_what_is_new_since_the_last_release(self):
        self.run_it("v1.0.0")
        self.release("second-change")
        code, output = self.run_it("v1.0.1")
        self.assertEqual((code, self.tags()), (0, ["v1.0.0", "v1.0.1"]), output)
        self.assertIn("New since v1.0.0", output)
        self.assertIn("second-change", output)
        self.assertNotIn("the release script", output)

    def test_refuses_what_the_server_would_not_deploy(self):
        self.refused("usage:", "1.0.0")
        self.refused("usage:")
        self.refused("usage:", "v1.0.0-rc1")
        for answer in ("false", ""):
            self.refused("CI has not passed", "v1.0.0", CI_PASSED=answer)
        self.refused("cannot read the CI result", "v1.0.0", CI_PASSED="unknown")
        self.run_it("v1.10.0")
        self.refused("nothing new since v1.10.0", "v1.11.0")
        self.release()
        self.refused("not above v1.10.0", "v1.9.0")
        self.refused("not above v1.10.0", "v1.10.0")
        self.git(self.author, "config", "gpg.format", "openpgp")
        self.refused("no key to sign with", "v2.0.0")

    def test_a_tag_that_was_not_pushed_leaves_nothing_behind(self):
        self.write(self.origin / "hooks/pre-receive", "#!/bin/bash\nexit 1\n")
        self.refused("the tag was not pushed", "v1.0.0")
        self.assertEqual(self.git(self.author, "tag", "--list"), "")

    def test_deploys_on_the_server_and_reports_how_it_went(self):
        good = "ok 2026-01-02 12:00:00 v1.0.0: updated to abc1234"
        code, output = self.run_it("v1.0.0", "me@server", JOB_SAYS=good)
        self.assertEqual((code, self.ssh_log.read_text()), (0, "me@server\n"), output)
        self.assertEqual(output.splitlines()[-1], good)

        for said, shown in (("failed 2026-01-03 12:00:00 v1.0.1: rolled back to abc1234", "rolled back to"),
                            ("", "ended without a result")):  # what the run before it left is not its result
            with self.subTest(said):
                self.release(f"change-{shown[:5].strip()}")
                code, output = self.run_it(f"v1.0.{len(self.tags())}", "me@server", JOB_SAYS=said)
                self.assertEqual(code, 1, output)
                self.assertRegex(output.splitlines()[-1], f"^failed.*{re.escape(shown)}")

    def test_says_so_when_the_server_has_no_update_job(self):
        code, output = self.run_it("v1.0.0", "me@server", JOB_INSTALLED="")
        self.assertEqual((code, self.tags()), (1, ["v1.0.0"]), output)
        self.assertIn("the update job is not installed", output)


if __name__ == "__main__":
    unittest.main()
