"""The memory limits of the OCR service: the budget for request bodies over ASGI, and a limit for every pool."""
import asyncio
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr" / "src"), str(ROOT / "services" / "ocr")]

from starlette.requests import ClientDisconnect  # noqa: E402

import worker  # noqa: E402
from aigw.memory import MB  # noqa: E402
from aigw.queueing import Bodies  # noqa: E402

ASKED = json.dumps({"model": "no-such-model", "messages": []}).encode()


async def post(*messages, length: int | None = len(ASKED)):
    """POST a chat completion to the app -> (status, headers, body, messages left unread)."""
    sent, left = [], list(messages)

    async def receive():
        return left.pop(0)

    async def send(message):
        sent.append(message)

    headers = [] if length is None else [(b"content-length", str(length).encode())]
    await worker.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                      "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
                      "query_string": b"", "root_path": "", "headers": headers, "client": ("127.0.0.1", 1),
                      "server": ("127.0.0.1", 8001)}, receive, send)
    start, *rest = sent
    return (start["status"], {name.decode(): value.decode() for name, value in start["headers"]},
            json.loads(b"".join(message.get("body", b"") for message in rest)), left)


def part(body, more=False):
    return {"type": "http.request", "body": body, "more_body": more}


class RequestBodies(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bodies = Bodies(worker.MAX_BODY, worker.MAX_BODY)
        patcher = mock.patch.object(worker, "bodies", self.bodies)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_when_the_memory_is_taken_the_caller_gets_a_429_it_can_read(self):
        class Other:
            headers = {"content-length": str(worker.MAX_BODY - 10)}

            async def stream(self):
                yield b""

        async with self.bodies.admit(Other()):
            status, headers, body, left = await post(part(ASKED[:9], more=True), part(ASKED[9:]))
        self.assertEqual((status, body["error"]["type"], left), (429, "invalid_request_error", []))
        self.assertGreaterEqual(int(headers["retry-after"]), 1)
        self.assertIn("request bodies", body["error"]["message"])
        self.assertEqual((await post(part(ASKED)))[0], 404)  # there is room again: the model name is looked at

    async def test_the_memory_is_given_back_after_an_answer_an_error_and_a_disconnect(self):
        seen = []

        async def answer(body, request):
            seen.append(self.bodies.used())
            return {}

        with mock.patch.object(worker, "answer", answer):
            self.assertEqual((await post(part(ASKED), length=None))[0], 200)
        self.assertEqual((seen, self.bodies.used()), ([len(ASKED)], 0))
        self.assertEqual((await post(part(b"{}"), length=2))[0], 422)
        self.assertEqual(self.bodies.used(), 0)
        with self.assertRaises(ClientDisconnect):
            await post(part(ASKED[:9], more=True), {"type": "http.disconnect"})
        self.assertEqual(self.bodies.used(), 0)


class Pools(unittest.IsolatedAsyncioTestCase):
    async def test_every_pool_gets_its_own_limit_and_the_full_model_has_none(self):
        limits = []

        class Pool:
            def __init__(self, *args, memory_limit, **others):
                limits.append(memory_limit)

            async def close(self):
                pass

        with tempfile.TemporaryDirectory() as folder, mock.patch.object(worker, "WorkerPool", Pool), \
                mock.patch.object(worker, "DOCUMENTS_DIR", pathlib.Path(folder)):
            async with worker.lifespan(worker.app):
                await asyncio.sleep(0)
        self.assertEqual(limits, [worker.MEMORY[name] * MB for name in ("fast", "dual", "full")])
        self.assertEqual(worker.MEMORY["full"], 0)

    def test_the_default_limits_double_with_coreml_and_a_setting_is_kept(self):
        kept = {name: value for name, value in os.environ.items() if not name.endswith("_MAX_MEMORY_MB")}
        with mock.patch.dict(os.environ, kept, clear=True):
            self.assertEqual(worker.memory_limits(False), {"fast": 4096, "dual": 5120, "full": 0})
            self.assertEqual(worker.memory_limits(True), {"fast": 8192, "dual": 10240, "full": 0})
            with mock.patch.dict(os.environ, {"OCR_FAST_MAX_MEMORY_MB": "6000", "OCR_DUAL_MAX_MEMORY_MB": "0"}):
                self.assertEqual(worker.memory_limits(True), {"fast": 6000, "dual": 0, "full": 0})


if __name__ == "__main__":
    unittest.main()
