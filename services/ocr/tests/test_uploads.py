"""分段續傳，整條路徑：閘道轉送（Caddy 邊緣分流契約）、服務、真的 tusd。

需要 var/tusd/tusd（services/ocr/tusd.sh），沒有時略過。
"""
import asyncio
import base64
import pathlib
import re
import socket
import tempfile
import unittest
import urllib.parse

import test_documents_api as harness

ROOT = harness.ROOT

import httpx  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.requests import ClientDisconnect, Request  # noqa: E402
from starlette.responses import JSONResponse, Response  # noqa: E402
from starlette.routing import Route  # noqa: E402

import worker  # noqa: E402
from aigw import errors  # noqa: E402
from documents import uploads  # noqa: E402

TUSD = ROOT / "var" / "tusd" / "tusd"
PATH = "/v1/documents/uploads"
METHODS = ["OPTIONS", "POST", "HEAD", "PATCH", "DELETE"]
HOP = {"connection", "keep-alive", "proxy-authorization", "proxy-connection", "te", "trailer", "transfer-encoding",
       "upgrade", "host"}


def _proxy_route(target: str, client: httpx.AsyncClient):
    """模擬 Caddy 將 /v1/documents/uploads/* 原樣串流給 OCR 服務並補上 X-Gateway-Route。"""
    async def forward(request: Request) -> Response:
        upload_id = request.path_params.get("upload_id")
        if upload_id is not None and not re.fullmatch(r"[0-9a-f]+", upload_id):
            said, sent = errors.answer(404, "no such upload")
            return JSONResponse(said, 404, sent)
        headers = [(name, value) for name, value in request.headers.items()
                   if name not in HOP and name != "x-gateway-route"]
        headers.append(("x-gateway-route", "documents"))
        body = request.stream() if request.method in ("POST", "PATCH") else None
        url = target + request.url.path[len("/v1/documents"):]
        try:
            reply = await client.request(request.method, url, headers=headers, content=body)
        except ClientDisconnect:
            return Response(status_code=499)
        except httpx.HTTPError:
            said, sent = errors.answer(503, "the service cannot be reached, retry later")
            return JSONResponse(said, 503, sent)
        kept = {name: value for name, value in reply.headers.items()
                if name not in HOP and name not in ("content-length", "server", "date")}
        return Response(reply.content, reply.status_code, kept)

    return forward


def metadata(**fields: str) -> str:
    return ",".join(f"{name} {base64.b64encode(value.encode()).decode()}" for name, value in fields.items())


@unittest.skipUnless(TUSD.is_file(), "no tusd; run services/ocr/tusd.sh")
class Resumable(harness.Served):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.uploads = uploads.Uploads(pathlib.Path(folder.name), TUSD)
        await self.uploads.start()
        self.addAsyncCleanup(self.uploads.stop)
        worker.app.state.uploads = self.uploads
        self.addCleanup(setattr, worker.app.state, "uploads", None)
        client = httpx.AsyncClient(trust_env=False)
        self.addAsyncCleanup(client.aclose)
        forward = _proxy_route(self.base + "/v1/documents", client)
        front = Starlette(routes=[Route(path, forward, methods=METHODS)
                                  for path in (PATH, PATH + "/{upload_id}")])
        self.front = await self.serve(front)

    async def tus(self, method, path, key: str | None = "sk-alice", body=None, **headers):
        sent = {"Tus-Resumable": "1.0.0"} | {name.replace("_", "-"): value for name, value in headers.items()}
        return await self.call(method, path, key, body, sent, self.front)

    async def create(self, data=harness.PNG, key="sk-alice", **fields):
        status, headers, body = await self.tus("POST", PATH, key, Upload_Length=str(len(data)),
                                               Upload_Metadata=metadata(filename="scan.png", **fields))
        self.assertEqual(status, 201, body)
        return headers["Location"]

    async def piece(self, location, offset, data, key="sk-alice"):
        return await self.tus("PATCH", location, key, data, Upload_Offset=str(offset),
                              Content_Type="application/offset+octet-stream")

    def stored(self):
        return b"".join(path.read_bytes() for path in self.uploads.data.iterdir())

    async def test_pieces_become_a_document_and_the_plain_copy_goes(self):
        location = await self.create(metadata='{"ref": "a1"}')
        status, headers, _ = await self.piece(location, 0, harness.PNG[:20])
        self.assertEqual((status, headers["Upload-Offset"], headers["Document-Id"]), (204, "20", None))
        status, headers, _ = await self.tus("HEAD", location)
        self.assertEqual((status, headers["Upload-Offset"], headers["Upload-Length"]),
                         (200, "20", str(len(harness.PNG))))
        status, headers, _ = await self.piece(location, 20, harness.PNG[20:])
        self.assertEqual(status, 204)
        document = headers["Document-Id"]
        status, _, body = await self.call("GET", f"/v1/documents/{document}")
        self.assertEqual((status, body["filename"], body["bytes"], body["metadata"]),
                         (200, "scan.png", len(harness.PNG), {"ref": "a1"}))
        self.assertEqual(self.stored(), b"")
        status, headers, _ = await self.tus("HEAD", location)  # 漏收最後回應的呼叫端還查得到
        self.assertEqual((status, headers["Document-Id"]), (200, document))

    async def test_a_dropped_connection_is_resumed_from_what_arrived(self):
        location = await self.create()
        host = urllib.parse.urlsplit(self.front)
        with socket.create_connection((host.hostname, host.port)) as line:
            line.sendall((f"PATCH {location} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer sk-alice\r\n"
                          "Tus-Resumable: 1.0.0\r\nUpload-Offset: 0\r\nContent-Type: application/offset+octet-stream\r\n"
                          f"Content-Length: {len(harness.PNG)}\r\n\r\n").encode() + harness.PNG[:30])
            await asyncio.sleep(0.5)
        await asyncio.sleep(0.5)
        status, headers, _ = await self.tus("HEAD", location)
        self.assertEqual(status, 200)
        offset = int(headers["Upload-Offset"])
        self.assertLessEqual(offset, 30)
        status, headers, _ = await self.piece(location, offset, harness.PNG[offset:])
        self.assertEqual(status, 204)
        self.assertTrue(headers["Document-Id"])

    async def test_an_upload_belongs_to_its_owner(self):
        location = await self.create()
        for method in ("HEAD", "DELETE"):
            self.assertEqual((await self.tus(method, location, "sk-bob"))[0], 404)
        self.assertEqual((await self.piece(location, 0, harness.PNG, "sk-bob"))[0], 404)
        self.assertEqual((await self.tus("HEAD", location, None))[0], 401)
        self.assertEqual((await self.tus("HEAD", location, "sk-alice-2"))[0], 200)

    async def test_what_would_be_refused_is_refused_before_the_bytes(self):
        for code, key, length, fields in ((401, "sk-nobody", "10", {}), (413, "sk-alice", "10001", {}),
                                          (400, "sk-alice", "0", {}), (403, "sk-limited", "10", {}),
                                          (422, "sk-alice", "10", {"dpi": "5000"}),
                                          (422, "sk-alice", "10", {"model": "gpt"})):
            status, _, body = await self.tus("POST", PATH, key, Upload_Length=length,
                                             Upload_Metadata=metadata(**fields))
            self.assertEqual(status, code, body)
        self.assertEqual(self.uploads.pending(), [])

    async def test_offsets_sizes_and_cancelling(self):
        location = await self.create()
        self.assertEqual((await self.piece(location, 5, b"123"))[0], 409)
        self.assertEqual((await self.piece(location, 0, harness.PNG + b"more"))[0], 413)
        self.assertEqual((await self.tus("DELETE", location))[0], 204)
        self.assertEqual((await self.tus("HEAD", location))[0], 404)
        self.assertEqual(self.stored(), b"")

    async def test_a_file_that_is_no_document_is_dropped(self):
        data = b"plain text, not a picture"
        location = await self.create(data)
        self.assertEqual((await self.piece(location, 0, data))[0], 415)
        self.assertEqual((await self.tus("HEAD", location))[0], 404)
        self.assertEqual(self.stored(), b"")

    async def test_a_full_queue_is_finished_by_asking_again(self):
        self.reader.release.clear()
        for _ in range(2):  # max_active
            self.assertEqual((await self.piece(await self.create(), 0, harness.PNG))[0], 204)
        location = await self.create()
        status, headers, _ = await self.piece(location, 0, harness.PNG)
        self.assertEqual((status, headers["Retry-After"]), (429, "30"))
        self.reader.release.set()
        for _ in range(100):
            if not self.store.active():
                break
            await asyncio.sleep(0.05)
        status, headers, _ = await self.tus("HEAD", location)
        self.assertEqual(status, 200)
        self.assertTrue(headers["Document-Id"])

    async def test_an_abandoned_upload_expires(self):
        location = await self.create()
        await self.piece(location, 0, harness.PNG[:10])
        now = self.uploads.clock()
        self.uploads.clock = lambda: now + uploads.IDLE + 1
        await self.uploads.sweep()
        self.assertEqual((await self.tus("HEAD", location))[0], 404)
        self.assertEqual(self.stored(), b"")

    async def test_a_large_piece_that_is_refused_still_says_why(self):
        location = await self.create()
        big = b"0" * (8 << 20)
        self.assertEqual((await self.piece(location, 0, big, "sk-nobody"))[0], 401)
        self.assertEqual((await self.piece(location, 7, big))[0], 409)
        self.assertEqual((await self.piece(location, 0, big))[0], 413)
