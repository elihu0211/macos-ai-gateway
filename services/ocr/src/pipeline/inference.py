"""One process owns the CoreML sessions, and the worker processes send it what they have prepared.

Core ML keeps GPU memory for every session a process builds, gigabytes of it, so a session of every shape in every
worker does not fit a small Mac. The workers keep the decoding, the pre- and post-processing and their CPU sessions;
this process builds each shape once. Line requests that are already waiting for a width are read in the same runs;
nothing waits for more of them to arrive.

The arrays go through shared memory, one segment for each worker: a page is 38 MB of floats, which takes over 100 ms
to pass through a socket. The messages beside them are small and go through a Unix socket that only processes with the
key of the service can open. Whatever goes wrong here, a worker reads the input with its CPU session.
"""
from __future__ import annotations

import collections
import multiprocessing
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Sequence
from multiprocessing import shared_memory
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path
from typing import Any

import numpy as np
import onnxruntime

from config import Config, Coreml
from pipeline import fixed_shapes
from pipeline.fixed_shapes import FixedShapes, Shape, smallest

SOCKET = "OCR_INFERENCE_SOCKET"  # set by a service that runs an inference process; its workers inherit it
READY_WAIT = 600  # a first start compiles every shape, minutes on a cold cache
REPLY_WAIT = 120  # a run takes under a second; this one is not coming back
MERGE_LINES = 64  # lines of waiting requests that are read together


def key() -> bytes:
    """The key of the socket. Processes spawned by the service inherit it, and nothing else knows it."""
    return bytes(multiprocessing.current_process().authkey)


# the inference process


class _Request:
    """One call of a worker: `op` is run (a tensor of a built shape) or read (lines, with the classes banned). The
    server itself adds `close` behind the last call of a worker that has gone."""

    def __init__(self, op: str, kind: str, array: np.ndarray, extra: tuple[Any, ...], peer: "_Peer") -> None:
        self.op, self.kind, self.array, self.extra, self.peer = op, kind, array, extra, peer


class _Peer:
    """A connected worker and the segment its arrays are in."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.segment: shared_memory.SharedMemory | None = None
        self.lane: _Lane | None = None  # where its last request went

    def view(self, name: str, shape: Shape) -> np.ndarray:
        if self.segment is None or self.segment.name != name:
            self.close()
            # the worker unlinks the name once it knows we have it, and keeps track of it until then
            self.segment = shared_memory.SharedMemory(name, track=False)
        return np.ndarray(shape, np.float32, buffer=self.segment.buf)

    def reply(self, arrays: Sequence[np.ndarray]) -> None:
        """Put the answer where the input was, which has been read by now."""
        assert self.segment is not None
        places, offset = [], 0
        for array in arrays:
            np.ndarray(array.shape, array.dtype, buffer=self.segment.buf, offset=offset)[...] = array
            places.append((array.shape, array.dtype.str, offset))
            offset += array.nbytes
        self.send(("ok", places))

    def send(self, message: object) -> None:
        try:
            self.connection.send(message)
        except OSError:  # the worker is gone
            pass

    def close(self) -> None:
        """Unmap the segment. An array over it does not stop this, and reading one afterwards ends the process: only
        when no request of this worker is waiting or being run."""
        if self.segment is not None:
            self.segment.close()
            self.segment = None


class _Lane:
    """The requests one thread answers, in the order they came."""

    def __init__(self) -> None:
        self.requests: collections.deque[_Request] = collections.deque()
        self.arrived = threading.Condition()
        self.busy_since: float | None = None


class FlashGpu:
    """SikaDeer-Flash-OCR (vision encoder + CTC head) on the Apple GPU in BF16 via PyTorch MPS."""

    def __init__(self, folder: Path, full_folder: Path | None, vocab_size: int) -> None:
        import torch
        from recognizers.sikadeer_flash_reader import load_torch

        self.dtype = torch.bfloat16
        model = load_torch(folder, vocab_size, fallback=full_folder)
        self.model = model.to("mps", dtype=self.dtype)

    def read(self, tensor: np.ndarray, sizes: np.ndarray, vertical: np.ndarray,
             banned: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return self.read_together([(tensor, sizes, vertical, banned)])[0]

    def read_together(self, groups: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
                      ) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
        """Run one or more Flash batches in a single MPS forward pass, applying each request's own banned mask."""
        import torch

        if len(groups) == 1:
            tensor, sizes, vertical, banned = groups[0]
            tensors_np, sizes_np, vert_np = tensor, np.asarray(sizes, np.int64), np.asarray(vertical, np.bool_)
        else:
            max_h = max(g[0].shape[2] for g in groups)
            max_w = max(g[0].shape[3] for g in groups)
            total = sum(g[0].shape[0] for g in groups)
            tensors_np = np.ones((total, 3, max_h, max_w), np.float32)  # white padding, matching to_tensor()
            offset = 0
            for tensor, _, _, _ in groups:
                b, _, h, w = tensor.shape
                tensors_np[offset:offset + b, :, :h, :w] = tensor
                offset += b
            sizes_np = np.concatenate([np.asarray(g[1], np.int64) for g in groups], axis=0)
            vert_np = np.concatenate([np.asarray(g[2], np.bool_) for g in groups], axis=0)
        try:
            with torch.inference_mode():
                x = torch.from_numpy(tensors_np).to("mps", dtype=self.dtype)
                sz = torch.from_numpy(sizes_np).to("mps")
                vert = torch.from_numpy(vert_np).to("mps")
                log_probs_t, lengths_t = self.model(x, sz, vert)
                log_probs_all = log_probs_t.float().cpu().numpy()
                lengths_all = lengths_t.cpu().numpy()
        finally:
            torch.mps.empty_cache()
        out: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
        offset = 0
        for tensor, _, _, banned in groups:
            b = tensor.shape[0]
            log_probs = log_probs_all[:, offset:offset + b, :]
            lengths = lengths_all[offset:offset + b]
            offset += b
            if len(banned):
                log_probs = log_probs.copy()
                log_probs[:, :, banned] = -np.inf
            best = log_probs.argmax(2).T
            score = np.exp(np.take_along_axis(log_probs, best.T[:, :, None], axis=2)[..., 0].T)
            out.append((best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)))
        return out


def build_flash_from(folder: Path, full_folder: Path | None, vocab_size: int) -> FlashGpu | None:
    """Load SikaDeer-Flash onto MPS BF16 if available and weights exist; otherwise None."""
    try:
        import torch

        if not torch.backends.mps.is_available():
            return None
        has_own = (folder / "model.safetensors").is_file()
        has_full = full_folder is not None and (full_folder / "model.safetensors").is_file()
        if not has_own and not has_full:
            return None
        return FlashGpu(folder, full_folder, vocab_size)
    except Exception as error:  # workers keep their CPU ONNX session
        print(f"inference: flash on GPU disabled: {error}", flush=True)
        return None


def build_flash(config: Config) -> FlashGpu | None:
    """Build SikaDeer-Flash on MPS BF16 from config, or None when unavailable."""
    import json

    charset = config.models.sikadeer / "charset.json"
    if not charset.is_file():
        return None
    try:
        vocab_size = 1 + len(json.loads(charset.read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        print(f"inference: cannot read flash charset: {error}", flush=True)
        return None
    return build_flash_from(config.models.sikadeer, config.models.sikadeer_full, vocab_size)


class _Server:
    """A thread for each session, so that runs of different shapes overlap: with one thread for all of them the same
    pages take about 15 % longer (measured on an M5 Max)."""

    def __init__(self, gpu: dict[str, FixedShapes], flash: Any = None) -> None:
        self.gpu = gpu
        self.flash = flash
        self.lanes: dict[object, _Lane] = {None: _Lane()}  # None: for what has no session
        self.ready = threading.Event()
        self.reads = self.merged = 0

    def accept(self, listener: Listener) -> None:
        while True:
            try:
                connection = listener.accept()
            except (OSError, EOFError, multiprocessing.AuthenticationError):
                time.sleep(0.1)  # a worker that died while it connected, or an error that stays and must not take a core
                continue
            threading.Thread(target=self.receive, args=(_Peer(connection),), daemon=True).start()

    def receive(self, peer: _Peer) -> None:
        """One thread for each worker. A worker waits for its answer, so it has one request here at a time."""
        self.ready.wait()
        try:
            shapes: dict[str, list[Shape]] = {kind: sorted(gpu.sessions) for kind, gpu in self.gpu.items()}
            if self.flash is not None:
                shapes["flash"] = [()]
            peer.connection.send(("ready", shapes))
            while True:
                op, kind, name, shape, *extra = peer.connection.recv()
                self.put(_Request(op, kind, peer.view(name, shape), tuple(extra), peer))
        except (EOFError, OSError):
            pass
        finally:  # a worker that was killed may have a request waiting: the thread that reads it closes the segment
            self.put(_Request("close", "", np.empty(0, np.float32), (), peer))

    def lane(self, request: _Request) -> _Lane:
        """A worker has one request here at a time, so what closes its segment only has to follow the last one."""
        if request.op == "close":
            return request.peer.lane or self.lanes[None]
        if request.op == "flash":
            return self.lanes.get("flash", self.lanes[None])
        return self.lanes.get((request.kind, self.bucket(request)), self.lanes[None])

    def put(self, request: _Request) -> None:
        lane = request.peer.lane = self.lane(request)
        with lane.arrived:
            lane.requests.append(request)
            lane.arrived.notify()

    def bucket(self, request: _Request) -> Shape | None:
        gpu = self.gpu.get(request.kind)
        return gpu.fit((1, *request.array.shape[1:])) if gpu else None

    def take(self, lane: _Lane) -> list[_Request]:
        """The next request, and for lines / Flash the waiting ones that fit together."""
        with lane.arrived:
            while not lane.requests:
                lane.arrived.wait()
            group = [lane.requests.popleft()]
            if group[0].op == "read":
                bucket, lines = self.bucket(group[0]), len(group[0].array)
                for request in list(lane.requests):
                    if (request.op == "read" and lines + len(request.array) <= MERGE_LINES
                            and self.bucket(request) == bucket):
                        lane.requests.remove(request)
                        group.append(request)
                        lines += len(request.array)
            elif group[0].op == "flash":
                lines = len(group[0].array)
                max_h, max_w = group[0].array.shape[2], group[0].array.shape[3]
                if max_h * max_w <= 512 * 512:
                    for request in list(lane.requests):
                        if request.op != "flash":
                            continue
                        rh, rw = request.array.shape[2], request.array.shape[3]
                        if rh * rw > 512 * 512 or lines + len(request.array) > MERGE_LINES:
                            continue
                        nh, nw = max(max_h, rh), max(max_w, rw)
                        if (lines + len(request.array)) * nh * nw > 16 * 64 * 1280:
                            continue
                        lane.requests.remove(request)
                        group.append(request)
                        lines += len(request.array)
                        max_h, max_w = nh, nw
            return group

    def answer(self, group: list[_Request]) -> None:
        """Answer the requests of `group`, taking each out once it is answered: a worker that had a second answer, an
        error after its result, would take the one after for the answer to its next call."""
        if group[0].op == "close":
            peer = group.pop().peer
            peer.close()
            peer.connection.close()  # one that is still there, because its request could not be received, stops waiting
            return
        if group[0].op == "flash":
            if self.flash is None:
                raise RuntimeError("flash is not built")
            if len(group) == 1:
                sizes, vertical, banned = group[0].extra
                best, score, lengths = self.flash.read(group[0].array, sizes, vertical, banned)
                group[0].peer.reply([best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)])
                group.pop()
                return
            if hasattr(self.flash, "read_together"):
                results = self.flash.read_together([(r.array, r.extra[0], r.extra[1], r.extra[2]) for r in group])
            else:
                results = [self.flash.read(r.array, r.extra[0], r.extra[1], r.extra[2]) for r in group]
            for best, score, lengths in results:
                group[0].peer.reply([best.astype(np.int32), score.astype(np.float32), lengths.astype(np.int32)])
                group.pop(0)
            return
        gpu = self.gpu[group[0].kind]
        if group[0].op == "run":
            group[0].peer.reply([gpu.run(group[0].array)])
            group.pop()
            return
        results = gpu.read_together([(request.array, request.extra[0]) for request in group])
        before = self.reads
        self.reads += len(group)
        self.merged += len(group) - 1
        for best, score in results:
            group[0].peer.reply([best.astype(np.int32), score.astype(np.float32)])
            group.pop(0)
        if before // 500 != self.reads // 500:
            print(f"inference: {self.reads} requests for lines, {self.merged} of them read with another", flush=True)

    def start(self) -> None:
        """Answer what arrives, from now on."""
        self.lanes.update({(kind, shape): _Lane() for kind, gpu in self.gpu.items() for shape in gpu.sessions})
        if self.flash is not None:
            self.lanes["flash"] = _Lane()
        for lane in self.lanes.values():
            threading.Thread(target=self.work, args=(lane,), daemon=True).start()
        self.ready.set()

    def work(self, lane: _Lane) -> None:
        while True:
            group = self.take(lane)
            kind = group[0].kind
            lane.busy_since = time.monotonic()
            try:
                self.answer(group)
            except Exception as error:  # the workers read it on the CPU
                print(f"inference: {kind} failed: {error}", flush=True)
                for request in group:
                    request.peer.send(("error", str(error)))
            lane.busy_since = None

    def watch(self, limit: float) -> None:
        """A Core ML call that never returns would stop every worker: exit, and the service starts a new process."""
        while True:
            time.sleep(5)
            for lane in list(self.lanes.values()):
                started = lane.busy_since
                if started is not None and time.monotonic() - started > limit:
                    print(f"inference: a run has taken over {limit:.0f} s, giving up", flush=True)
                    os._exit(1)


def build(config: Config) -> dict[str, FixedShapes]:
    """The GPU sessions of the detector and of reader A, one for each shape."""
    from pipeline.detector import cpu_session  # the detector imports this module

    options, ppocr = config.coreml, config.models.ppocr
    wanted: dict[str, tuple[int, list[Shape]]] = {
        "det": (config.cpu.det_threads, [(1, 3, h, w) for h, w in options.det_shapes]),
        "rec": (config.cpu.reader_a_threads,
                [(options.rec_batch, 3, config.recognizer.a_height, w) for w in options.rec_widths]),
    }
    built = {}
    for kind, (threads, shapes) in wanted.items():
        model = ppocr / kind / "inference.onnx"
        gpu = fixed_shapes.on_gpu(model, cpu_session(model, threads), shapes, options)
        if gpu:
            built[kind] = gpu
    return built


def serve(address: str, config: Config) -> None:
    """The inference process."""
    parent = multiprocessing.parent_process()
    if parent is not None:  # it must not outlive a service that was killed
        threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()
    Path(address).unlink(missing_ok=True)  # left by the process this one replaces
    server = _Server({})
    with Listener(address, family="AF_UNIX", backlog=64, authkey=key()) as listener:
        # workers may connect while the shapes are compiled; they are answered when that is done
        threading.Thread(target=server.accept, args=(listener,), daemon=True).start()
        server.gpu = build(config)
        server.flash = build_flash(config)
        server.start()
        server.watch(REPLY_WAIT)


class InferenceProcess:
    """Starts the inference process, starts it again when it dies, and stops it with the service."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.folder = tempfile.mkdtemp(prefix="ocr-")  # only this user can enter it
        self.address = os.path.join(self.folder, "inference")
        os.environ[SOCKET] = self.address
        self.closing = threading.Event()
        self.process = self._start()
        threading.Thread(target=self._keep, daemon=True).start()

    def _start(self) -> Any:
        process = multiprocessing.get_context("spawn").Process(target=serve, args=(self.address, self.config),
                                                                daemon=True)
        process.start()
        return process

    def _keep(self) -> None:
        delay = 1.0
        while not self.closing.is_set():
            started = time.monotonic()
            self.process.join()
            if self.closing.is_set():
                return
            # one that dies as soon as it starts is not started again and again without a pause
            delay = 1.0 if time.monotonic() - started > 300 else min(60.0, delay * 2)
            print(f"inference process exited ({self.process.exitcode}), starting another in {delay:.0f} s", flush=True)
            if self.closing.wait(delay):
                return
            self.process = self._start()

    def alive(self) -> bool:
        return self.process.is_alive()

    def close(self) -> None:
        self.closing.set()
        self.process.kill()
        self.process.join(10)
        os.environ.pop(SOCKET, None)
        shutil.rmtree(self.folder, ignore_errors=True)


# the workers


class Link:
    """The connection of one worker process to the inference process, and its shared memory."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.lock = threading.RLock()  # the detector and reader A run in different threads
        self.connection: Connection | None = None
        self.shapes: dict[str, list[Shape]] | None = None
        self.segment: shared_memory.SharedMemory | None = None
        self.named = False  # does the segment still have a name?

    def built(self, wait: float = 0) -> dict[str, list[Shape]] | None:
        """The shapes the inference process has built, or None while it is not there. Waits up to `wait` seconds."""
        if self.shapes is not None:
            return self.shapes
        deadline = time.monotonic() + wait
        with self.lock:
            try:
                while self.connection is None:
                    try:
                        self.connection = Client(self.address, family="AF_UNIX", authkey=key())
                    except (FileNotFoundError, ConnectionRefusedError):  # not listening yet
                        if time.monotonic() >= deadline:
                            return None
                        time.sleep(0.1)
                if self.shapes is None:
                    if not self.connection.poll(max(0.0, deadline - time.monotonic())):
                        return None
                    _, self.shapes = self.connection.recv()
            except (EOFError, OSError, multiprocessing.AuthenticationError) as error:
                self._drop(error)
            return self.shapes

    def call(self, op: str, kind: str, array: np.ndarray, *extra: object) -> list[np.ndarray] | None:
        """Send float32 `array`; the arrays of the answer, or None when there is none."""
        with self.lock:
            if self.built() is None:
                return None
            assert self.connection is not None
            try:
                segment = self._segment(array.nbytes)
                np.ndarray(array.shape, np.float32, buffer=segment.buf)[...] = array
                self.connection.send((op, kind, segment.name, array.shape, *extra))
                if not self.connection.poll(REPLY_WAIT):
                    raise TimeoutError(f"no answer in {REPLY_WAIT} s")
                status, value = self.connection.recv()
                self._unname()  # both ends hold it now: nothing is left behind, whichever of them is killed
                if status != "ok":
                    print(f"inference: {kind} {array.shape} goes to the CPU: {value}", flush=True)
                    return None
                return [np.ndarray(shape, dtype, buffer=segment.buf, offset=offset).copy()
                        for shape, dtype, offset in value]
            except (EOFError, OSError, TimeoutError) as error:
                self._drop(error)
                return None

    def _segment(self, size: int) -> shared_memory.SharedMemory:
        if self.segment is None or self.segment.size < size:
            self._release()
            self.segment = shared_memory.SharedMemory(create=True, size=size)
            self.named = True
        return self.segment

    def _unname(self) -> None:
        if self.named and self.segment is not None:
            self.segment.unlink()
            self.named = False

    def _release(self) -> None:
        if self.segment is not None:
            self._unname()
            self.segment.close()
            self.segment = None

    def _drop(self, error: BaseException) -> None:
        print(f"inference: lost ({type(error).__name__}: {error}), the CPU reads until it is back", flush=True)
        if self.connection is not None:
            self.connection.close()
        self.connection = self.shapes = None
        self._release()  # a new process could not open a segment without a name


class Remote:
    """What a worker holds in place of its own `FixedShapes`, with the same `fit`, `run` and `read`."""

    def __init__(self, link: Link, kind: str, cpu: onnxruntime.InferenceSession) -> None:
        self.link, self.kind, self.cpu = link, kind, cpu
        self.name = cpu.get_inputs()[0].name
        self.declared = tuple(cpu.get_inputs()[0].shape)

    def fit(self, shape: Sequence[int], waste: float | None = None) -> Shape | None:
        shapes = self.link.built()
        return smallest(shapes.get(self.kind, []), self.declared, shape, waste) if shapes else None

    def run(self, tensor: np.ndarray) -> np.ndarray:
        answer = self.link.call("run", self.kind, tensor)
        if answer is None:
            return np.asarray(self.cpu.run(None, {self.name: tensor})[0])
        return answer[0]

    def read(self, lines: np.ndarray, banned: Sequence[int]) -> tuple[np.ndarray, np.ndarray] | None:
        if not self.fit((1, *lines.shape[1:])):
            return None
        answer = self.link.call("read", self.kind, lines, np.asarray(banned, np.int32))
        return None if answer is None else (answer[0], answer[1])


class RemoteFlash:
    """Worker-side handle to the SikaDeer-Flash MPS model held by the inference process."""

    def __init__(self, link: Link) -> None:
        self.link = link

    def read(self, tensor: np.ndarray, sizes: np.ndarray, vertical: np.ndarray,
             banned: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
        shapes = self.link.built()
        if not shapes or "flash" not in shapes:
            return None
        answer = self.link.call("flash", "flash", tensor, sizes, vertical, np.asarray(banned, np.int32))
        return None if answer is None else (answer[0], answer[1], answer[2])


_links: dict[str, Link] = {}


def flash_on_gpu(folder: Path, full_folder: Path | None, vocab_size: int,
                 options: Coreml | None) -> FlashGpu | RemoteFlash | None:
    """What runs SikaDeer-Flash on the Apple GPU: in a service, its inference process (`RemoteFlash`); in a standalone
    script, a local `FlashGpu`. None when disabled or unavailable."""
    if options is None or not options.enabled:
        return None
    address = os.environ.get(SOCKET)
    if not address:
        return build_flash_from(folder, full_folder, vocab_size)
    link = _links.setdefault(address, Link(address))
    link.built(READY_WAIT)
    return RemoteFlash(link)


def on_gpu(model: Path, cpu: onnxruntime.InferenceSession, shapes: Sequence[Shape],
           options: Coreml) -> FixedShapes | Remote | None:
    """What does this model's work on the GPU: in a service, its inference process (`Remote`); in a script or a tool
    that has none, sessions of its own. None where the CPU does all of it, see `fixed_shapes.on_gpu`."""
    address = os.environ.get(SOCKET)
    if not address:
        return fixed_shapes.on_gpu(model, cpu, shapes, options)
    if not options.enabled or not shapes:
        return None
    link = _links.setdefault(address, Link(address))
    link.built(READY_WAIT)  # the pool reports itself ready when the GPU is
    return Remote(link, model.parent.name, cpu)  # the models are in det/ and rec/
