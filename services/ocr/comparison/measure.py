"""What the comparison reads from the Mac: memory of the test's processes, memory pressure, and who else is busy.

Memory: every half second the phys_footprint of every process of the service is added up, and every 5 s the
`footprint` tool is run over all of them, which counts shared memory once. The half-second thread is the guard: when
the Mac runs short, or it cannot tell, it kills the process group of the test's service, and nothing else.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# the local services are asked directly, whatever proxy the shell has set
CURVE_EVERY = 10  # seconds between two points of the memory curve
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class Usage(ctypes.Structure):
    """rusage_info_v4 of <sys/resource.h>."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "user_time system_time pkg_wkups interrupt_wkups pageins wired_size resident_size phys_footprint proc_start "
        "proc_exit child_user child_system child_pkg child_intr child_pageins child_elapsed diskio_r diskio_w "
        "cpu_default cpu_maint cpu_bg cpu_util cpu_legacy cpu_ui cpu_uint billed serviced logical_writes "
        "lifetime_max_phys_footprint instructions cycles billed_energy serviced_energy interval_max runnable").split()]


_libc = ctypes.CDLL(None)


def footprint_of(pid: int) -> int | None:
    """phys_footprint in bytes, or None when the process is gone."""
    usage = Usage()
    if _libc.proc_pid_rusage(pid, 4, ctypes.byref(usage)) != 0:
        return None
    return int(usage.phys_footprint)


def _sysctl(name: str) -> str:
    return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()


def sysctl_int(name: str, default: int = 0) -> int:
    text = _sysctl(name)
    return int(text) if text.isdigit() else default


def pressure() -> int:
    """1 normal, 2 warning, 4 critical."""
    return sysctl_int("kern.memorystatus_vm_pressure_level", 1)


def free_percent() -> int:
    """What `memory_pressure -Q` calls the system-wide memory free percentage."""
    return sysctl_int("kern.memorystatus_level", 100)


def host() -> dict[str, Any]:
    return {"chip": _sysctl("machdep.cpu.brand_string"), "model": _sysctl("hw.model"),
            "cores": sysctl_int("hw.ncpu"), "performance_cores": sysctl_int("hw.perflevel0.physicalcpu"),
            "ram_gb": round(sysctl_int("hw.memsize") / 1024 ** 3), "macos": _sysctl("kern.osproductversion")}


def parse_processes(text: str) -> list[tuple[int, int, float, str]]:
    """Lines of `ps -Ao pid=,ppid=,pcpu=,comm=` -> (pid, parent, % of one core, program)."""
    rows = []
    for line in text.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3:
            rows.append((int(parts[0]), int(parts[1]), float(parts[2]), parts[3] if len(parts) > 3 else ""))
    return rows


def processes() -> list[tuple[int, int, float, str]]:
    # comm, not command: the arguments of other people's processes are never read
    out = subprocess.run(["ps", "-Ao", "pid=,ppid=,pcpu=,comm="], capture_output=True, text=True,
                         errors="replace").stdout
    return parse_processes(out)


def tree(root: int, rows: Iterable[tuple[int, int, float, str]]) -> dict[int, str]:
    """`root` and everything under it, each with its program."""
    children: dict[int, list[int]] = {}
    programs: dict[int, str] = {}
    for pid, parent, _, path in rows:
        children.setdefault(parent, []).append(pid)
        programs[pid] = path
    found, todo = [], [root]
    while todo:
        pid = todo.pop()
        found.append(pid)
        todo += children.get(pid, [])
    return {pid: programs.get(pid, "") for pid in found}


def program(path: str) -> str:
    """The name only, without the folders it is in: it goes into the results file."""
    return path.strip().rsplit("/", 1)[-1][:40] or "?"


def roles(root: int, fast: int, inference: bool) -> dict[int, str]:
    """pid -> front, inference, fast or dual, once the service is ready: the order they were started in."""
    pids = sorted(tree(root, processes()))
    out = subprocess.run(["ps", "-o", "pid=,command=", "-p", ",".join(map(str, pids))], capture_output=True,
                         text=True, errors="replace").stdout
    commands = {int(line.split(None, 1)[0]): line for line in out.splitlines() if line.strip()}
    return assign(root, commands, fast, inference)


def assign(root: int, commands: dict[int, str], fast: int, inference: bool) -> dict[int, str]:
    spawned = sorted(pid for pid, command in commands.items() if pid != root and "spawn_main" in command)
    names = (["inference"] if inference else []) + ["fast"] * fast
    found = {root: "front"}
    found.update({pid: names[i] if i < len(names) else "dual" for i, pid in enumerate(spawned)})
    return found


def others_cpu(rows: list[tuple[int, int, float, str]], own_root: int) -> tuple[float, list[str]]:
    """% of one core that processes outside the test take, and the three busiest of them."""
    own = tree(own_root, rows)
    others = sorted(((cpu, path) for pid, _, cpu, path in rows if pid not in own), reverse=True)
    return sum(cpu for cpu, _ in others), [f"{program(path)} {cpu:.0f}%" for cpu, path in others[:3] if cpu >= 20]


def footprint_tool(pids: Iterable[int], scratch: Path) -> int | None:
    """The bytes `footprint` sums over the processes, shared memory once."""
    args = ["footprint", "--noCategories", "-j", str(scratch)]
    for pid in pids:
        args += ["-p", str(pid)]
    scratch.unlink(missing_ok=True)
    subprocess.run(args, capture_output=True)
    try:
        return int(json.loads(scratch.read_text())["total footprint"])
    except (OSError, ValueError, KeyError):  # a process ended while it was read
        return None


def served(health: dict[str, Any]) -> tuple[int, int]:
    """From the /health of an OCR service: requests it has ever finished or refused, and those it has now."""
    lanes = health.get("lanes", {}).values()
    finished = sum(lane.get("done", 0) + lane.get("rejected", 0) for lane in lanes)
    return finished, sum(lane.get("pending", 0) for lane in lanes)


def health(port: int) -> dict[str, Any] | None:
    try:
        with LOCAL.open(f"http://127.0.0.1:{port}/health", timeout=10) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:  # a failed pool answers 503 with the same body
        try:
            return json.load(error)
        except ValueError:
            return None
    except (OSError, ValueError):
        return None


class Neighbour:
    """The installed OCR service, watched and never touched: did it have work since the last look?"""

    def __init__(self, port: int) -> None:
        self.port = port
        self.last: int | None = None
        self.look()

    def look(self) -> tuple[int, bool]:
        """Requests it finished since the last look, or has now; and whether it answers at all."""
        state = health(self.port)
        if state is None:
            self.last = None
            return 0, False
        finished, pending = served(state)
        new = 0 if self.last is None else max(0, finished - self.last)
        self.last = finished
        return new + pending, True


def busy_reasons(load: float, others: float, requests: int, quiet_load: float, max_others: float) -> list[str]:
    """Why a timing taken now would not be the Mac's own; empty when it is idle."""
    reasons = []
    if load >= quiet_load:
        reasons.append(f"load {load:.1f} (idle is below {quiet_load:g})")
    if others >= max_others:
        reasons.append(f"other processes take {others:.0f}% of a core")
    if requests:
        reasons.append(f"the installed OCR service had {requests} requests")
    return reasons


@dataclass(frozen=True)
class Limits:
    min_free: int  # percent of the memory
    max_bytes: int  # of the test's own processes

    def reason(self, level: int, free: int, own: int) -> str | None:
        if level >= 4:
            return "memory pressure is critical"
        if free < self.min_free:
            return f"only {free}% of the memory is free (limit {self.min_free}%)"
        if own > self.max_bytes:
            return f"the test's own processes take {own / 1e9:.1f} GB (limit {self.max_bytes / 1e9:.1f} GB)"
        return None


class Sampler(threading.Thread):
    """Follows one service from its start: peaks, the busiest other processes, and the guard."""

    def __init__(self, root: int, limits: Limits, scratch: Path, kill: Callable[[], None], tool: bool) -> None:
        super().__init__(daemon=True)
        self.root, self.limits, self.scratch, self.kill, self.tool = root, limits, scratch, kill, tool
        self.stop = threading.Event()
        self.peak = self.tool_peak = 0
        self.each: dict[int, int] = {}  # pid -> peak bytes
        self.worst_pressure, self.min_free = 1, 100
        self.aborted: str | None = None
        self.watching = threading.Event()  # set while timed: the others' CPU is collected
        self.follow = threading.Event()  # set while the curve is taken
        self.curve: list[tuple[float, int, dict[int, int]]] = []  # when, pages read by then, pid -> bytes
        self.pages = 0
        self.others: list[float] = []
        self.top: dict[str, float] = {}

    def sample(self) -> None:
        rows = processes()
        pids = tree(self.root, rows)
        total, taken = 0, {}
        for pid in pids:
            size = footprint_of(pid)
            if size is None:
                continue
            total += size
            taken[pid] = size
            self.each[pid] = max(self.each.get(pid, 0), size)
        self.peak = max(self.peak, total)
        if self.follow.is_set() and (not self.curve or time.monotonic() - self.curve[-1][0] >= CURVE_EVERY):
            self.curve.append((time.monotonic(), self.pages, taken))
        level, free = pressure(), free_percent()
        self.worst_pressure, self.min_free = max(self.worst_pressure, level), min(self.min_free, free)
        if reason := self.limits.reason(level, free, total):
            self.aborted = reason
            self.kill()
        if self.watching.is_set():
            cpu, top = others_cpu(rows, os.getpid())
            self.others.append(cpu)
            for entry in top:
                name, share = entry.rsplit(" ", 1)
                self.top[name] = max(self.top.get(name, 0), float(share.rstrip("%")))

    def run(self) -> None:
        # `footprint` can take seconds over gigabytes: it has a thread of its own, so that the guard keeps looking
        tool = threading.Thread(target=self.run_tool, daemon=True) if self.tool else None
        if tool:
            tool.start()
        try:
            while not self.stop.is_set() and not self.aborted:
                self.sample()
                self.stop.wait(0.5)
        except Exception as error:  # a guard that cannot look must not leave the service running
            self.aborted = f"the guard could not read the Mac: {error}"
            self.kill()
        if tool:
            tool.join(60)

    def run_tool(self) -> None:
        while not self.stop.is_set() and not self.aborted:
            if total := footprint_tool(list(tree(self.root, processes())), self.scratch):
                self.tool_peak = max(self.tool_peak, total)
            self.stop.wait(5)
