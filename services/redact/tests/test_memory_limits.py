"""The memory limits of the de-identification service: the budget for request bodies, and a limit for the workers."""
import json
import pathlib
import sys
import unittest
from typing import Any
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "clients" / "python" / "src"),
                str(ROOT / "services" / "redact" / "src"), str(ROOT / "services" / "redact")]

import worker  # noqa: E402
from aigw.memory import MB  # noqa: E402
from aigw.queueing import Bodies  # noqa: E402

ASKED = json.dumps({"model": "no-such-model", "messages": []}).encode()


class Large:
    """A request that takes nearly the whole budget of the test below."""

    headers = {"content-length": str(worker.MAX_BODY - 10)}

    async def stream(self):
        yield b""


async def post(*parts: bytes) -> tuple[int, dict[str, str], Any, int]:
    """POST a chat completion to the app in parts -> (status, headers, body, parts left unread)."""
    sent: list[Any] = []
    left = [{"type": "http.request", "body": part, "more_body": number < len(parts)}
            for number, part in enumerate(parts, start=1)]

    async def receive():
        return left.pop(0)

    async def send(message):
        sent.append(message)

    await worker.app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
                      "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
                      "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8002),
                      "headers": [(b"content-length", str(sum(map(len, parts))).encode())]}, receive, send)
    start, *rest = sent
    return (start["status"], {name.decode(): value.decode() for name, value in start["headers"]},
            json.loads(b"".join(message.get("body", b"") for message in rest)), len(left))


class MemoryLimits(unittest.IsolatedAsyncioTestCase):
    async def test_when_the_memory_is_taken_the_caller_gets_a_429_it_can_read(self):
        bodies = Bodies(worker.MAX_BODY, worker.MAX_BODY)
        with mock.patch.object(worker, "bodies", bodies):
            async with bodies.admit(Large()):
                status, headers, body, left = await post(ASKED[:9], ASKED[9:])
            self.assertEqual((status, body["error"]["type"], left), (429, "invalid_request_error", 0))
            self.assertGreaterEqual(int(headers["retry-after"]), 1)
            self.assertIn("request bodies", body["error"]["message"])
            self.assertEqual((await post(ASKED))[0], 404)  # there is room again: the model name is looked at
            self.assertEqual((await post(b"{}"))[0], 422)
        self.assertEqual(bodies.used(), 0)

    async def test_the_workers_get_the_limit(self):
        limits = []

        class Pool(worker.Unstarted):
            def __init__(self, *args: object, memory_limit: int, **others: object) -> None:
                limits.append(memory_limit)

        with mock.patch.object(worker, "WorkerPool", Pool), mock.patch.dict(worker.state):
            async with worker.lifespan(worker.app):
                pass
        self.assertEqual(limits, [worker.MEMORY * MB])


if __name__ == "__main__":
    unittest.main()
