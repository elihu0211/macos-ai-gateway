"""Bifrost（Go）閘道＋Caddy 邊緣分流組態與身分解析測試。"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_render():
    spec = importlib.util.spec_from_file_location("bifrost_render", ROOT / "gateway" / "bifrost" / "render.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BifrostGatewayTests(unittest.TestCase):
    def test_bifrost_config_zero_content_logging_and_loopback_only(self) -> None:
        render = _load_render()
        cfg = render.build_bifrost_config(
            master_key="sk-test-master",
            ports={"OCR_PORT": 8001, "REDACT_PORT": 8002, "MLX_OCR_PORT": 8004},
            timeouts={"OCR_REQUEST_TIMEOUT": 600, "REDACT_REQUEST_TIMEOUT": 900, "MLX_OCR_REQUEST_TIMEOUT": 600},
        )
        self.assertTrue(cfg["client"]["disable_content_logging"])
        self.assertFalse(cfg["client"]["enforce_governance_header"])
        self.assertEqual(
            set(cfg["client"]["header_filter_config"]["allowlist"]),
            {"x-tenant-id", "x-priority", "x-project-id"},
        )

        vks = cfg["governance"]["virtual_keys"]
        self.assertEqual(len(vks), 1)
        self.assertEqual(vks[0]["value"], "sk-bf-sk-test-master")
        self.assertTrue(vks[0]["disable_content_logging"])

        cfg_bf = render.build_bifrost_config(
            master_key="sk-bf-already-prefixed",
            ports={"OCR_PORT": 8001, "REDACT_PORT": 8002, "MLX_OCR_PORT": 8004},
            timeouts={"OCR_REQUEST_TIMEOUT": 600, "REDACT_REQUEST_TIMEOUT": 900, "MLX_OCR_REQUEST_TIMEOUT": 600},
        )
        self.assertEqual(cfg_bf["governance"]["virtual_keys"][0]["value"], "sk-bf-already-prefixed")

        self.assertEqual(set(cfg["providers"].keys()), {"local-ocr", "local-redact", "local-mlx-ocr"})
        for prov in cfg["providers"].values():
            self.assertTrue(prov["custom_provider_config"]["is_key_less"])
            self.assertTrue(prov["network_config"]["base_url"].startswith("http://127.0.0.1:"))

        rules = {r["id"]: r for r in cfg["governance"]["routing_rules"]}
        self.assertIn("route-pp-ocr", rules)
        self.assertEqual(rules["route-pp-ocr"]["cel_expression"], 'model == "pp-ocr"')
        self.assertEqual(rules["route-pp-ocr"]["targets"][0]["provider"], "local-ocr")
        self.assertIn("route-redact", rules)
        self.assertEqual(rules["route-redact"]["targets"][0]["provider"], "local-redact")
        self.assertIn("route-uzhi-ocr", rules)
        self.assertEqual(rules["route-uzhi-ocr"]["targets"][0]["provider"], "local-mlx-ocr")

    def test_extra_keys_file_loads_and_enforces_zero_content_logging(self) -> None:
        render = _load_render()
        with tempfile.TemporaryDirectory() as tmp:
            keys_path = Path(tmp) / "keys.json"
            keys_path.write_text(json.dumps([
                {"name": "app-a", "value": "sk-app-a-123", "models": ["pp-ocr", "hybrid-ocr"]},
                {"name": "app-b", "value": "sk-bf-app-b-456"},
            ]), encoding="utf-8")
            extra = render.load_extra_keys(keys_path)
            cfg = render.build_bifrost_config(
                master_key="sk-master",
                ports={"OCR_PORT": 8001, "REDACT_PORT": 8002, "MLX_OCR_PORT": 8004},
                timeouts={"OCR_REQUEST_TIMEOUT": 600, "REDACT_REQUEST_TIMEOUT": 900, "MLX_OCR_REQUEST_TIMEOUT": 600},
                extra_keys=extra,
            )
        vks = {k["name"]: k for k in cfg["governance"]["virtual_keys"]}
        self.assertEqual(set(vks.keys()), {"master", "app-a", "app-b"})
        self.assertEqual(vks["app-a"]["value"], "sk-bf-sk-app-a-123")
        self.assertEqual(vks["app-b"]["value"], "sk-bf-app-b-456")
        self.assertTrue(all(v["disable_content_logging"] is True for v in vks.values()))
        self.assertEqual(vks["app-a"]["provider_configs"][0]["allowed_models"], ["pp-ocr", "hybrid-ocr"])

    def test_bifrost_caddyfile_routes_and_validates(self) -> None:
        render = _load_render()
        text = render.build_caddyfile(listen_host="127.0.0.1", listen_port=4000, bifrost_port=4001, ocr_port=8001)
        self.assertIn("admin off", text)
        self.assertIn("http://:4000", text)
        self.assertIn("bind 127.0.0.1", text)
        self.assertIn("header_up X-Gateway-Route documents", text)
        self.assertIn("header_up X-Bifrost-Models 1", text)
        self.assertIn("header_up x-bf-passthrough-extra-params true", text)
        self.assertIn("header_up x-bf-eh-x-tenant-id {http.request.header.X-Tenant-Id}", text)
        self.assertIn("respond 404", text)

        caddy = shutil.which("caddy")
        if caddy:
            with tempfile.TemporaryDirectory() as tmp:
                cfg_file = Path(tmp) / "Caddyfile"
                cfg_file.write_text(text, encoding="utf-8")
                proc = subprocess.run(
                    [caddy, "validate", "--config", str(cfg_file), "--adapter", "caddyfile"],
                    capture_output=True, text=True, check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_identity_strips_bifrost_local_provider_prefix(self) -> None:
        ocr_root = str(ROOT / "services" / "ocr")
        if ocr_root not in sys.path:
            sys.path.insert(0, ocr_root)
        from documents.identity import Gateway

        def fake_get(path: str, _headers):
            if path == "/v1/models":
                return 200, {"data": [{"id": "local-ocr/pp-ocr"}, {"id": "local-redact/redact"}, {"id": "uzhi-ocr"}]}
            return 404, {}

        gw = Gateway("http://127.0.0.1:4000", get=fake_get)
        caller = asyncio.run(gw.identify({"authorization": "Bearer sk-bf-test"}))
        self.assertTrue(caller.master)
        self.assertTrue(caller.owner.startswith("key:"))
        self.assertTrue(caller.may_use("pp-ocr"))
        self.assertTrue(caller.may_use("redact"))
        self.assertTrue(caller.may_use("uzhi-ocr"))
        self.assertFalse(caller.may_use("unknown-model"))

    def test_settings_accepts_bifrost_port_and_keys_file(self) -> None:
        lib_root = str(ROOT / "lib")
        if lib_root not in sys.path:
            sys.path.insert(0, lib_root)
        from aigw.settings import Gateway as GatewaySettings
        from aigw.settings import SettingsError, load

        loaded = load(GatewaySettings, {"BIFROST_INTERNAL_PORT": "4001"})
        self.assertEqual(loaded.bifrost_internal_port, 4001)

        with self.assertRaisesRegex(SettingsError, "BIFROST_INTERNAL_PORT"):
            load(GatewaySettings, {"BIFROST_INTERNAL_PORT": "99999"})


if __name__ == "__main__":
    unittest.main()
