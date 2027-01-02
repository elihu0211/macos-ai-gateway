"""scripts/service.sh 移除服務後留下什麼，以及 scripts/healthcheck.sh 的建議。

一切指向暫存資料夾：沒有 LaunchAgent、沒有真實文件。macOS 工具為替身。
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STORED = ("documents.db", "documents.db-wal", "documents.db-shm", "files/doc_1/source", "incoming/half",
          "record-key", "record-key.pub", "webhooks.json")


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
        self.assertEqual((code, len(self.left())), (0, 9), output)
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
        self.assertEqual((code, len(self.left())), (1, 9))


class Advice(Scripts):
    def setUp(self):
        super().setUp()
        # 沒有服務的 checkout，其 env.sh 把 var/bin 放在 PATH 最前面
        for name in ("env.sh", "healthcheck.sh"):
            self.write(self.tmp / "scripts" / name, (ROOT / "scripts" / name).read_text())
        self.write(self.tmp / "config/defaults.env", (ROOT / "config/defaults.env").read_text())
        self.write(self.tmp / "config/jobs.env", (ROOT / "config/jobs.env").read_text())
        self.write(self.tmp / "services/demo/service.env", "PORT=1\n")
        self.documents.mkdir()

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def check(self, filevault, backup, sleep):
        for name, body in (("curl", ""), ("fdesetup", f"exit {filevault}"), ("tmutil", f"echo '[{backup}]  x'"),
                           ("pmset", f"echo ' displaysleep 10'; echo ' sleep                {sleep} (sleep prevented by x)'")):
            self.write(self.tmp / "var/bin" / name, f"#!/bin/bash\n{body}\n")
        return self.run_script(self.tmp / "scripts/healthcheck.sh")

    def test_a_mac_set_up_as_documented_gets_none(self):
        self.assertEqual(self.check(0, "Excluded", 0), (0, "healthy\n"))

    def test_every_missing_setting_is_named_and_none_fails_the_check(self):
        code, output = self.check(1, "Included", 1)
        self.assertEqual((code, output.count("warning:")), (0, 3), output)
        for word in ("FileVault", "tmutil addexclusion", "sleep"):
            self.assertIn(word, output)


class Weights(Scripts):
    """在獨立 checkout 中的 services/ocr/fetch.sh，curl、Keychain 與雜湊用替身。"""

    def setUp(self):
        super().setUp()
        for name in ("scripts/env.sh", "config/defaults.env", "services/ocr/fetch.sh", "services/ocr/tusd.sh"):
            self.write(name, (ROOT / name).read_text())
        # tusd 已是指定版本，tusd.sh 因此不下載
        version = re.search(r"^version=(\S+)", (ROOT / "services/ocr/tusd.sh").read_text(), re.M)
        assert version
        self.write("var/tusd/tusd", f'#!/bin/bash\necho "Version: {version[1]}"\n')
        self.write("services/ocr/.venv/bin/python", '#!/bin/bash\necho "$HOME/models/$2"\n')
        # 寫出要求的東西，以單一檔案清單取代 full 模型的清單；REFUSED 是沒有存取權的 repository。呼叫參數記到日誌
        self.write("var/bin/curl", """#!/bin/bash
echo "$*" >>"$HOME/curl.log"
while [ $# -gt 1 ]; do [ "$1" != -o ] || out="$2"; shift; done
[ -z "${REFUSED:-}" ] || case "$1" in *"$REFUSED"/*) exit 22 ;; esac
case "$1" in */SHA256SUMS) echo "00  barbet/model.py" ;; *) echo x ;; esac >"$out"
""")
        self.write("var/bin/shasum", "#!/bin/bash\ncat >/dev/null\nexit 0\n")
        self.write("var/bin/security", '#!/bin/bash\n[ -n "${STORED:-}" ] && echo "$STORED"\n')

    def write(self, name, text):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def fetch(self, **extra):
        return self.run_script(self.tmp / "services/ocr/fetch.sh", **extra)

    def test_every_model_is_fetched_and_the_token_is_no_argument(self):
        code, output = self.fetch(STORED="hf_invented")
        self.assertEqual(code, 0, output)
        for name in ("ppocr/det/inference.onnx", "sikadeer/onnx/flash.int8.onnx", "sikadeer_full/barbet/model.py"):
            self.assertTrue((self.tmp / "models" / name).is_file(), name)
        self.assertNotIn("hf_invented", (self.tmp / "curl.log").read_text() + output)
        (self.tmp / "curl.log").unlink()
        self.assertEqual(self.fetch(), (0, ""))  # 全部都在：不下載也不需要 token
        self.assertFalse((self.tmp / "curl.log").exists())

    def test_a_missing_model_fails_the_installation_and_is_named(self):
        for name, extra in (("sikadeer-flash-ocr", {}),
                            ("sikadeer-flash-ocr", {"STORED": "hf_invented", "REFUSED": "sikadeer-flash-ocr"}),
                            ("sikadeer-ocr", {"STORED": "hf_invented", "REFUSED": "sikadeer-ocr"})):
            with self.subTest(name, **extra):
                code, output = self.fetch(**extra)
                self.assertEqual(code, 1, output)
                self.assertIn(f"https://huggingface.co/OpenFormosa/{name},", output)

    def test_only_ci_leaves_the_gated_models_out(self):
        code, output = self.fetch(SKIP_GATED_MODELS="1")
        self.assertEqual(code, 0, output)
        self.assertIn("SKIP_GATED_MODELS", output)
        self.assertFalse((self.tmp / "models/sikadeer").exists())


if __name__ == "__main__":
    unittest.main()
