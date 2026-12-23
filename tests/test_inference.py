"""The inference process and the workers' side of it: what goes through shared memory comes back, waiting line
requests are read together, and a worker reads on its CPU when the process is not there. No model and no CoreML
provider is needed: the server runs in a thread with fake sessions."""
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from multiprocessing.connection import Listener
from typing import Any, cast
from unittest import mock

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "services" / "ocr" / "src"))

from pipeline import inference  # noqa: E402
from test_coreml_shapes import FREE, Session, shapes  # noqa: E402

PAGE = ["batch", 3, "height", "width"]


def reading(tensor):  # class 1 with the value of the line, 8 pixels a frame
    out = np.zeros((tensor.shape[0], tensor.shape[3] // 8, 3), np.float32)
    out[:, :, 1] = tensor[:, 0, 0, ::8]
    return out


def fake_gpu():
    det = shapes(Session(PAGE), [(1, 3, 64, 64)], lambda *_: Session(PAGE, lambda x: x[:, :1] * 2))
    rec = shapes(Session(FREE), [(2, 3, 48, 320)], lambda *_: Session(FREE, reading))
    return {"det": det, "rec": rec}


class Served(unittest.TestCase):
    """A server in a thread of this process, and the link of one worker to it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.address = str(pathlib.Path(folder.name, "s"))
        self.server = inference._Server(fake_gpu())
        listener = Listener(self.address, family="AF_UNIX", authkey=inference.key())
        self.addCleanup(listener.close)
        threading.Thread(target=self.server.accept, args=(listener,), daemon=True).start()

    def serve(self):
        self.server.start()

    def link(self):
        link = inference.Link(self.address)
        self.addCleanup(link._release)
        return link

    def test_a_page_goes_there_and_its_map_comes_back(self):
        self.serve()
        link = self.link()
        self.assertEqual(link.built(5), {"det": [(1, 3, 64, 64)], "rec": [(2, 3, 48, 320)]})
        remote = inference.Remote(link, "det", cast("Any", Session(PAGE)))
        self.assertEqual(remote.fit((1, 3, 32, 64)), (1, 3, 64, 64))
        page = np.random.default_rng(1).random((1, 3, 64, 64), np.float32)
        for _ in range(2):  # the second time through a segment that no longer has a name
            np.testing.assert_array_equal(remote.run(page), page[:, :1] * 2)

    def test_lines_come_back_as_the_winners_of_their_frames(self):
        self.serve()
        link = self.link()
        link.built(5)
        remote = inference.Remote(link, "rec", cast("Any", Session(FREE)))
        for width in (160, 320):
            read = remote.read(np.full((3, 3, 48, width), 0.5, np.float32), [])
            assert read is not None
            self.assertEqual(read[0].shape, (3, width // 8))
            self.assertTrue((read[0] == 1).all() and (read[1] == 0.5).all())
        self.assertIsNone(remote.read(np.zeros((1, 3, 48, 640), np.float32), []))  # no shape is that wide

    def test_waiting_requests_are_read_together_and_each_gets_its_own(self):
        links = [self.link() for _ in range(3)]
        answers: list[Any] = [None] * 3

        def ask(number):
            links[number].built(5)
            lines = np.full((1, 3, 48, 320), (number + 1) / 10, np.float32)
            answers[number] = links[number].call("read", "rec", lines, np.zeros(0, np.int32))

        workers = [threading.Thread(target=ask, args=(n,)) for n in range(3)]
        self.server.ready.set()  # answered, but nothing is read until all three wait
        for worker in workers:
            worker.start()
        deadline = time.monotonic() + 5
        while len(self.server.lanes[None].requests) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.server.start()
        for worker in workers:
            worker.join(5)
        self.assertEqual(self.server.merged, 2)
        for number, answer in enumerate(answers):
            np.testing.assert_allclose(answer[1], (number + 1) / 10, rtol=1e-6)

    def test_a_worker_that_died_while_waiting_leaves_the_others_one_answer_each(self):
        self.server.ready.set()
        alive, gone = self.link(), self.link()
        alive.built(5)
        gone.built(5)
        none = np.zeros(0, np.int32)
        answers: list[Any] = []

        def ask(value):
            answers.append(alive.call("read", "rec", np.full((1, 3, 48, 320), value, np.float32), none))

        def wait_for(done):
            deadline = time.monotonic() + 5
            while not done() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(done())

        first = threading.Thread(target=ask, args=(0.1,))
        first.start()
        wait_for(lambda: len(self.server.lanes[None].requests) == 1)
        # a second worker asks, and is killed before it is answered; its lines were to be read with the first one's
        assert gone.connection is not None
        gone.connection.send(("read", "rec", gone._segment(1 * 3 * 48 * 320 * 4).name, (1, 3, 48, 320), none))
        wait_for(lambda: len(self.server.lanes[None].requests) == 2)
        peer = self.server.lanes[None].requests[1].peer
        gone.connection.close()
        wait_for(lambda: len(self.server.lanes[None].requests) == 3)  # the server has noticed
        self.assertIsNotNone(peer.segment)  # still mapped: its request is waiting to be read
        self.server.start()
        first.join(5)
        for value in (0.5, 0.9):
            ask(value)
        for value, answer in zip((0.1, 0.5, 0.9), answers, strict=True):
            self.assertIsNotNone(answer)
            np.testing.assert_allclose(answer[1], value, rtol=1e-6)
        wait_for(lambda: peer.segment is None)  # closed once nothing reads it

    def test_a_long_run_holds_no_other_shape_up(self):
        going = threading.Event()
        self.addCleanup(going.set)

        def slow(page):
            going.wait(5)
            return page[:, :1] * 2

        self.server.gpu["det"] = shapes(Session(PAGE), [(1, 3, 64, 64)], lambda *_: Session(PAGE, slow))
        self.serve()
        pages, lines = self.link(), self.link()
        pages.built(5)
        lines.built(5)
        answers: list[Any] = []
        page = threading.Thread(target=lambda: answers.append(
            pages.call("run", "det", np.ones((1, 3, 64, 64), np.float32))))
        page.start()
        read = lines.call("read", "rec", np.full((1, 3, 48, 320), 0.5, np.float32), np.zeros(0, np.int32))
        assert read is not None
        self.assertTrue((read[1] == 0.5).all())
        self.assertEqual(answers, [])  # the page is still being run
        going.set()
        page.join(5)
        self.assertEqual(float(answers[0][0].max()), 2.0)

    def test_a_listener_that_keeps_failing_does_not_take_a_core(self):
        tried = []

        class Broken:
            def accept(self):
                tried.append(1)
                raise OSError("too many open files")

        threading.Thread(target=self.server.accept, args=(Broken(),), daemon=True).start()
        time.sleep(0.25)
        self.assertLess(len(tried), 5)

    def test_a_run_that_fails_there_is_done_here(self):
        self.server.gpu = {"det": cast("Any", type("Broken", (), {
            "sessions": {(1, 3, 64, 64): None}, "fit": lambda self, shape: (1, 3, 64, 64),
            "run": lambda self, tensor: 1 / 0})())}
        self.serve()
        link = self.link()
        link.built(5)
        remote = inference.Remote(link, "det", cast("Any", Session(PAGE, lambda x: x[:, :1] + 1)))
        page = np.zeros((1, 3, 64, 64), np.float32)
        self.assertEqual(float(remote.run(page).max()), 1.0)
        self.assertEqual(float(remote.run(page).max()), 1.0)  # and the link still works

    def test_a_request_nobody_can_receive_is_not_waited_for(self):
        self.serve()
        link = self.link()
        link.built(5)
        with mock.patch.object(self.server, "lane", side_effect=[ZeroDivisionError, self.server.lanes[None]]), \
                mock.patch.object(threading, "excepthook"):
            began = time.monotonic()
            self.assertIsNone(link.call("run", "det", np.zeros((1, 3, 64, 64), np.float32)))
        self.assertLess(time.monotonic() - began, 5)

    def test_a_model_that_was_not_built_is_an_error_not_a_wait(self):
        self.serve()
        link = self.link()
        link.built(5)
        for op, *extra in (("run",), ("read", np.zeros(0, np.int32))):
            self.assertIsNone(link.call(op, "other", np.zeros((1, 3, 64, 64), np.float32), *extra))


class Absent(unittest.TestCase):
    def test_a_worker_reads_on_its_cpu_while_there_is_no_inference_process(self):
        with tempfile.TemporaryDirectory() as folder:
            link = inference.Link(str(pathlib.Path(folder, "nothing")))
            self.assertIsNone(link.built(0.2))
            remote = inference.Remote(link, "det", cast("Any", Session(PAGE, lambda x: x[:, :1] + 1)))
            self.assertIsNone(remote.fit((1, 3, 64, 64)))
            self.assertEqual(float(remote.run(np.zeros((1, 3, 64, 64), np.float32)).max()), 1.0)


if __name__ == "__main__":
    unittest.main()
