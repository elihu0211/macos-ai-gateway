"""原生 Go 閘道（gateway/main.go）設定與測試整合。"""
from __future__ import annotations

import shutil
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))


class NativeGatewayTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("go"), "go toolchain is not installed")
    def test_go_gateway_unit_tests_pass(self) -> None:
        done = subprocess.run(
            ["go", "test", "-v", "./..."],
            cwd=ROOT / "gateway",
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_settings_accepts_keys_file(self) -> None:
        from aigw.settings import Gateway as GatewaySettings, load

        loaded = load(GatewaySettings, {"BIFROST_KEYS_FILE": "/tmp/keys.json"})
        self.assertEqual(loaded.bifrost_keys_file, Path("/tmp/keys.json"))
