"""Write the OpenAPI description of the documents API, as callers see it through the gateway.

    services/ocr/.venv/bin/python services/ocr/export_openapi.py

The tests fail when docs/openapi/documents.yaml no longer matches the code.
"""
import copy
import json
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
TARGET = ROOT / "docs" / "openapi" / "documents.yaml"
DESCRIPTION = """Upload a PDF or an image, follow its progress and fetch the text. Pages are read in the background.
Every request needs a virtual key of the gateway; a caller only ever sees their own documents.
Guides: docs/en/documents-api.md and docs/zh-TW/documents-api.md."""


def public_spec(app) -> dict:
    """The /v1/documents routes and the schemas they use; the rest of the service is not public."""
    full = copy.deepcopy(app.openapi())
    paths = {path: item for path, item in full["paths"].items() if path.startswith("/v1/documents")}
    for item in paths.values():
        for operation in item.values():
            # FastAPI adds its own shape for invalid fields; the service answers with Error instead
            operation["responses"] = {code: response for code, response in operation["responses"].items()
                                      if "HTTPValidationError" not in json.dumps(response)}
    schemas, wanted = full["components"]["schemas"], {}
    pending = [paths]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            name = str(node.get("$ref", "")).rsplit("/", 1)[-1]
            if name and name not in wanted:
                wanted[name] = schemas[name]
                pending.append(schemas[name])
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return {
        "openapi": full["openapi"],
        "info": {"title": "macos-ai-gateway Documents API", "version": full["info"]["version"],
                 "description": DESCRIPTION, "license": {"name": "MIT"}},
        "servers": [{"url": "http://127.0.0.1:4000", "description": "The gateway, on the server itself"}],
        "paths": paths,
        "components": {"schemas": dict(sorted(wanted.items())),
                       "securitySchemes": full["components"]["securitySchemes"]},
    }


def dump(app) -> str:
    return str(yaml.safe_dump(public_spec(app), sort_keys=False, allow_unicode=True, width=110))


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]
    import worker

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(dump(worker.app))
    print(f"wrote {TARGET.relative_to(ROOT)}")
