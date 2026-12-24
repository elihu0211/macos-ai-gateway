"""PDFs are parsed in a process of their own.

PDFium reads files that callers made, and pypdfium2 says itself not to give it untrusted ones outside a sandbox.
So the worker that has a PDF starts one process for it (pdfchild.py). That process closes itself into a sandbox
before it sees the file: it cannot read other files, write, connect, start anything or look at other processes.
It is given none of the service's environment, it is ended when it takes too long or too much memory, and what
comes back from it is read as numbers and pixels, never as Python objects.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import math
import os
import select
import subprocess
import sys
import time
from pathlib import Path
from types import TracebackType
from typing import Any, NoReturn, cast

from PIL import Image

from aigw.memory import MB, footprint
from aigw.queueing import WorkerFailed
from aigw.settings import Pdf, load

log = logging.getLogger("aigw.pdf")

_DEFAULT_CHILD = str(Path(__file__).with_name("pdfchild.py"))
CHILD = _DEFAULT_CHILD
NATIVE_CHILD = Path(__file__).with_name("pdfchild-native")
WATCH_EVERY = 0.05  # seconds between two looks at the memory of the parser; a bomb grows by megabytes in that time


class Unreadable(Exception):
    """PDFium cannot open the file, or cannot read that page. Asking again cannot help."""


class Stopped(WorkerFailed):
    """The parser took too long or too much memory, or it died. The worker that asked is fine."""


def _pdfium_lib() -> str | None:
    """Locate the bundled libpdfium.dylib without importing pypdfium2."""
    spec = importlib.util.find_spec("pypdfium2_raw")
    if spec is None or spec.origin is None:
        return None
    candidate = Path(spec.origin).parent / "libpdfium.dylib"
    return str(candidate) if candidate.is_file() else None


class Document:
    """An open PDF. `source` is its bytes, or the path of the file: the parser may then read that file alone.

    No picture of much more than `max_pixels` is taken from the parser, whatever it announces.
    """

    def __init__(self, source: bytes | str, limits: Pdf | None = None, max_pixels: int = 50_000_000) -> None:
        self.limits = limits or load(Pdf)
        self.largest = 2 * max_pixels + 1_000_000  # a page is rounded up to whole pixels, a narrow one by much
        self.received = bytearray()
        file = [source] if isinstance(source, str) else []
        env = {"HOME": os.environ.get("HOME", "/")}
        if CHILD == _DEFAULT_CHILD and NATIVE_CHILD.is_file() and os.access(NATIVE_CHILD, os.X_OK):
            cmd = [str(NATIVE_CHILD), str(os.getpid()), *file]
            if lib := _pdfium_lib():
                env["PDFIUM_LIB"] = lib
        else:
            cmd = [sys.executable, "-I", "-B", CHILD, str(os.getpid()), *file]
        self.process = subprocess.Popen(cmd,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        bufsize=0, env=env)
        try:
            deadline = self._deadline()
            if isinstance(source, bytes):
                self._send(b"%d\n" % len(source))
                self._send(source)
            self.count = self._whole(self._answer(deadline), "count")
        except BaseException:
            self.close()
            raise

    def size(self, number: int) -> tuple[float, float]:
        """Width and height of a page in points, 72 to the inch. The first page is 0."""
        deadline = self._ask({"page": number})
        answer = self._answer(deadline)
        width, height = answer.get("width"), answer.get("height")
        if not isinstance(width, int | float) or not isinstance(height, int | float):
            self._stop("sent nonsense")
        if not (0 <= width < 1e39 and 0 <= height < 1e39) or not math.isfinite(width + height):
            self._stop("sent nonsense")
        return float(width), float(height)

    def render(self, number: int, scale: float) -> Image.Image:
        deadline = self._ask({"page": number, "scale": scale})
        answer = self._answer(deadline)
        width, height = self._whole(answer, "width"), self._whole(answer, "height")
        if not 0 < width * height <= self.largest:
            self._stop("sent a picture of another size than was asked for")
        while len(self.received) < width * height * 3:
            self._more(deadline)
        pixels, self.received = self.received, bytearray()
        if len(pixels) != width * height * 3:
            self._stop("sent nonsense")
        return Image.frombytes("RGB", (width, height), pixels)

    def close(self) -> None:
        self.process.kill()  # it holds nothing that would have to be saved
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            if pipe:
                pipe.close()

    def __enter__(self) -> Document:
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()

    def _deadline(self) -> float:
        return time.monotonic() + self.limits.pdf_timeout

    def _ask(self, question: dict[str, Any]) -> float:
        deadline = self._deadline()
        self._send(json.dumps(question).encode() + b"\n")
        return deadline

    def _send(self, data: bytes) -> None:
        assert self.process.stdin
        rest = memoryview(data)
        try:
            while rest:
                rest = rest[os.write(self.process.stdin.fileno(), rest):]
        except BrokenPipeError:
            return  # it is gone: what it said last, or that it says nothing more, tells why

    def _more(self, deadline: float) -> None:
        """Take what the parser has sent, waiting for it no longer than the parser stays within its limits."""
        assert self.process.stdout
        memory = self.limits.pdf_max_memory_mb
        while True:
            left = max(0.0, deadline - time.monotonic())
            ready = select.select([self.process.stdout], [], [], min(WATCH_EVERY, left))[0]
            if memory and footprint(self.process.pid) > memory * MB:
                self._stop(f"took more than {memory} MB of memory")
            if ready:
                break
            if not left:
                self._stop(f"took more than {self.limits.pdf_timeout} seconds")
        sent = os.read(self.process.stdout.fileno(), MB)
        if not sent:
            self._stop("exited")
        self.received += sent

    def _answer(self, deadline: float) -> dict[str, Any]:
        while (end := self.received.find(b"\n")) < 0:
            if len(self.received) > 1000:
                self._stop("sent nonsense")
            self._more(deadline)
        line = bytes(self.received[:end])
        del self.received[:end + 1]
        try:
            answer = json.loads(line)
        except ValueError:
            self._stop("sent nonsense")
        if not isinstance(answer, dict):
            self._stop("sent nonsense")
        answer = cast("dict[str, Any]", answer)
        if "broken" in answer:
            log.error("the PDF parser could not close its sandbox: %.200s", answer["broken"])
            self._stop("could not close its sandbox")
        if "refused" in answer:
            raise Unreadable(f"PDFium refused it ({answer['refused']!s:.40})")
        return answer

    def _whole(self, answer: dict[str, Any], name: str) -> int:
        value = answer.get(name)
        if type(value) is not int or value < 0:
            self._stop("sent nonsense")
        return value

    def _stop(self, what: str) -> NoReturn:
        self.close()
        log.error("the PDF parser %s; it was ended", what)
        raise Stopped(f"the PDF parser {what}")
