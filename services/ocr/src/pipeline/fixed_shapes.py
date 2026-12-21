"""Fixed-shape ONNX Runtime sessions on the GPU of Apple silicon.

ONNX Runtime's CoreML provider gives a model to the GPU only when it knows every shape. With a free dimension it leaves
nodes such as Resize, Softmax and Slice on the CPU, and Core ML optimises again for each new shape, which costs 100 to
450 ms a time. So the free dimensions are pinned and one session is built for each shape of a short list; a caller pads
its input up to the smallest shape that holds it (`fit`) and cuts the padding off the output.

The Neural Engine takes nothing here: ONNX Runtime keeps the FP32 of the model, and Core ML does not run an FP32 program
there. `CPUAndGPU` says so, instead of leaving it to `ALL`.

Whatever fits no shape, a build that fails and a run that fails go to the CPU session the caller made.
"""
from __future__ import annotations

import fcntl
import hashlib
import math
import shutil
import time
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import onnxruntime

from config import ROOT, Coreml

PROVIDER = "CoreMLExecutionProvider"
Shape = tuple[int, ...]


def volume(shape: Sequence[int]) -> int:
    return math.prod(shape)


class FixedShapes:
    """One CoreML session for each shape of a model with a single input, and the CPU session for everything else."""

    def __init__(self, model: Path, cpu: onnxruntime.InferenceSession, shapes: Sequence[Shape], cache: Path):
        self.cpu = cpu
        self.name = cpu.get_inputs()[0].name
        # a free dimension is a name (or None) in ONNX Runtime's shape, a fixed one a number
        self.declared = tuple(cpu.get_inputs()[0].shape)
        self.sessions: dict[Shape, onnxruntime.InferenceSession] = {}
        stat = model.stat()
        # ONNX Runtime does not notice a changed model, so the folder name carries what identifies this one
        key = hashlib.sha1(f"{model.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{onnxruntime.__version__}".encode()).hexdigest()[:16]
        cache.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        with open(cache / ".build.lock", "w") as lock:
            for shape in sorted(set(shapes), key=volume):
                if len(shape) != len(self.declared):
                    print(f"CoreML: {shape} does not fit the input of {model.name}, left out", flush=True)
                    continue
                folder = cache / f"{key}-{'x'.join(map(str, shape))}"
                fcntl.flock(lock, fcntl.LOCK_EX)  # one process compiles; the others find the result
                try:
                    session = self._build(model, shape, folder)
                except Exception as error:  # the CPU reads this shape instead
                    print(f"CoreML: {model.parent.name} {shape} stays on the CPU: {error}", flush=True)
                else:
                    self.sessions[shape] = session
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)
        print(f"CoreML: {model.parent.name} on the GPU for {len(self.sessions)} of {len(set(shapes))} shapes "
              f"({time.monotonic() - started:.0f} s)", flush=True)

    def _build(self, model: Path, shape: Shape, folder: Path) -> onnxruntime.InferenceSession:
        done = folder / ".complete"
        if folder.exists() and not done.exists():
            shutil.rmtree(folder)  # a build that was cut off leaves a folder ONNX Runtime would take for finished
        options = onnxruntime.SessionOptions()
        for size, declared in zip(shape, self.declared):
            if isinstance(declared, str):
                options.add_free_dimension_override_by_name(declared, size)
            elif declared is None:
                raise ValueError("the input has a free dimension without a name")
            elif declared != size:
                raise ValueError(f"the input has {declared} where the shape has {size}")
        provider = (PROVIDER, {"ModelFormat": "MLProgram", "MLComputeUnits": "CPUAndGPU",
                               "ModelCacheDirectory": str(folder)})
        session = onnxruntime.InferenceSession(str(model), options, providers=[provider, "CPUExecutionProvider"])
        session.run(None, {self.name: np.zeros(shape, np.float32)})  # Core ML finishes its work on the first run
        done.touch()
        return session

    def fit(self, shape: Sequence[int], waste: float | None = None) -> Shape | None:
        """The smallest shape that holds `shape`, or None when there is none, or when it is more than `waste` times
        as large. A fixed dimension has to be equal, a free one only has to be at least as large."""
        holds = [s for s in self.sessions
                 if all(b >= a if isinstance(d, str) else b == a for a, b, d in zip(shape, s, self.declared))]
        if not holds:
            return None
        best = min(holds, key=volume)
        return best if waste is None or volume(best) <= waste * volume(shape) else None

    def run(self, tensor: np.ndarray) -> np.ndarray:
        """The first output. A tensor of one of the shapes goes to its GPU session, anything else to the CPU."""
        shape = tuple(tensor.shape)
        session = self.sessions.get(shape)
        if session is not None:
            try:
                return np.asarray(session.run(None, {self.name: tensor})[0])
            except Exception as error:  # not again for this shape
                del self.sessions[shape]
                print(f"CoreML: {shape} failed and moves to the CPU: {error}", flush=True)
        return np.asarray(self.cpu.run(None, {self.name: tensor})[0])


def on_gpu(model: Path, cpu: onnxruntime.InferenceSession, shapes: Sequence[Shape], options: Coreml) -> FixedShapes | None:
    """Sessions on the GPU for the shapes, or None where the CPU does all of it: it is switched off, the provider is
    not in this build of ONNX Runtime, or no shape could be built."""
    if not options.enabled or not shapes:
        return None
    if PROVIDER not in onnxruntime.get_available_providers():
        print("CoreML: this ONNX Runtime has no CoreML provider, the CPU does the work", flush=True)
        return None
    gpu = FixedShapes(model, cpu, shapes, ROOT / options.cache_dir)
    return gpu if gpu.sessions else None
