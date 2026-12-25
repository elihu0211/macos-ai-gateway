"""Optional native C++17 + GCD preprocessing kernels loaded via ctypes with clean fallback."""
from __future__ import annotations

import contextlib
import ctypes
from collections.abc import Generator
from pathlib import Path

import numpy as np

_LIB_PATH = Path(__file__).resolve().parents[3] / "libpreprocess_native.dylib"
_LIB: ctypes.CDLL | None = None
_TRIED = False


def _load_library() -> ctypes.CDLL | None:
    global _LIB, _TRIED
    if _TRIED:
        return _LIB
    _TRIED = True
    if not _LIB_PATH.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(_LIB_PATH))
        fn = lib.normalize_illumination_rgb_u8
        fn.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_int32,
            ctypes.c_float,
            ctypes.c_void_p,
        ]
        fn.restype = ctypes.c_int32
        skew_fn = lib.estimate_skew_binary_u8
        skew_fn.argtypes = [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_float]
        skew_fn.restype = ctypes.c_float
        lib.slab_pool_create.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
        lib.slab_pool_create.restype = ctypes.c_void_p
        lib.slab_pool_acquire.argtypes = [ctypes.c_void_p]
        lib.slab_pool_acquire.restype = ctypes.c_void_p
        lib.slab_pool_release.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        lib.slab_pool_release.restype = None
        lib.slab_pool_stats.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.slab_pool_stats.restype = None
        lib.slab_pool_destroy.argtypes = [ctypes.c_void_p]
        lib.slab_pool_destroy.restype = None
        _LIB = lib
    except OSError:
        _LIB = None
    return _LIB


def native_available() -> bool:
    """Return True if the compiled native preprocessing library is loaded."""
    return _load_library() is not None


def apply_illumination_into(
    image: np.ndarray,
    bg_small: np.ndarray,
    target: float,
    out: np.ndarray,
) -> bool:
    """Fused bilinear upsample + illumination division into caller-owned C-contiguous RGB uint8 buffer."""
    lib = _load_library()
    if lib is None:
        return False
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        return False
    if bg_small.ndim != 2 or bg_small.dtype != np.uint8:
        return False
    if out.shape != image.shape or out.dtype != np.uint8 or not out.flags["C_CONTIGUOUS"]:
        return False

    src = np.ascontiguousarray(image)
    bg = np.ascontiguousarray(bg_small)
    height, width = src.shape[:2]
    bg_h, bg_w = bg.shape[:2]
    rc = int(
        lib.normalize_illumination_rgb_u8(
            src.ctypes.data,
            bg.ctypes.data,
            height,
            width,
            bg_h,
            bg_w,
            float(target),
            out.ctypes.data,
        )
    )
    return rc == 0


def apply_illumination_native(
    image: np.ndarray,
    bg_small: np.ndarray,
    target: float,
) -> np.ndarray | None:
    """Fused bilinear upsample + illumination division on RGB uint8 via C++ GCD, or None if unavailable."""
    if not native_available():
        return None
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        return None
    src = np.ascontiguousarray(image)
    out = np.empty_like(src)
    return out if apply_illumination_into(src, bg_small, target, out) else None


def estimate_skew_native(ink: np.ndarray, max_angle: float) -> float | None:
    """Estimate skew angle from a 2D uint8 binary ink mask via C++ GCD sparse-ink projection."""
    lib = _load_library()
    if lib is None or ink.ndim != 2 or ink.dtype != np.uint8:
        return None
    src = np.ascontiguousarray(ink)
    height, width = src.shape
    return float(lib.estimate_skew_binary_u8(src.ctypes.data, height, width, float(max_angle)))


class NativeSlabPool:
    """Thread-safe fixed-size C++ slab pool returning zero-copy uint8 NumPy views."""

    def __init__(self, slab_bytes: int, max_slabs: int) -> None:
        lib = _load_library()
        if lib is None:
            raise RuntimeError("libpreprocess_native.dylib is not available")
        handle = lib.slab_pool_create(slab_bytes, max_slabs)
        if not handle:
            raise RuntimeError("slab_pool_create failed")
        self._lib = lib
        self._handle: int | None = int(handle)
        self.slab_bytes = slab_bytes
        self.max_slabs = max_slabs

    @contextlib.contextmanager
    def acquire(self) -> Generator[np.ndarray]:
        """Acquire a fixed-size slab as a zero-copy 1D uint8 NumPy array view."""
        if self._handle is None:
            raise RuntimeError("slab pool is closed")
        ptr = self._lib.slab_pool_acquire(self._handle)
        if not ptr:
            raise MemoryError("slab pool exhausted")
        buf = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint8))
        view = np.ctypeslib.as_array(buf, shape=(self.slab_bytes,))
        try:
            yield view
        finally:
            if self._handle is not None:
                self._lib.slab_pool_release(self._handle, ptr)

    def stats(self) -> dict[str, int]:
        """Return pool counts: total allocated, currently in use, and reuse hits."""
        if self._handle is None:
            return {"total": 0, "in_use": 0, "reuses": 0}
        total = ctypes.c_size_t(0)
        in_use = ctypes.c_size_t(0)
        reuses = ctypes.c_size_t(0)
        self._lib.slab_pool_stats(
            self._handle,
            ctypes.byref(total),
            ctypes.byref(in_use),
            ctypes.byref(reuses),
        )
        return {"total": int(total.value), "in_use": int(in_use.value), "reuses": int(reuses.value)}

    def close(self) -> None:
        if self._handle is not None:
            self._lib.slab_pool_destroy(self._handle)
            self._handle = None

    def __del__(self) -> None:
        self.close()


_A4_SLAB_POOL: NativeSlabPool | None = None


def get_a4_slab_pool(slab_bytes: int = 16 * 1024 * 1024, max_slabs: int = 8) -> NativeSlabPool | None:
    """Return a lazy process-local fixed-size slab pool for A4-class buffers, or None if native lib is absent."""
    global _A4_SLAB_POOL
    if not native_available():
        return None
    if _A4_SLAB_POOL is None:
        _A4_SLAB_POOL = NativeSlabPool(slab_bytes, max_slabs)
    return _A4_SLAB_POOL


def native_stats() -> dict[str, int | bool]:
    """Return native library availability and A4 slab pool telemetry for /health."""
    slab = _A4_SLAB_POOL.stats() if _A4_SLAB_POOL is not None else {"total": 0, "in_use": 0, "reuses": 0}
    return {
        "available": native_available(),
        "slab_total": slab["total"],
        "slab_in_use": slab["in_use"],
        "slab_reuses": slab["reuses"],
    }
