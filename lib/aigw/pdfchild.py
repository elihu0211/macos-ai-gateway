"""The process that parses one PDF. aigw/pdf.py starts it and says why.

It imports what it needs, closes itself into a sandbox, and only then reads the file: from the path it was
started with, or from its standard input. It answers each line of JSON with one line of JSON, and the pixels
of a page follow the line that announces them.

    python -I -B pdfchild.py PID_OF_THE_PARENT [FILE]
"""
from __future__ import annotations

import ctypes
import importlib
import json
import os
import sys
import threading
import time
from typing import Any, BinaryIO

import pypdfium2

importlib.import_module("PIL.Image")  # what turns a page into a picture: loaded now, while anything may still be read


def close_the_sandbox(file: str | None = None) -> None:
    """From here on this process can read the system, its fonts, its own Python and `file`, and nothing else
    of this Mac: no other file, no network, no other program, no word to another process. There is no way back."""
    folders = ["/System", "/usr/lib", "/usr/share", "/Library/Fonts", os.path.expanduser("~/Library/Fonts"),
               sys.prefix, sys.base_prefix]
    readable = [("subpath", folder) for folder in folders] + ([("literal", file)] if file else [])
    rules = " ".join(f"({how} {json.dumps(os.path.realpath(path), ensure_ascii=False)})" for how, path in readable)
    # process-info has to be denied by name, "deny default" leaves it open: it hands out the environment of every
    # other process of this user, and in the environment of the gateway are its keys. Nothing allows sysctl-read
    profile = f"(version 1)(deny default)(deny process-info*)(allow file-read-metadata)(allow file-read* {rules})"
    error = ctypes.c_char_p()
    # Apple calls sandbox_init deprecated, and names nothing else a program can do this to itself with
    if ctypes.CDLL(None).sandbox_init(profile.encode(), ctypes.c_uint64(0), ctypes.byref(error)):
        raise OSError(f"sandbox_init: {(error.value or b'').decode(errors='replace')}")


def _leave_with(parent: int) -> None:
    """A parser whose worker was killed must go too, also in the middle of a page that takes for ever."""
    while os.getppid() == parent:
        time.sleep(1)
    os._exit(1)


def _send(out: BinaryIO, answer: dict[str, Any], data: bytes = b"") -> None:
    out.write(json.dumps(answer).encode() + b"\n")
    out.write(data)
    out.flush()


def main() -> None:
    threading.Thread(target=_leave_with, args=(int(sys.argv[1]),), daemon=True).start()
    file = os.path.realpath(sys.argv[2]) if len(sys.argv) > 2 else None
    requests, answers = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # whatever a library prints must not get between the answers
    try:
        close_the_sandbox(file)
    except OSError as error:
        _send(answers, {"broken": str(error)})
        return
    source = file or requests.read(int(requests.readline()))
    try:
        document = pypdfium2.PdfDocument(source)
        count = len(document)
        document.init_forms()  # without this the filled-in fields of a PDF form are not drawn
    except Exception as error:  # the kind of error only: what it says may quote the file
        _send(answers, {"refused": type(error).__name__})
        return
    _send(answers, {"count": count})
    for line in requests:
        asked = json.loads(line)
        try:
            if "scale" in asked:
                image = document[asked["page"]].render(scale=asked["scale"]).to_pil().convert("RGB")
                _send(answers, {"width": image.width, "height": image.height}, image.tobytes())
            else:
                # not document[page].get_size(): that unpacks the whole content of the page first, and a file
                # of 1 KB can unpack to hundreds of megabytes
                width, height = document.get_page_size(asked["page"])
                _send(answers, {"width": width, "height": height})
        except Exception as error:
            _send(answers, {"refused": type(error).__name__})


if __name__ == "__main__":
    main()
