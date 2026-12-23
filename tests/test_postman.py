"""The Postman files: they import cleanly, hold no key, and keep up with the API."""
import base64
import json
import pathlib
import re
import sys
import unittest
from typing import Any

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

import worker  # noqa: E402

FOLDER = ROOT / "docs" / "postman"
COLLECTION = json.loads((FOLDER / "macos-ai-gateway.postman_collection.json").read_text())
ENVIRONMENTS = {path.name: json.loads(path.read_text()) for path in FOLDER.glob("*.postman_environment.json")}
VARIABLES = {variable["key"]: variable["value"] for variable in COLLECTION["variable"]}


def requests(items=COLLECTION["item"], auth=COLLECTION["auth"]):
    for item in items:
        inherited = item.get("auth", auth)
        if "item" in item:
            yield from requests(item["item"], inherited)
        else:
            yield item["name"], item, item["request"].get("auth", inherited)


def path(request):
    """`{{gateway}}/v1/documents/{{document_id}}?format=json` as the OpenAPI files write it."""
    return re.sub(r"\{\{(\w+)\}\}", r"{\1}", request["url"]["raw"].split("?")[0].split("}}", 1)[1])


class Collection(unittest.TestCase):
    def test_every_request_is_explained_checked_and_shown(self):
        names = [name for name, _, _ in requests()]
        self.assertEqual(len(names), len(set(names)))
        for name, item, _ in requests():
            with self.subTest(name):
                self.assertTrue(item["request"]["description"].strip())
                scripts = ["\n".join(event["script"]["exec"]) for event in item["event"] if event["listen"] == "test"]
                self.assertIn("pm.test(", "".join(scripts))
                self.assertTrue(item["response"], "no example answer")

    def test_every_variable_is_defined(self):
        used = set(re.findall(r"\{\{(\w+)\}\}", json.dumps(COLLECTION)))
        self.assertLessEqual(used, set(VARIABLES))
        for name, environment in ENVIRONMENTS.items():
            with self.subTest(name):
                self.assertLessEqual({value["key"] for value in environment["values"]}, set(VARIABLES))

    def test_no_key_is_in_the_files(self):
        self.assertEqual("", VARIABLES["api_key"])
        self.assertEqual({"local.postman_environment.json", "server.postman_environment.json"}, set(ENVIRONMENTS))
        for name, environment in ENVIRONMENTS.items():
            with self.subTest(name):
                key = next(value for value in environment["values"] if value["key"] == "api_key")
                self.assertEqual(("", "secret"), (key["value"], key["type"]))
        for file in FOLDER.iterdir():
            self.assertNotRegex(file.read_text(), r"sk-[A-Za-z0-9_-]{8,}|Bearer [A-Za-z0-9]", file.name)

    def test_the_sample_is_the_file_in_the_repository(self):
        data = VARIABLES["sample_image"].removeprefix("data:image/png;base64,")
        self.assertEqual((ROOT / "samples" / "form.png").read_bytes(), base64.b64decode(data))
        for name, item, _ in requests():
            for field in item["request"].get("body", {}).get("formdata", []):
                if field["type"] == "file":
                    with self.subTest(name):
                        self.assertTrue((ROOT / field["src"]).is_file())


class Api(unittest.TestCase):
    def test_every_operation_of_the_openapi_files_has_a_request(self):
        sent = {(item["request"]["method"].lower(), path(item["request"])) for _, item, _ in requests()
                if item["request"]["url"]["raw"].startswith("{{gateway}}")}
        for file in sorted((ROOT / "docs" / "openapi").glob("*.yaml")):
            spec: Any = yaml.safe_load(file.read_text())
            for route, operations in spec["paths"].items():
                for method in operations:
                    with self.subTest(file=file.name, operation=f"{method} {route}"):
                        self.assertIn((method, route), sent)

    def test_calls_through_the_gateway_carry_the_key_and_direct_ones_do_not(self):
        without = {name for name, item, auth in requests()
                   if auth["type"] == "noauth" and item["request"]["url"]["raw"].startswith("{{gateway}}")}
        self.assertEqual({"閘道是否活著", "401 沒有金鑰"}, without)
        for name, item, auth in requests():
            if not item["request"]["url"]["raw"].startswith("{{gateway}}"):
                with self.subTest(name):
                    self.assertEqual("noauth", auth["type"])

    def test_every_call_through_the_gateway_is_open_from_outside(self):
        tunnel: Any = yaml.safe_load((ROOT / "deploy" / "cloudflared.example.yml").read_text())
        public = re.compile(tunnel["ingress"][0]["path"])
        for name, item, _ in requests():
            if item["request"]["url"]["raw"].startswith("{{gateway}}"):
                with self.subTest(name):
                    self.assertRegex(path(item["request"]).replace("{document_id}", "doc_0a1b"), public)

    def test_the_ocr_bodies_are_ones_the_service_takes(self):
        checked = 0
        for name, item, _ in requests():
            request = item["request"]
            if path(request) != "/v1/ocr" or request["body"]["mode"] != "raw":
                continue
            raw = re.sub(r"\{\{(\w+)\}\}", lambda match: VARIABLES[match[1]], request["body"]["raw"])
            body = json.loads(raw)
            with self.subTest(name):
                through_gateway = request["url"]["raw"].startswith("{{gateway}}")
                own = {"task", "dpi", "banned_chars", "char_boxes", "stamp_fields"} & set(body)
                self.assertFalse(through_gateway and own, "the gateway drops these outside extra_body")
                body.update(body.pop("extra_body", {}))  # what the gateway does with it
                worker.OcrRequest.model_validate(body)
            checked += 1
        self.assertGreaterEqual(checked, 5)


if __name__ == "__main__":
    unittest.main()
