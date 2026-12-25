"""Optional native C++17 + GCD preprocessing kernels loaded via ctypes with clean fallback."""
from __future__ import annotations

import ctypes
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
        _LIB = lib
    except OSError:
        _LIB = None
    return _LIB


def native_available() -> bool:
    """Return True if the compiled native preprocessing library is loaded."""
    return _load_library() is not None


def apply_illumination_native(
    image: np.ndarray,
    bg_small: np.ndarray,
    target: float,
) -> np.ndarray | None:
    """Fused bilinear upsample + illumination division on RGB uint8 via C++ GCD, or None if unavailable."""
    lib = _load_library()
    if lib is None:
        return None
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8:
        return None
    if bg_small.ndim != 2 or bg_small.dtype != np.uint8:
        return None

    src = np.ascontiguousarray(image)
    bg = np.ascontiguousarray(bg_small)
    out = np.empty_like(src)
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
    return out if rc == 0 else None
