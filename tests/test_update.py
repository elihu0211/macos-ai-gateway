"""以用後即丟的 checkout 測試 scripts/update.sh：部署什麼、拒絕什麼、回復什麼。

setup、service 與 backup 為替身，`curl` 替身扮演 GitHub 與 health 端點。版本以為測試產生的金鑰簽章。
"""
import fcntl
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
cd "$(dirname "$0")/.."
git rev-parse HEAD >>"$SETUP_LOG"
# while a commit that adds the file `cut` is applied the power goes, with `stopped` launchd ends the job, and one
# that adds `broken` cannot be applied
[ ! -f cut ] || kill -9 $PPID
[ ! -f stopped ] || kill $PPID
sleep "${LEAVES_BEHIND:-0}" >/dev/null 2>&1 &
# the second time is the way back
[ -z "${ROLLBACK_FAILS:-}" ] || [ "$(wc -l <"$SETUP_LOG")" -lt 2 ] || exit 1
[ ! -f broken ]
"""
BACKUP = """#!/bin/bash
[ -z "${BACKUP_FAILS:-}" ]
"""
# install 必須知道自己是更新的一部分
SERVICE = """#!/bin/bash
[ "$1 $UPDATE_RUNNING" = "install yes" ]
"""
# 什麼都簽、且把每個簽章都判為有效，如同持有簽署者金鑰的 keyring
GPG = """#!/bin/bash
case "$*" in
*--verify*) printf '[GNUPG:] NEWSIG\\n[GNUPG:] GOODSIG 0123456789ABCDEF someone\\n[GNUPG:] TRUST_ULTIMATE 0 pgp\\n' ;;
*)
  echo '[GNUPG:] SIG_CREATED D' >&2
  printf -- '-----BEGIN PGP SIGNATURE-----\\n\\nx\\n-----END PGP SIGNATURE-----\\n'
  ;;
esac
"""


def runs(*conclusions):
    return {"check_runs": [{"conclusion": conclusion} for conclusion in conclusions]}


class Checkout(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.origin, self.server, author = self.tmp / "origin.git", self.tmp / "server", self.tmp / "author"
        self.reply, self.calls = self.tmp / "ci.json", self.tmp / "calls"
        self.applied = self.tmp / "applied"
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.tmp), "USER": "tester",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
            "SETTINGS_FILE": str(self.tmp / "none"), "LOG_DIR": str(self.tmp / "logs"),
            "CI_REPLY": str(self.reply), "CURL_LOG": str(self.calls),
            "SETUP_LOG": str(self.applied),
        }
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.tmp, "clone", "-q", str(self.origin), str(author))
        for name in ("env.sh", "update.sh", "healthcheck.sh"):
            self.write(author / "scripts" / name, (ROOT / "scripts" / name).read_text())
        self.write(author / "scripts/setup.sh", SETUP)
        self.write(author / "scripts/service.sh", SERVICE)
        self.write(author / "scripts/backup.sh", BACKUP)
        self.write(author / "config/defaults.env", (ROOT / "config/defaults.env").read_text())
        self.write(author / "config/jobs.env", (ROOT / "config/jobs.env").read_text())
        self.write(author / "services/demo/service.env", "PORT=1\n")
        for name in ("__init__.py", "settings.py"):
            self.write(author / "lib/aigw" / name, (ROOT / "lib/aigw" / name).read_text())
        self.write(author / ".gitignore", ".venv/\n__pycache__/\nvar/\n")
        self.old = self.commit(author, "first")
        self.git(self.tmp, "clone", "-q", str(self.origin), str(self.server))
        # checkout 指向 GitHub，git 以本機 repository 代替
        self.git(self.server, "config", "remote.origin.url", URL)
        self.git(self.server, "config", f"url.{self.origin}.insteadOf", URL)
        # env.sh 把這個資料夾放在 PATH 最前面
        self.write(self.server / "var/bin/curl", CURL)
        self.write(self.server / "var/bin/python3", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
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

    def update(self, ci=None, *arguments, **extra):
        if ci is not None:
            self.reply.write_text(json.dumps(ci))
        done = subprocess.run(["bash", "scripts/update.sh", *arguments], cwd=self.server, env={**self.env, **extra},
                              capture_output=True, text=True, timeout=60)
        return done.returncode, done.stdout + done.stderr

    def head(self):
        return self.git(self.server, "rev-parse", "HEAD")

    def hold_the_lock(self):
        path = self.server / "var/update.lock"
        path.parent.mkdir(exist_ok=True)
        lock = path.open("w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Update(Checkout):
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

    def test_one_at_a_time(self):
        self.release()
        self.hold_the_lock()
        code, output = self.update(runs("success"))
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("an update or an install is running", output)

    def test_what_an_update_leaves_running_does_not_hold_the_lock(self):
        self.release()
        self.assertEqual(self.update(runs("success"), LEAVES_BEHIND="20")[0], 0)
        self.hold_the_lock()

    def test_an_unknown_option_deploys_nothing(self):
        self.release()
        code, output = self.update(runs("success"), "--releases")
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("usage:", output)


class Release(Checkout):
    """無人看管的 update.sh --release。"""

    def setUp(self):
        super().setUp()
        self.signers = self.tmp / "allowed_signers"  # SETTINGS_FILE 旁邊
        self.key, self.stranger = self.new_key("trusted"), self.new_key("stranger")
        self.trust(self.key)

    def new_key(self, name):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(self.tmp / name)], check=True)
        return self.tmp / name

    def trust(self, key):
        self.signers.write_text(f'release namespaces="git" {key.with_suffix(".pub").read_text()}')

    def tag(self, name, *options, key=None, commit="HEAD"):
        config = ["-c", "gpg.format=ssh", "-c", f"user.signingKey={key or self.key}"]
        self.git(self.author, *config, "tag", *(options or ("-s",)), "-m", name, name, commit)
        self.git(self.author, "push", "-q", "origin", f"refs/tags/{name}")

    def nightly(self, ci=None, **extra):
        return self.update(ci, "--release", **extra)

    def result(self):
        return (self.server / "var/release-result").read_text()

    def refused(self, reason, ci=None, **extra):
        head = self.head()
        code, output = self.nightly(runs("success") if ci is None else ci, **extra)
        self.assertEqual((code, self.head()), (1, head), output)
        self.assertRegex(self.result(), rf"^failed \d{{4}}-\d\d-\d\d .*{reason}")
        self.assertIn(reason, output)

    def test_a_run_by_hand_takes_only_what_was_signed_unless_told_otherwise(self):
        signed = self.release()
        self.tag("v1.0.0")
        later = self.release("later")
        code, output = self.update(runs("success"))
        self.assertEqual((code, self.head()), (0, signed), output)
        code, output = self.update(runs("success"), "--main")
        self.assertEqual((code, self.head()), (0, later), output)

    def test_deploys_the_signed_tag_and_not_what_came_after_it(self):
        new = self.release()
        self.tag("v1.0.0")
        self.release("later")
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)
        self.assertRegex(self.result(), rf"^ok .* v1\.0\.0: updated to {new[:7]}$")
        self.assertIn(f"/commits/{new}/check-runs", self.calls.read_text())
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)
        self.assertRegex(self.result(), r"^ok .* already up to date")
        self.assertEqual(self.applied.read_text().split(), [new])

    def test_newest_is_by_version_and_only_v_numbers_count(self):
        self.release("nine")
        self.tag("v1.9.0")
        new = self.release("ten")
        self.tag("v1.10.0")
        self.release("others")
        for name in ("client-v3.0.0", "v2.0.0-rc1", "v3"):
            self.tag(name)
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)

    def test_nothing_to_do_without_a_release(self):
        self.release()
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, self.old), output)
        self.assertRegex(self.result(), "^ok .* no release yet")

    def test_refuses_a_tag_without_a_signature(self):
        self.release()
        self.tag("v1.0.0", "-a")
        self.refused("not signed by anyone in")
        self.git(self.author, "push", "-q", "origin", "HEAD:refs/tags/v1.0.1")  # commit 的名稱，不是 tag 物件
        self.refused("not signed by anyone in")

    def test_refuses_another_signer(self):
        self.release()
        self.tag("v1.0.0", key=self.stranger)
        self.refused("not signed by anyone in")
        # 換金鑰只需要從清單移除一把、放上另一把
        self.trust(self.stranger)
        code, output = self.nightly(runs("success"))
        self.assertEqual(code, 0, output)
        self.trust(self.key)
        self.refused("not signed by anyone in")

    def test_refuses_a_pgp_signature_even_from_a_known_key(self):
        self.release()
        self.write(self.server / "var/bin/gpg", GPG)
        self.git(self.author, "-c", f"gpg.program={self.server}/var/bin/gpg", "tag", "-s", "-m", "x", "v1.0.0")
        self.git(self.author, "push", "-q", "origin", "refs/tags/v1.0.0")
        self.refused("not signed by anyone in")

    def test_refuses_when_nobody_is_trusted(self):
        self.release()
        self.tag("v1.0.0")
        self.signers.unlink()
        self.refused("nobody is trusted to sign releases")

    def test_refuses_a_signed_tag_under_another_name(self):
        self.release()
        self.tag("v1.0.0")
        self.git(self.author, "push", "-q", "origin", "refs/tags/v1.0.0:refs/tags/v9.0.0")
        self.refused("a tag of another name")

    def test_refuses_a_release_that_does_not_descend_from_the_running_commit(self):
        self.release()
        self.update(runs("success"), "--main")
        self.git(self.author, "checkout", "-q", "--detach", self.old)
        self.write(self.author / "side", "x\n")
        self.git(self.author, "add", "-A")
        self.git(self.author, "commit", "-qm", "side")
        self.tag("v1.0.0")
        self.refused("does not descend from the deployed")

    def test_refuses_a_commit_whose_ci_was_that_of_a_pull_request(self):
        self.git(self.author, "checkout", "-qb", "topic")
        self.write(self.author / "topic", "x\n")
        self.git(self.author, "add", "-A")
        self.git(self.author, "commit", "-qm", "topic")
        self.tag("v1.0.0")
        self.refused("did not land on origin/main itself")
        # 合併分支不會改變其 commit 跑過什麼；合併本身可以發布
        self.git(self.author, "checkout", "-q", "-B", "main", "origin/main")
        self.git(self.author, "merge", "-q", "--no-ff", "-m", "merge", "topic")
        self.git(self.author, "push", "-q", "origin", "HEAD:main")
        self.refused("did not land on origin/main itself")
        self.tag("v1.0.1")
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, self.git(self.author, "rev-parse", "HEAD")), output)

    def test_waits_for_ci_and_asks_even_when_a_person_would_not(self):
        new = self.release()
        self.tag("v1.0.0")
        self.refused("CI has not passed", runs("failure"))
        self.refused("CI has not passed", runs(None), REQUIRE_CI="false")
        self.assertFalse(self.applied.exists())
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)

    def test_a_bad_setting_stops_it_before_anything_is_applied(self):
        self.release()
        self.tag("v1.0.0")
        code, output = self.nightly(runs("success"), REQUIRE_CI="yes")
        self.assertEqual((code, self.head(), self.applied.exists()), (1, self.old, False), output)
        self.assertIn("REQUIRE_CI must be true or false", output)
        self.assertRegex(self.result(), "^failed .* correct it in")

    def test_rolls_back_and_does_not_try_the_same_release_again(self):
        broken = self.release("broken")
        self.tag("v1.0.0")
        self.refused("rolled back to")
        tries = [broken, self.old]
        self.assertEqual(self.applied.read_text().split(), tries)
        self.refused("it failed before and is not tried again")
        self.assertEqual(self.applied.read_text().split(), tries)
        # 嘗試下一個版本
        (self.author / "broken").unlink()
        fixed = self.commit(self.author, "fixed")
        self.tag("v1.0.1")
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, fixed), output)

    def test_a_run_that_was_cut_off_is_not_taken_for_a_success(self):
        new = self.release("cut")
        self.tag("v1.0.0")
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (-9, new), output)
        self.assertRegex(self.result(), r"^unfinished .* v1\.0\.0: being applied")
        self.refused("the update to v1.0.0 was cut off")
        # 目前執行中的版本沒被檢查過，所以較新版本沒有可回復之處
        (self.author / "cut").unlink()
        fixed = self.commit(self.author, "fixed")
        self.tag("v1.0.1")
        self.refused(f"the version before it: {self.old[:7]}")
        (self.server / "var/release-attempt").unlink()  # 手動完成
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, fixed), output)

    def test_a_way_back_that_failed_is_not_reported_as_a_rolled_back_release(self):
        self.release("broken")
        self.tag("v1.0.0")
        self.refused("still unhealthy after rolling back", ROLLBACK_FAILS="yes")
        self.refused("going back failed")

    def test_a_release_git_could_not_switch_to_is_tried_again(self):
        new = self.release()
        self.tag("v1.0.0")
        lock = self.server / ".git/index.lock"
        lock.touch()
        self.refused("git could not switch to")
        lock.unlink()
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)

    def test_a_run_that_was_told_to_stop_is_not_reported_as_a_success(self):
        self.release("stopped")
        self.tag("v1.0.0")
        code, output = self.nightly(runs("success"))
        self.assertEqual(code, -15, output)
        self.assertRegex(self.result(), r"^failed .* v1\.0\.0: being applied")
        self.refused("the update to v1.0.0 was cut off")

    def test_an_update_by_hand_settles_a_failed_release(self):
        self.release("broken")
        self.tag("v1.0.0")
        self.refused("rolled back to")
        (self.author / "broken").unlink()
        fixed = self.commit(self.author, "fixed")
        self.assertEqual(self.update(runs("success"), "--main")[0], 0)
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, fixed), output)

    def test_a_failure_before_anything_changed_is_tried_again(self):
        new = self.release()
        self.tag("v1.0.0")
        self.refused("no backup", BACKUP_FAILS="yes")
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (0, new), output)

    def test_leaves_the_report_alone_while_another_update_runs(self):
        self.release()
        self.tag("v1.0.0")
        self.hold_the_lock()
        code, output = self.nightly(runs("success"))
        self.assertEqual((code, self.head()), (1, self.old), output)
        self.assertIn("an update or an install is running", output)
        self.assertFalse((self.server / "var/release-result").exists())


if __name__ == "__main__":
    unittest.main()
