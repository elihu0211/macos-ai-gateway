"""The settings: one file with the defaults, read the same way by the scripts and by the Python services."""
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from dataclasses import fields
from typing import Any, cast, get_args

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from aigw import settings  # noqa: E402
from aigw.settings import Gateway, Ocr, Redact, SettingsError, load, resolve  # noqa: E402
from config import load_config  # noqa: E402

NAMES = [field.name.upper() for group in settings.GROUPS for field in fields(group)]
SHOW = "#!/bin/bash\necho \"$(basename \"$0\") $*\"\nenv\n"


class Values(unittest.TestCase):
    def refused(self, group, **environ):
        with self.assertRaises(SettingsError) as caught:
            load(group, environ)
        return str(caught.exception)

    def test_every_setting_has_one_default_and_one_type(self):
        self.assertEqual(sorted(NAMES), sorted(resolve({})))
        self.assertEqual(len(NAMES), len(set(NAMES)))

    def test_every_core_counts_but_the_efficiency_cores(self):
        for chip, levels, cores in (("M4 Pro", ["Performance", 8, "Efficiency", 4], 8),
                                    ("M5 Max", ["Super", 6, "Performance", 12], 18),
                                    ("no levels", [], os.cpu_count())):
            answers = [[str(len(levels) // 2)], *([levels[at], str(levels[at + 1])] for at in range(0, len(levels), 2))]
            with self.subTest(chip), unittest.mock.patch.object(settings, "_sysctl", side_effect=answers):
                self.assertEqual(settings.performance_cores(), cores)
        with unittest.mock.patch.object(settings, "_sysctl", side_effect=subprocess.CalledProcessError(1, "sysctl")):
            self.assertEqual(settings.performance_cores(), os.cpu_count())

    def test_the_defaults_can_be_used(self):
        for group in settings.GROUPS:
            load(group, {})

    def test_an_address_follows_the_port_it_is_made_of(self):
        self.assertEqual(load(Redact, {"OCR_PORT": "9001"}).redact_ocr_url, "http://127.0.0.1:9001")
        self.assertEqual(load(Ocr, {"GATEWAY_PORT": "4100"}).documents_gateway_url, "http://127.0.0.1:4100")

    def test_an_empty_value_is_no_value(self):
        self.assertEqual(load(Gateway, {"GATEWAY_PORT": ""}), load(Gateway, {}))

    def test_every_setting_that_cannot_be_used_is_named(self):
        message = self.refused(Gateway, GATEWAY_PORT="99999", DISABLE_ENV_LOGIN="True", LOG_DIR="~/logs", BACKUP_KEEP="0",
                               GATEWAY_URL="127.0.0.1:4000")
        for name in ("GATEWAY_PORT", "DISABLE_ENV_LOGIN", "LOG_DIR", "BACKUP_KEEP", "GATEWAY_URL"):
            self.assertIn(name, message)
        self.assertIn("OCR_QUEUE_FAST must be a whole number", self.refused(Ocr, OCR_QUEUE_FAST="many"))
        self.assertIn("REDACT_PDF_DPI must be 72 to 300", self.refused(Redact, REDACT_PDF_DPI="600"))

    def test_a_mistake_in_one_group_leaves_the_others_alone(self):
        load(Ocr, {"REDACT_QUEUE": "many"})


class Pipeline(unittest.TestCase):
    def config(self, text, **environ):
        with tempfile.TemporaryDirectory() as folder:
            file = pathlib.Path(folder, "mine.yaml")
            file.write_text(text, encoding="utf-8")
            with unittest.mock.patch.dict("os.environ", {**environ, "OCR_CONFIG": str(file)}):
                return load_config()

    def test_a_file_of_ones_own_says_only_what_is_different(self):
        shipped, mine = load_config(), self.config("cpu: {det_threads: 2}\nmodels: {ppocr: /weights}")
        self.assertEqual((mine.cpu.det_threads, mine.models.ppocr), (2, pathlib.Path("/weights")))
        self.assertEqual((mine.cpu.reader_a_threads, mine.models.structure, mine.arbiter),
                         (shipped.cpu.reader_a_threads, shipped.models.structure, shipped.arbiter))

    def test_the_settings_of_the_machine_come_after_the_file(self):
        mine = self.config("cpu: {fast_workers: 2, full_workers: 1}\nrecognizer: {traditional_only: false}",
                           OCR_FAST_WORKERS="3", OCR_FULL_WORKERS="2", PPOCR_MODEL_DIR="/other")
        self.assertEqual((mine.cpu.fast_workers, mine.cpu.full_workers, mine.models.ppocr),
                         (3, 2, pathlib.Path("/other")))
        self.assertFalse(mine.recognizer.traditional_only)  # nobody set OCR_LANGUAGES
        for value, enabled in (("", True), ("false", False)):
            self.assertEqual(self.config("coreml: {enabled: true}", OCR_COREML=value).coreml.enabled, enabled, value)


class Scripts(unittest.TestCase):
    """The scripts, in a checkout of their own where every tool is a stub that shows its arguments and environment."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home, self.checkout = self.tmp / "a home", self.tmp / "checkout"
        for name in ("config", "deploy", "gateway", "lib", "scripts"):
            shutil.copytree(ROOT / name, self.checkout / name, ignore=shutil.ignore_patterns(".venv", "__pycache__"))
        for name in ("ocr", "redact", "mlx-ocr"):
            self.write(self.checkout / "services" / name / "service.env", (ROOT / "services" / name / "service.env").read_text())
        self.home.mkdir()
        self.settings = self.home / "settings.env"
        self.bin = self.checkout / "gateway/.venv/bin"  # env.sh puts it first in PATH
        self.stub("python", f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
        self.stub("security", "#!/bin/bash\necho postgresql://litellm:secret@127.0.0.1:5432/litellm\n")

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755)

    def stub(self, name, text=SHOW):
        self.write(self.bin / name, text)

    def run_bash(self, *command, **environ):
        done = subprocess.run(["bash", *command], capture_output=True, text=True, timeout=60, env={
            "PATH": os.environ["PATH"], "HOME": str(self.home), "USER": "tester", "SETTINGS_FILE": str(self.settings), **environ})
        return done.returncode, done.stdout + done.stderr

    def script(self, name, **environ):
        code, output = self.run_bash(str(self.checkout / name), **environ)
        return code, output, dict(line.split("=", 1) for line in output.splitlines() if "=" in line)

    def seen_by_scripts(self, **environ):
        show = "".join(f'printf "%s=%s\\n" {name} "${name}"; ' for name in NAMES)
        code, output = self.run_bash("-c", f'source "{self.checkout}/scripts/env.sh"; {show}', **environ)
        self.assertEqual(code, 0, output)
        return dict(line.split("=", 1) for line in output.splitlines())

    def test_the_scripts_and_python_see_the_same(self):
        for environ in ({}, {"OCR_PORT": "9001", "GATEWAY_PORT": "4100", "PGPORT": "", "LOG_DIR": "/a b/$c"}):
            self.assertEqual(self.seen_by_scripts(**environ), resolve({"HOME": str(self.home), **environ}))

    def test_settings_env_comes_before_the_environment(self):
        self.settings.write_text("GATEWAY_PORT=4200\n")
        seen = self.seen_by_scripts(GATEWAY_PORT="4100", OCR_PORT="9001")
        self.assertEqual((seen["GATEWAY_URL"], seen["OCR_PORT"]), ("http://127.0.0.1:4200", "9001"))

    def test_a_gateway_on_one_address_is_asked_there(self):
        self.assertEqual(self.seen_by_scripts(GATEWAY_HOST="192.0.2.5")["GATEWAY_URL"], "http://192.0.2.5:4000")
        self.assertEqual(self.seen_by_scripts(GATEWAY_HOST="0.0.0.0")["GATEWAY_URL"], "http://127.0.0.1:4000")

    def test_the_gateway_gets_the_ports_and_waits_as_long_as_a_job_may_run(self):
        self.stub("litellm")
        code, output, env = self.script("gateway/run.sh")
        self.assertEqual(code, 0, output)
        self.assertIn("--host 127.0.0.1 --port 4000 --num_workers 1", output)
        self.assertEqual([env[name] for name in ("OCR_API_BASE", "REDACT_API_BASE", "OCR_DOCUMENTS_URL",
                                                 "OCR_REQUEST_TIMEOUT", "REDACT_REQUEST_TIMEOUT", "UI_USERNAME")],
                         ["http://127.0.0.1:8001/v1", "http://127.0.0.1:8002/v1", "http://127.0.0.1:8001/v1/documents",
                          "600", "900", "admin"])
        config = (ROOT / "gateway/config.yaml").read_text(encoding="utf-8")
        for name in re.findall(r"os\.environ/(\w+)", config):
            self.assertTrue(env.get(name), f"gateway/config.yaml reads {name}, which gateway/run.sh does not give")

        _, output, env = self.script("gateway/run.sh", GATEWAY_PORT="4100", OCR_PORT="9001", REDACT_JOB_TIMEOUT="1800")
        self.assertIn("--port 4100", output)
        self.assertEqual((env["OCR_API_BASE"], env["REDACT_REQUEST_TIMEOUT"]), ("http://127.0.0.1:9001/v1", "1800"))

    def gateway_config(self, **environ):
        """The settings file the gateway is started with."""
        self.stub("litellm")
        code, output, _ = self.script("gateway/run.sh", **environ)
        self.assertEqual(code, 0, output)
        found = re.search(r"--config (\S+)", output)
        assert found, output
        return cast("dict[str, Any]", yaml.safe_load((self.checkout / found[1]).read_text(encoding="utf-8")))

    def test_a_new_key_gets_limits(self):
        # as numbers: LiteLLM passes what it reads from the environment on as text, and the database refuses that
        given = self.gateway_config()["litellm_settings"]["default_key_generate_params"]
        self.assertEqual(given, {"max_parallel_requests": 16, "rpm_limit": 600})
        given = self.gateway_config(KEY_MAX_PARALLEL_REQUESTS="4", KEY_RPM_LIMIT="0", TRUST_LOCAL_PROXY="true")
        self.assertEqual(given["litellm_settings"]["default_key_generate_params"], {"max_parallel_requests": 4})
        self.assertEqual(given["general_settings"]["trusted_proxy_ranges"], ["127.0.0.1/32"])
        given = self.gateway_config(KEY_MAX_PARALLEL_REQUESTS="0", KEY_RPM_LIMIT="0")
        self.assertFalse(given["litellm_settings"]["default_key_generate_params"])

    def test_a_new_account_may_use_no_model(self):
        given = self.gateway_config()["litellm_settings"]["default_internal_user_params"]
        self.assertEqual(given, {"models": ["no-default-models"]})

    def test_the_database_gets_no_error_texts(self):
        kept_out = self.gateway_config()["general_settings"]["spend_logs_metadata_fields"]
        self.assertEqual(kept_out, {"exclude": ["error_information"]})

    def test_nothing_turns_on_the_recording_of_content(self):
        self.stub("litellm")
        self.settings.write_text("STORE_PROMPTS_IN_SPEND_LOGS=true\n")
        code, output, env = self.script("gateway/run.sh", LITELLM_LOG="info")
        self.assertEqual((code, env["STORE_PROMPTS_IN_SPEND_LOGS"], env["LITELLM_LOG"]), (0, "false", "info"), output)
        for level in ("DEBUG", "debug", "verbose"):
            code, output, _ = self.script("gateway/run.sh", LITELLM_LOG=level)
            self.assertEqual(code, 1, output)
            self.assertIn("LITELLM_LOG must be", output)
            self.assertNotIn("--port", output)

    def test_the_backup_keeps_as_many_as_asked(self):
        self.stub("pg_dump", '#!/bin/bash\nwhile [ "$1" != -f ]; do shift; done\necho new >"$2"\n')
        for keep, expected, left in (("2", 0, [4]), ("none", 1, [1, 2, 3, 4])):
            backups = self.tmp / f"keep {keep}"
            for day in range(1, 5):
                self.write(backups / f"litellm-2020010{day}-000000.dump", "old")
                os.utime(backups / f"litellm-2020010{day}-000000.dump", (day, day))
            code, output, _ = self.script("scripts/backup.sh", BACKUP_DIR=str(backups), BACKUP_KEEP=keep)
            old = [day for day in range(1, 5) if (backups / f"litellm-2020010{day}-000000.dump").exists()]
            # the new backup is there either way; with a value that cannot be used nothing is deleted
            self.assertEqual((code, old, len(list(backups.iterdir()))), (expected, left, len(left) + 1), output)

    def test_nothing_starts_with_a_setting_that_cannot_be_used(self):
        self.stub("litellm")
        code, output, _ = self.script("gateway/run.sh", API_DOCS="yes")
        self.assertEqual(code, 1, output)
        self.assertIn("API_DOCS must be true or false, not 'yes'", output)
        self.assertNotIn("--port", output)

    def test_a_misspelt_name_in_settings_env_gets_a_hint(self):
        self.settings.write_text("OCR_QUEU_FAST=1\nLITELLM_SALT_ROUNDS=1\nHTTPS_PROXY=http://x\n")
        code, output = self.run_bash("-c", f'source "{self.checkout}/scripts/env.sh"; check_settings')
        self.assertEqual((code, output.count("warning:")), (0, 1), output)
        self.assertIn("did you mean OCR_QUEUE_FAST?", output)


class Lists(unittest.TestCase):
    """What has to be said in more than one place says the same."""

    def test_the_gateway_offers_the_models_of_the_services(self):
        import worker
        from documents.api import Model

        listed = cast("dict[str, Any]", yaml.safe_load((ROOT / "gateway/config.yaml").read_text(encoding="utf-8")))["model_list"]
        self.assertEqual({entry["model_name"] for entry in listed}, {*worker.MODELS, "redact", "paddleocr-vl", "uzhi-ocr"})
        self.assertEqual(set(get_args(Model)), set(worker.MODELS))

    def test_an_ocr_model_has_one_entry_for_chat_and_one_for_the_ocr_route(self):
        # Chat calls stay off the second entry because of its supported_endpoints; for /v1/ocr LiteLLM looks at the
        # weights only. With `order` in place of weights a failed call would reach the service twice.
        import worker

        listed = cast("dict[str, Any]", yaml.safe_load((ROOT / "gateway/config.yaml").read_text(encoding="utf-8")))["model_list"]
        for model in worker.MODELS:
            chat, ocr = [entry for entry in listed if entry["model_name"] == model]
            self.assertEqual((chat["litellm_params"]["model"], chat["litellm_params"]["weight"]), (f"openai/{model}", 0))
            self.assertEqual((ocr["litellm_params"]["model"], ocr["litellm_params"]["weight"]), (f"mistral/{model}", 1))
            self.assertEqual((ocr["model_info"]["supported_endpoints"], ocr["model_info"]["enforce_supported_endpoints"]),
                             (["/v1/ocr"], True))
            self.assertNotIn("model_info", chat)
        self.assertFalse([entry for entry in listed if "order" in entry["litellm_params"]])

    def test_the_tunnel_publishes_the_calling_paths_only(self):
        tunnel = re.search(r"path: (\^.+)", (ROOT / "deploy/cloudflared.example.yml").read_text())
        assert tunnel
        for path in ("/v1/chat/completions", "/v1/ocr", "/v1/models", "/v1/documents", "/health/liveliness",
                     "/v1/documents/doc_0123456789abcdef01234567"):
            self.assertRegex(path, tunnel[1])
        for path in ("/result", "/events", "/deletion-record"):
            self.assertRegex("/v1/documents/doc_0123456789abcdef01234567" + path, tunnel[1])
        # cloudflared matches the path as it was sent, so a pattern with .* would pass these on to the gateway
        for path in ("/v1/documents/../ui", "/v1/documents/x/../../key/info", "/v1/documents/doc_1/../../ui", "/ui",
                     "/key/generate", "/health/readiness"):  # readiness tells about the database
            self.assertNotRegex(path, tunnel[1])

    def test_the_manual_has_every_setting(self):
        for language in ("en", "zh-TW"):
            text = (ROOT / "docs" / language / "configuration.md").read_text(encoding="utf-8")
            missing = [name for name in NAMES if f"`{name}`" not in text]
            self.assertEqual(missing, [], f"docs/{language}/configuration.md")


if __name__ == "__main__":
    unittest.main()
