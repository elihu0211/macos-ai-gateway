"""PDFs are parsed in a process of their own (lib/aigw/pdf.py): what it gives back, what it may not do, and how it ends.

    uv run --locked --project services/ocr python -m unittest discover -s tests
"""
import io
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

from aigw import pdf  # noqa: E402
from aigw.settings import Pdf, load  # noqa: E402
from PIL import Image  # noqa: E402


def two_pages() -> bytes:
    pages = [Image.new("RGB", (200, 100), "white"), Image.new("RGB", (100, 300), "black")]
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=72)
    return out.getvalue()


class Parsing(unittest.TestCase):
    def test_the_pages_come_back(self):
        with pdf.Document(two_pages(), load(Pdf, {})) as document:
            self.assertEqual((document.count, document.size(1)), (2, (100.0, 300.0)))
            first, second = document.render(0, 2), document.render(1, 1)
        self.assertEqual((first.size, first.mode, second.size), ((400, 200), "RGB", (100, 300)))
        self.assertEqual((first.getpixel((0, 0)), second.getpixel((0, 0))), ((255, 255, 255), (0, 0, 0)))

    def test_a_file_that_is_no_pdf_and_a_page_it_has_not_are_refused(self):
        with self.assertRaises(pdf.Unreadable):
            pdf.Document(b"%PDF-1.7 not really", load(Pdf, {}))
        with pdf.Document(two_pages(), load(Pdf, {})) as document:
            with self.assertRaises(pdf.Unreadable):
                document.render(7, 1)
            self.assertEqual(document.size(0), (200.0, 100.0))  # it still answers

    def test_it_is_ended_beyond_the_time_and_the_memory_it_may_take(self):
        for limits, word in ((Pdf(pdf_timeout=0, pdf_max_memory_mb=0), "seconds"),
                             (Pdf(pdf_timeout=30, pdf_max_memory_mb=1), "memory")):
            with self.assertRaisesRegex(pdf.Stopped, word):
                pdf.Document(two_pages(), limits)


class Sandbox(unittest.TestCase):
    def test_what_parses_the_file_cannot_read_write_connect_or_start_anything(self):
        # CTL_KERN, KERN_PROCARGS2: the arguments and the environment a process was started with, where the keys are
        attempts = """
import ctypes, os, socket, subprocess, sys
sys.path.insert(0, sys.argv[1])
import pdfchild
def environment_of(pid):
    buffer, size = ctypes.create_string_buffer(1 << 20), ctypes.c_size_t(1 << 20)
    if ctypes.CDLL(None).sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buffer, ctypes.byref(size), None, 0):
        raise PermissionError
def other_processes():
    if ctypes.CDLL(None).proc_listpids(1, 0, ctypes.create_string_buffer(1 << 16), 1 << 16) <= 0:
        raise PermissionError
repository, parent = os.path.realpath(sys.argv[2]), os.getppid()
environment_of(parent), other_processes()  # both work until the sandbox is closed
pdfchild.close_the_sandbox()
for name, attempt in (("read", lambda: open(repository + "/README.md")),
                      ("read by another path", lambda: open("/System/Volumes/Data" + repository + "/README.md")),
                      ("write", lambda: open(repository + "/var-sandbox-test", "w")),
                      ("network", lambda: socket.create_connection(("127.0.0.1", 9), 1)),
                      ("exec", lambda: subprocess.run(["/bin/echo"])), ("fork", lambda: os.fork() or os._exit(0)),
                      ("signal", lambda: os.kill(parent, 0)), ("environment of another", lambda: environment_of(parent)),
                      ("list of processes", other_processes)):
    try:
        attempt()
        print(name + ": allowed")
    except PermissionError:
        print(name + ": denied")
"""
        done = subprocess.run([sys.executable, "-I", "-B", "-c", attempts, str(ROOT / "lib" / "aigw"), str(ROOT)],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.splitlines(), [f"{name}: denied" for name in (
            "read", "read by another path", "write", "network", "exec", "fork", "signal", "environment of another",
            "list of processes")],
            done.stderr)
        self.assertFalse((ROOT / "var-sandbox-test").exists())

    def test_a_parser_that_cannot_close_its_sandbox_reads_nothing_and_says_why(self):
        refused = f"""
import sys
sys.path.insert(0, {str(ROOT / "lib" / "aigw")!r})
import pdfchild
def refuse(file=None):
    raise OSError("sandbox_init: not permitted")
pdfchild.close_the_sandbox = refuse
pdfchild.main()
"""
        with tempfile.TemporaryDirectory() as folder:
            child = pathlib.Path(folder, "refused.py")
            child.write_text(refused, encoding="utf-8")
            large = two_pages() + bytes(1 << 20)  # more than a pipe holds: the parser is gone while this is written
            with mock.patch.object(pdf, "CHILD", str(child)), self.assertLogs("aigw.pdf") as logged, \
                    self.assertRaisesRegex(pdf.Stopped, "could not close its sandbox"):
                pdf.Document(large, load(Pdf, {}))
        self.assertIn("not permitted", "".join(logged.output))

    def test_it_goes_when_the_worker_that_started_it_is_killed(self):
        worker = """
import sys, time
sys.path.insert(0, sys.argv[1])
from aigw import pdf
from aigw.settings import Pdf, load
document = pdf.Document(sys.stdin.buffer.read(), load(Pdf, {}))
print(document.process.pid, flush=True)
time.sleep(60)
"""
        parent = subprocess.Popen([sys.executable, "-c", worker, str(ROOT / "lib")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE)
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        assert parent.stdin and parent.stdout
        self.addCleanup(parent.stdout.close)
        parent.stdin.write(two_pages())
        parent.stdin.close()
        child = int(parent.stdout.readline())
        parent.kill()
        for _ in range(100):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail("the parser outlived its worker")

    def test_it_goes_also_while_it_is_busy_and_does_not_hear_that_its_input_ended(self):
        starter = """
import os, subprocess, sys, time
read, write = os.pipe()  # the parser holds the writing end of its own input, which so never ends
child = subprocess.Popen([sys.executable, "-I", "-B", sys.argv[1], str(os.getpid())], stdin=read,
                         stdout=subprocess.DEVNULL, pass_fds=(write,))
time.sleep(1)  # long enough for it to be inside its sandbox
print(child.pid, flush=True)
time.sleep(60)
"""
        parent = subprocess.Popen([sys.executable, "-c", starter, pdf.CHILD], stdout=subprocess.PIPE)
        self.addCleanup(parent.wait)
        self.addCleanup(parent.kill)
        assert parent.stdout
        self.addCleanup(parent.stdout.close)
        child = int(parent.stdout.readline())
        os.kill(child, 0)  # it is there
        parent.kill()
        for _ in range(100):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(child, signal.SIGKILL)
        self.fail("the parser outlived its worker")


class PdfCache(unittest.TestCase):
    def test_reuses_one_document_for_same_file_and_replaces_on_switch_or_error(self):
        sys.path[:0] = [str(ROOT / "services" / "ocr"), str(ROOT / "services" / "ocr" / "src")]
        from documents import render

        opened = []

        class FakeDoc:
            def __init__(self, path, max_pixels=0):
                self.path = path
                self.closed = False
                opened.append(self)

            def close(self):
                self.closed = True

            def size(self, number):
                return (100.0, 100.0)

            def render(self, number, scale):
                return Image.new("RGB", (100, 100), "white")

        with tempfile.TemporaryDirectory() as folder:
            first = pathlib.Path(folder, "a.pdf")
            second = pathlib.Path(folder, "b.pdf")
            first.write_bytes(two_pages())
            second.write_bytes(two_pages())
            self.addCleanup(render.close_pdf_cache)
            with mock.patch.object(render, "_open_pdf", side_effect=FakeDoc):
                render._render_pdf(render.PageRef(str(first), "application/pdf", 1, 72), 10_000_000)
                render._render_pdf(render.PageRef(str(first), "application/pdf", 2, 72), 10_000_000)
                self.assertEqual(len(opened), 1)
                self.assertFalse(opened[0].closed)
                render._render_pdf(render.PageRef(str(second), "application/pdf", 1, 72), 10_000_000)
                self.assertEqual(len(opened), 2)
                self.assertTrue(opened[0].closed)
                self.assertFalse(opened[1].closed)
                with mock.patch.object(opened[1], "render", side_effect=pdf.Unreadable("bad page")):
                    with self.assertRaises(render.Rejected):
                        render._render_pdf(render.PageRef(str(second), "application/pdf", 1, 72), 10_000_000)
                self.assertTrue(opened[1].closed)


if __name__ == "__main__":
    unittest.main()
