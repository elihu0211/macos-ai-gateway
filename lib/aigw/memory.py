"""How much memory another process of this user takes, as macOS counts it."""
import ctypes

MB = 1024 * 1024

_system = ctypes.CDLL(None)  # libSystem, which every process has loaded; it holds libproc too


class _Usage(ctypes.Structure):
    """`struct rusage_info_v0` of <sys/resource.h>."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16), ("before", ctypes.c_uint64 * 7),
                ("phys_footprint", ctypes.c_uint64), ("after", ctypes.c_uint64 * 2)]


def footprint(pid: int) -> int:
    """The `phys_footprint` of a process in bytes, or 0 when it is gone.

    Activity Monitor and `footprint` show the same number. Unlike the resident size it counts what the process
    has allocated on the GPU, and what was compressed or swapped out.
    """
    usage = _Usage()
    if _system.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(0), ctypes.byref(usage)) != 0:
        return 0
    return int(usage.phys_footprint)


def memory_pressure_level() -> int:
    """Return macOS VM pressure level: 1=normal, 2=warn, 4=critical (1 on non-macOS or error)."""
    level = ctypes.c_int(1)
    size = ctypes.c_size_t(ctypes.sizeof(level))
    try:
        rc = _system.sysctlbyname(
            b"kern.memorystatus_vm_pressure_level",
            ctypes.byref(level),
            ctypes.byref(size),
            None,
            ctypes.c_size_t(0),
        )
        return int(level.value) if rc == 0 and level.value > 0 else 1
    except AttributeError:
        return 1
