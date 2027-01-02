"""scripts/release.sh：簽什麼、拒絕什麼，以及如何讓伺服器部署。

`gh`、`ssh` 與 `launchctl` 為替身：ssh 在本機執行命令，launchctl 扮演伺服器的 `update` job。
"""
import re
import subprocess
import sys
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
# job 執行兩輪查看，留下被指定的那一行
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
        for name, text in (("gh", GH), ("ssh", SSH), ("launchctl", LAUNCHCTL),
                           ("python3", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')):
            self.write(self.author / "var/bin" / name, text)  # env.sh 把這個資料夾放在 PATH 最前面
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.key)], check=True)
        self.git(self.author, "config", "gpg.format", "ssh")
        self.git(self.author, "config", "user.signingKey", str(self.key))
        (self.server / "var").mkdir(exist_ok=True)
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
        self.git(self.author, "switch", "-qc", "something-else")  # 簽出什麼不重要
        self.write(self.author / "unfinished", "x\n")
        code, output = self.run_it("v1.0.0")
        self.assertEqual((code, self.tags()), (0, ["v1.0.0"]), output)
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.0.0^{commit}"), self.main)
        self.assertIn(self.main, self.gh_log.read_text())
        self.assertFalse(self.ssh_log.exists(), "no server was named")
        # 另一半，用真正的 update.sh，兩邊只共用金鑰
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

    def bank(self, **read_by):
        """每類各一個 suite 的題庫，由各引擎群組所指名的 commit 讀取。"""
        golden = self.tmp / "golden"
        for suite, measure, split in (("forms", "lines", "dev"), ("invoices", "fields", "dev"),
                                      ("pages", "text", "open"), ("redact", "values", "dev"), ("held", "lines", "test")):
            self.write(golden / "bank" / suite / "suite.json", f'{{"measure": "{measure}"}}')
            self.write(golden / "bank" / suite / "items.jsonl", f'{{"split": "{split}"}}\n')
        names = {"ocr": ("forms/pp-ocr", "forms/hybrid-ocr", "invoices/pp-ocr", "invoices/hybrid-ocr",
                         "pages/pp-ocr", "pages/hybrid-ocr"),
                 "redact": ("redact/pp-ocr",), "vlm": ("pages/paddleocr-vl", "pages/uzhi-ocr")}
        for group, commits in read_by.items():
            for commit in commits:
                for name in names[group]:
                    self.write(golden / "runs" / commit[:7] / f"{name}.jsonl", '{"image": "a.png"}\n')
        self.write(self.author / "var/bin/uv", '#!/bin/bash\necho "$*" >>"$UV_LOG"\nexit "${WORSE:-0}"\n')
        self.env.update(GOLDEN_DIR=str(golden), UV_LOG=str(self.tmp / "uv.log"))

    def released(self, version, **extra):
        code, output = self.run_it(version, **extra)
        self.assertEqual(code, 0, output)

    def test_a_change_to_what_reads_a_page_has_to_pass_the_question_bank(self):
        self.released("v1.0.0")
        first = self.main
        self.write(self.author / "services/ocr/tests/test_x.py", "x")
        self.write(self.author / "lib/aigw/settings.py", "x")
        self.main = self.commit(self.author, "nothing that reads a page")
        self.released("v1.0.1")  # 不需要題庫
        self.write(self.author / "services/ocr/uv.lock", "x")
        self.main = self.commit(self.author, "a new library")

        both = {"ocr": [first], "redact": [first]}
        for said, read_by, worse in (("there is no question bank", None, "0"),
                                     ("has not been read by v1.0.1", {}, "0"),
                                     (f"has not been read by {self.main[:7]}: forms/pp-ocr", both, "0"),
                                     ("is not shown to read as well", {"ocr": [self.main]}, "1")):
            with self.subTest(said):
                if read_by is not None:
                    self.bank(**read_by)
                code, output = self.run_it("v1.1.0", WORSE=worse)
                self.assertEqual(code, 1, output)
                self.assertIn(said, output)
        self.assertNotIn("v1.1.0", self.tags())

        self.bank(redact=[self.main])
        reading = self.tmp / "golden/runs" / first[:7] / "forms/pp-ocr.jsonl"
        reading.write_text('{"image": "a.png", "error": "503"}\n')
        code, output = self.run_it("v1.1.0")
        self.assertIn("forms/pp-ocr", output)  # 失敗的頁面就是沒讀到的頁面
        self.assertEqual(code, 1, output)
        reading.write_text(reading.read_text() + '{"image": "a.png"}\n')  # 重讀一次
        # 沒跑 Apple 姓名模型的遮蔽讀數也等於沒讀
        redaction = self.tmp / "golden/runs" / self.main[:7] / "redact/pp-ocr.jsonl"
        redaction.write_text('{"image": "a.png", "name_model": false, "address_model": false}\n')
        code, output = self.run_it("v1.1.0")
        self.assertIn(f"has not been read by {self.main[:7]}: redact/pp-ocr", output)
        self.assertEqual(code, 1, output)
        redaction.write_text('{"image": "a.png", "name_model": true, "address_model": true}\n')
        self.released("v1.1.0")
        # v1.0.0 代表 v1.0.1，後者沒有改動任何影響讀取的東西；`held` 只有保留題
        said = (self.tmp / "uv.log").read_text()
        self.assertIn(f"compare {first[:7]} {self.main[:7]} --engines pp-ocr,hybrid-ocr --suites forms,invoices,pages", said)
        self.assertIn(f"compare {first[:7]} {self.main[:7]} --engines pp-ocr --suites redact", said)
        self.assertNotIn("paddleocr-vl", said)

    def test_a_change_to_the_vision_models_is_measured_with_them_alone(self):
        self.released("v1.0.0")
        first = self.main
        self.write(self.author / "services/mlx-ocr/uv.lock", "x")
        self.main = self.commit(self.author, "a new mlx-vlm")
        self.bank(vlm=[first, self.main])
        self.released("v1.1.0")
        self.assertEqual((self.tmp / "uv.log").read_text().count("compare"), 1)
        self.assertIn("--engines paddleocr-vl,uzhi-ocr --suites pages", (self.tmp / "uv.log").read_text())

    def test_deploys_on_the_server_and_reports_how_it_went(self):
        good = "ok 2026-01-02 12:00:00 v1.0.0: updated to abc1234"
        code, output = self.run_it("v1.0.0", "me@server", JOB_SAYS=good)
        self.assertEqual((code, self.ssh_log.read_text()), (0, "me@server\n"), output)
        self.assertEqual(output.splitlines()[-1], good)

        for said, shown in (("failed 2026-01-03 12:00:00 v1.0.1: rolled back to abc1234", "rolled back to"),
                            ("", "ended without a result")):  # 前一次執行留下的不是它的結果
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
