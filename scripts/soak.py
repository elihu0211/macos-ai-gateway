#!/usr/bin/env python3
"""Read-only long-run stability and soak monitor for macos-ai-gateway.

Collects service /health status, OCR lane counters, macOS swap / VM pressure,
and process phys_footprint without logging document contents or secrets.

Usage:
    python3 scripts/soak.py --once
    python3 scripts/soak.py --interval 60 --duration 3600
    python3 scripts/soak.py --once --json --max-footprint-gb 36 --max-swap-mb 512
"""
from __future__ import annotations

import argparse
import ctypes
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

# Always query local services directly, ignoring any shell HTTP proxy.
LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SWAP_USED_RE = re.compile(r"used\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*([KMGT])", re.IGNORECASE)
UNITS_TO_MB = {"K": 1.0 / 1024.0, "M": 1.0, "G": 1024.0, "T": 1024.0 * 1024.0}
PROCESS_MATCHES = ("macos-ai-gateway", "uvicorn", "litellm", "pdfchild-native", "spawn_main")


class _Usage(ctypes.Structure):
    """rusage_info_v4 from <sys/resource.h> on macOS."""

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64)
        for name in (
            "user_time system_time pkg_wkups interrupt_wkups pageins wired_size resident_size phys_footprint "
            "proc_start proc_exit child_user child_system child_pkg child_intr child_pageins child_elapsed "
            "diskio_r diskio_w cpu_default cpu_maint cpu_bg cpu_util cpu_legacy cpu_ui cpu_uint billed serviced "
            "logical_writes lifetime_max_phys_footprint instructions cycles billed_energy serviced_energy "
            "interval_max runnable"
        ).split()
    ]


_LIBC: ctypes.CDLL | None = None
if sys.platform == "darwin":
    try:
        _LIBC = ctypes.CDLL(None)
    except OSError:
        _LIBC = None


@dataclass(frozen=True)
class LaneSnapshot:
    pending: int = 0
    done: int = 0
    rejected: int = 0
    avg_s: float | None = None


@dataclass(frozen=True)
class Sample:
    timestamp: str
    ocr_ok: bool
    redact_ok: bool
    gateway_ok: bool
    mlx_ocr_ok: bool | None = None
    lanes: dict[str, LaneSnapshot] = field(default_factory=dict)
    footprint_gb: float | None = None
    swap_used_mb: float | None = None
    vm_pressure: int | None = None
    free_percent: int | None = None
    process_count: int = 0
    alerts: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Thresholds:
    max_footprint_gb: float = 36.0
    max_swap_mb: float = 512.0
    max_pressure: int = 2
    fail_on_rejected: bool = False


def parse_swap_used_mb(text: str) -> float | None:
    """Parse macOS `sysctl vm.swapusage` output into MB used."""
    match = SWAP_USED_RE.search(text)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).upper()
    return round(value * UNITS_TO_MB[unit], 2)


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(
            ["sysctl", "-n", name],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _sysctl_int(name: str) -> int | None:
    text = _sysctl(name)
    return int(text) if text.isdigit() else None


def _footprint_of(pid: int) -> int | None:
    if _LIBC is None:
        return None
    usage = _Usage()
    if _LIBC.proc_pid_rusage(pid, 4, ctypes.byref(usage)) != 0:
        return None
    return int(usage.phys_footprint)


def _matching_pids() -> list[int]:
    try:
        out = subprocess.run(
            ["ps", "-Ao", "pid=,args="],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pids: list[int] = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        cmd = parts[1]
        if "soak.py" in cmd:
            continue
        if any(token in cmd for token in PROCESS_MATCHES):
            pids.append(int(parts[0]))
    return pids


def measure_footprint_gb() -> tuple[float | None, int]:
    """Sum phys_footprint across gateway/OCR/redact processes in GB."""
    pids = _matching_pids()
    if not pids or _LIBC is None:
        return None, len(pids)
    total = 0
    seen = 0
    for pid in pids:
        size = _footprint_of(pid)
        if size is not None:
            total += size
            seen += 1
    if seen == 0:
        return None, 0
    return round(total / (1024 ** 3), 2), seen


def _fetch_json(url: str, timeout: float = 5.0) -> tuple[bool, dict[str, Any] | None]:
    try:
        with LOCAL_OPENER.open(url, timeout=timeout) as response:
            ok = 200 <= getattr(response, "status", 200) < 300
            raw = response.read().decode("utf-8", errors="replace")
            try:
                data = json.loads(raw)
                return ok, data if isinstance(data, dict) else None
            except json.JSONDecodeError:
                return ok, None
    except urllib.error.HTTPError:
        return False, None
    except (OSError, urllib.error.URLError):
        return False, None


def extract_lanes(ocr_health: dict[str, Any] | None) -> dict[str, LaneSnapshot]:
    """Extract lane metrics from OCR /health JSON payload."""
    if not ocr_health:
        return {}
    raw_lanes = ocr_health.get("lanes")
    if not isinstance(raw_lanes, dict):
        return {}
    lanes: dict[str, LaneSnapshot] = {}
    for name, info in raw_lanes.items():
        if not isinstance(info, dict):
            continue
        avg_val = info.get("avg_s")
        avg_s = float(avg_val) if isinstance(avg_val, (int, float)) else None
        lanes[str(name)] = LaneSnapshot(
            pending=int(info.get("pending", 0) or 0),
            done=int(info.get("done", 0) or 0),
            rejected=int(info.get("rejected", 0) or 0),
            avg_s=round(avg_s, 3) if avg_s is not None else None,
        )
    return lanes


def evaluate_alerts(
    sample: Sample,
    thresholds: Thresholds,
    previous: Sample | None = None,
) -> list[str]:
    """Check a sample against alert thresholds and return human-readable messages."""
    alerts: list[str] = []
    if not sample.ocr_ok:
        alerts.append("ocr service unhealthy")
    if not sample.redact_ok:
        alerts.append("redact service unhealthy")
    if not sample.gateway_ok:
        alerts.append("gateway readiness unhealthy")
    if sample.mlx_ocr_ok is False:
        alerts.append("mlx-ocr service unhealthy")
    if sample.footprint_gb is not None and sample.footprint_gb > thresholds.max_footprint_gb:
        alerts.append(f"footprint {sample.footprint_gb:.2f} GB > {thresholds.max_footprint_gb:.2f} GB")
    if sample.swap_used_mb is not None and sample.swap_used_mb > thresholds.max_swap_mb:
        alerts.append(f"swap {sample.swap_used_mb:.2f} MB > {thresholds.max_swap_mb:.2f} MB")
    if sample.vm_pressure is not None and sample.vm_pressure > thresholds.max_pressure:
        alerts.append(f"vm pressure level {sample.vm_pressure} > {thresholds.max_pressure}")
    if thresholds.fail_on_rejected:
        for name, lane in sample.lanes.items():
            prev_rejected = previous.lanes[name].rejected if previous and name in previous.lanes else 0
            if lane.rejected > prev_rejected:
                alerts.append(f"lane {name} rejected increased ({prev_rejected} -> {lane.rejected})")
    return alerts


def take_sample(
    ocr_port: int,
    redact_port: int,
    gateway_port: int,
    thresholds: Thresholds,
    previous: Sample | None = None,
    mlx_ocr_port: int = 8004,
) -> Sample:
    """Take one read-only telemetry snapshot."""
    ocr_ok, ocr_body = _fetch_json(f"http://127.0.0.1:{ocr_port}/health")
    redact_ok, _ = _fetch_json(f"http://127.0.0.1:{redact_port}/health")
    gateway_ok, _ = _fetch_json(f"http://127.0.0.1:{gateway_port}/health/readiness")
    mlx_ocr_ok: bool | None = None
    if mlx_ocr_port > 0:
        mlx_ocr_ok, _ = _fetch_json(f"http://127.0.0.1:{mlx_ocr_port}/health")
    footprint_gb, process_count = measure_footprint_gb()
    swap_used_mb = parse_swap_used_mb(_sysctl("vm.swapusage"))
    vm_pressure = _sysctl_int("kern.memorystatus_vm_pressure_level")
    free_percent = _sysctl_int("kern.memorystatus_level")
    base = Sample(
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        ocr_ok=ocr_ok,
        redact_ok=redact_ok,
        gateway_ok=gateway_ok,
        mlx_ocr_ok=mlx_ocr_ok,
        lanes=extract_lanes(ocr_body),
        footprint_gb=footprint_gb,
        swap_used_mb=swap_used_mb,
        vm_pressure=vm_pressure,
        free_percent=free_percent,
        process_count=process_count,
    )
    alerts = evaluate_alerts(base, thresholds, previous=previous)
    return Sample(**{**base.__dict__, "alerts": alerts})


def summarize(samples: list[Sample]) -> dict[str, Any]:
    """Aggregate summary stats across collected samples."""
    if not samples:
        return {"samples": 0, "alerts_total": 0}
    footprints = [s.footprint_gb for s in samples if s.footprint_gb is not None]
    swaps = [s.swap_used_mb for s in samples if s.swap_used_mb is not None]
    first, last = samples[0], samples[-1]
    done_delta = sum(
        max(0, last.lanes[n].done - first.lanes[n].done)
        for n in last.lanes
        if n in first.lanes
    )
    rejected_delta = sum(
        max(0, last.lanes[n].rejected - first.lanes[n].rejected)
        for n in last.lanes
        if n in first.lanes
    )
    return {
        "samples": len(samples),
        "footprint_min_gb": min(footprints) if footprints else None,
        "footprint_max_gb": max(footprints) if footprints else None,
        "footprint_delta_gb": round(footprints[-1] - footprints[0], 2) if len(footprints) >= 2 else 0.0,
        "swap_max_mb": max(swaps) if swaps else None,
        "done_delta": done_delta,
        "rejected_delta": rejected_delta,
        "alerts_total": sum(len(s.alerts) for s in samples),
    }


def _format_sample(sample: Sample) -> str:
    mlx_str = "" if sample.mlx_ocr_ok is None else f" mlx={'ok' if sample.mlx_ocr_ok else 'DOWN'}"
    svc = (
        f"ocr={'ok' if sample.ocr_ok else 'DOWN'} "
        f"redact={'ok' if sample.redact_ok else 'DOWN'} "
        f"gw={'ok' if sample.gateway_ok else 'DOWN'}{mlx_str}"
    )
    mem = f"fp={sample.footprint_gb:.2f}GB" if sample.footprint_gb is not None else "fp=n/a"
    swp = f"swap={sample.swap_used_mb:.2f}MB" if sample.swap_used_mb is not None else "swap=n/a"
    prs = f"press={sample.vm_pressure}" if sample.vm_pressure is not None else "press=n/a"
    free = f"free={sample.free_percent}%" if sample.free_percent is not None else "free=n/a"
    lanes = " ".join(
        f"{name}({lane.pending}/{lane.done}/rej={lane.rejected})"
        for name, lane in sorted(sample.lanes.items())
    )
    status = "ALERT: " + "; ".join(sample.alerts) if sample.alerts else "ok"
    return f"{sample.timestamp} | {svc} | {mem} {swp} {prs} {free} | {lanes} | {status}"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only soak monitor for macos-ai-gateway")
    parser.add_argument("--once", action="store_true", help="Take one sample and exit")
    parser.add_argument("--interval", type=float, default=60.0, help="Seconds between samples (default: 60)")
    parser.add_argument("--samples", type=int, default=0, help="Number of samples to collect (0 = unlimited)")
    parser.add_argument("--duration", type=float, default=0.0, help="Maximum runtime in seconds (0 = unlimited)")
    parser.add_argument("--ocr-port", type=int, default=8001)
    parser.add_argument("--redact-port", type=int, default=8002)
    parser.add_argument("--gateway-port", type=int, default=4000)
    parser.add_argument("--mlx-ocr-port", type=int, default=8004)
    parser.add_argument("--max-footprint-gb", type=float, default=36.0)
    parser.add_argument("--max-swap-mb", type=float, default=512.0)
    parser.add_argument("--max-pressure", type=int, default=2)
    parser.add_argument("--fail-on-rejected", action="store_true")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    thresholds = Thresholds(
        max_footprint_gb=args.max_footprint_gb,
        max_swap_mb=args.max_swap_mb,
        max_pressure=args.max_pressure,
        fail_on_rejected=args.fail_on_rejected,
    )
    max_samples = 1 if args.once else args.samples
    deadline = (time.monotonic() + args.duration) if args.duration > 0 else None
    samples: list[Sample] = []
    previous: Sample | None = None

    try:
        while True:
            sample = take_sample(
                ocr_port=args.ocr_port,
                redact_port=args.redact_port,
                gateway_port=args.gateway_port,
                thresholds=thresholds,
                previous=previous,
                mlx_ocr_port=args.mlx_ocr_port,
            )
            samples.append(sample)
            previous = sample
            if args.json:
                print(json.dumps(asdict(sample), ensure_ascii=False), flush=True)
            else:
                print(_format_sample(sample), flush=True)
            if max_samples and len(samples) >= max_samples:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            sleep_for = args.interval
            if deadline is not None:
                sleep_for = min(sleep_for, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0:
                time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass

    summary = summarize(samples)
    if args.json:
        print(json.dumps({"summary": summary}, ensure_ascii=False), flush=True)
    else:
        print(f"summary: {json.dumps(summary, ensure_ascii=False)}", flush=True)
    return 1 if summary["alerts_total"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
