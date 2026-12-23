"""Compare where the OCR service does its work, beside the installed services and without touching them.

    cpu           main, CoreML off
    main-gpu      main, CoreML on: every fast process has its own GPU sessions, half as many of them
    port-gpu-det  this branch: one inference process holds all GPU sessions, the detector's included
    port-cpu-det  this branch: the inference process reads the lines, every worker detects on its CPU

Only when --setups names them:

    cpu-x2        cpu with twice as many fast processes, what the GPU has to beat on a Mac with cores to spare
    port-gpu-det-threads, port-cpu-det-threads   the same with a thread for each session in the inference process

Each setup gets its own service on a loopback port of its own, its own CoreML cache and documents folder under
--work, and reads the installed models without writing to them. The full SikaDeer-OCR is never loaded. Phases:

    prepare  first start, which compiles the CoreML shapes (not for cpu)
    memory   peak memory of the whole service while it reads every test page, and how well it read them
    timing   services/ocr/bench.py, --rounds times, in alternating order; only counts on an idle Mac
    flash    hybrid-ocr with SikaDeer-Flash loaded, when --models has it
    soak     the test pages again and again for --soak-minutes: does the memory level off? (not for cpu)

Steps that are done are kept: run the same command again to fill in what failed or was taken on a busy Mac.

Usage: compare.py --pages DIR --work DIR [--models DIR] [--out results.md]   (see --help)
"""
from __future__ import annotations

import argparse
import ast
import base64
import concurrent.futures
import dataclasses
import json
import mimetypes
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from accuracy import SETS, page_files, score
from measure import (LOCAL, Limits, Neighbour, Sampler, busy_reasons, free_percent, health, host, others_cpu,
                     pressure, processes, roles)
from report import render

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
PAGE_SHAPES = [[1024, 1024], [2048, 1536], [1536, 2048]]
PHASES = ("prepare", "memory", "timing", "flash", "soak")
SETTINGS_FILE = Path.home() / "Library/Application Support/macos-ai-gateway/settings.env"


@dataclasses.dataclass(frozen=True)
class Setup:
    tree: str  # main | port
    coreml: bool
    inference: bool
    det_shapes: list[list[int]] | None = None  # None: what the tree ships with
    times: float = 1  # fast processes, times what the service decides; main's documentation says half for its GPU option
    parallel: bool = False  # a thread for each session in the inference process


SETUPS = {
    "cpu": Setup("main", False, False),
    "main-gpu": Setup("main", True, False, times=0.5),
    "port-gpu-det": Setup("port", True, True, PAGE_SHAPES),
    "port-cpu-det": Setup("port", True, True, []),
    "cpu-x2": Setup("main", False, False, times=2),
    "port-gpu-det-threads": Setup("port", True, True, PAGE_SHAPES, parallel=True),
    "port-cpu-det-threads": Setup("port", True, True, [], parallel=True),
}
STANDARD = ("cpu", "main-gpu", "port-gpu-det", "port-cpu-det")


class Failed(Exception):
    """A step that cannot go on."""


# --- pure parts -----------------------------------------------------------------------------------------------


def parse_bench(text: str) -> dict[str, Any]:
    """What services/ocr/bench.py printed."""
    head = re.search(r"concurrency (\d+), requests (\d+): (\{.*\}), total ([\d.]+)s", text)
    if not head:
        raise Failed(f"bench.py printed something else: {text[-300:]!r}")
    speed = re.search(r"throughput ([\d.]+) images/min, latency p50 ([\d.]+)s, p95 ([\d.]+)s", text)
    return {"concurrency": int(head[1]), "requests": int(head[2]), "outcomes": ast.literal_eval(head[3]),
            "seconds": float(head[4]), "per_minute": float(speed[1]) if speed else None,
            "p50": float(speed[2]) if speed else None, "p95": float(speed[3]) if speed else None}


def read_log(text: str) -> tuple[dict[str, list[int]], list[str]]:
    """The shapes each model got onto the GPU, [built, asked for] of the worst process, and the lines that matter."""
    gpu: dict[str, list[int]] = {}
    for kind, built, asked in re.findall(r"CoreML: (det|rec) on the GPU for (\d+) of (\d+) shapes", text):
        if kind not in gpu or int(built) < gpu[kind][0]:
            gpu[kind] = [int(built), int(asked)]
    wanted = re.compile(r"CoreML:|inference|Error|Traceback|leaked|replacing|too much|to the CPU")
    lines = [line.replace(str(Path.home()), "~")[:250] for line in text.splitlines()
             if wanted.search(line) and "onnxruntime:" not in line]
    return gpu, lines


def gpu_problems(setup: Setup, gpu: dict[str, list[int]], lines: list[str]) -> list[str]:
    """A setup that silently ran on the CPU would look like a result."""
    found = []
    if setup.coreml:
        for kind in ["rec"] + (["det"] if setup.det_shapes else []):
            built, asked = gpu.get(kind, [0, 0])
            if not built or built < asked:
                found.append(f"{kind} got {built} of {asked or '?'} shapes onto the GPU")
    elif gpu:
        found.append("CoreML was used although it is off")
    fell_back = re.compile(r"stays on the CPU|goes to the CPU|moves to the CPU|CPU reads until|CPU does the work")
    if any(fell_back.search(line) for line in lines):
        found.append("some work fell back to the CPU, see the log lines")
    if any(re.search(r"replacing|too much", line) for line in lines):
        found.append("a worker process was replaced, see the log lines")
    return found


def settings_value(path: Path, name: str) -> str | None:
    """One value of the installed settings.env, read only."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    found = re.findall(rf'^\s*(?:export\s+)?{name}="?([^"\n#]*)"?', text, re.MULTILINE)
    return found[-1].strip() or None if found else None


def is_done(record: dict[str, Any] | None, signature: dict[str, Any]) -> bool:
    if not record or record.get("signature") != signature:
        return False
    if any(record.get(key) for key in ("skipped", "aborted", "failed", "problems")):
        return False
    return not (record["phase"] == "timing" and record.get("busy"))


def plan(setups: list[str], phases: list[str], rounds: int, flash: bool) -> list[tuple[str, str, int]]:
    """(phase, setup, round) in the order they run. Timing rounds alternate, so that a drift does not favour one."""
    steps: list[tuple[str, str, int]] = []
    for phase in PHASES:
        if phase not in phases or (phase == "flash" and not flash):
            continue
        if phase == "timing":
            for number in range(1, rounds + 1):
                steps += [(phase, name, number) for name in (setups if number % 2 else setups[::-1])]
        else:
            steps += [(phase, name, 0) for name in setups if phase not in ("prepare", "soak") or SETUPS[name].coreml]
    return steps


# --- the service ----------------------------------------------------------------------------------------------


class Service:
    """One OCR service in a process group of its own, so that all of it can be stopped, and nothing else."""

    def __init__(self, command: list[str], folder: Path, env: dict[str, str], log: Path) -> None:
        self.command, self.folder, self.env, self.log = command, folder, env, log

    def __enter__(self) -> "Service":
        with open(self.log, "w") as out:
            self.process = subprocess.Popen(self.command, cwd=self.folder, env=self.env, stdout=out,
                                            stderr=subprocess.STDOUT, start_new_session=True)
        return self

    def kill(self) -> None:
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # nothing of the group is left
            pass

    def __exit__(self, *_: object) -> None:
        try:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGINT)
                try:
                    self.process.wait(60)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            self.kill()
            self.process.wait()


def answers(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def ask(port: int, model: str, page: Path) -> dict[str, Any]:
    mime = mimetypes.guess_type(page.name)[0] or "image/png"
    url = f"data:{mime};base64," + base64.b64encode(page.read_bytes()).decode()
    body = {"model": model, "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}}]}]}
    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with LOCAL.open(request, timeout=600) as answer:
        return json.loads(json.load(answer)["choices"][0]["message"]["content"])


def read_pages(port: int, model: str, pages: dict[str, Path],
               concurrency: int) -> tuple[dict[str, Any], dict[str, int]]:
    results: dict[str, Any] = {}
    errors: dict[str, int] = {}
    pool = concurrent.futures.ThreadPoolExecutor(concurrency)
    try:
        waiting = {pool.submit(ask, port, model, path): name for name, path in pages.items()}
        for number, future in enumerate(concurrent.futures.as_completed(waiting), 1):
            try:
                results[waiting[future]] = future.result()
            except Exception as error:  # counted, so that a setup that drops pages shows it
                kind = str(error.code) if isinstance(error, urllib.error.HTTPError) else type(error).__name__
                errors[kind] = errors.get(kind, 0) + 1
            if number % 20 == 0:
                print(f"    {number}/{len(pages)} pages", flush=True)
    finally:  # no waiting here: stopping the service is what ends the requests that are on their way
        pool.shutdown(wait=False, cancel_futures=True)
    return results, errors


class Run:
    """Everything the steps share."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.work = args.work.resolve()
        self.data = args.pages.resolve()
        self.models = args.models.expanduser().resolve()
        self.out = (args.out or args.work / "results.md").resolve()
        for folder in ("steps", "readings", "logs", "config", "documents"):
            (self.work / folder).mkdir(parents=True, exist_ok=True)
        self.machine = host()
        cores = self.machine["performance_cores"] or self.machine["cores"]
        self.fast = args.workers or min(8, max(1, cores // 2))  # as services/ocr/worker.py decides
        self.dual = max(1, cores // 4)
        self.limits = Limits(args.min_free, int((args.max_gb or self.machine["ram_gb"] * 0.6) * 1e9))
        self.pages = page_files(self.data, args.limit)
        flash = self.models / "sikadeer-flash-ocr"
        self.flash = (flash / "onnx/flash.int8.onnx").is_file() and (flash / "charset.json").is_file()
        self.port_rev = self.git("rev-parse", "HEAD")
        if self.git("status", "--porcelain"):
            self.port_rev += "-changed"
        self.main_rev = self.git("rev-parse", args.main_rev or self.git("merge-base", "HEAD", self.main_ref()))
        self.neighbour = Neighbour(args.production_port)
        # said in the results: with the wrong port, its work would spoil timings unnoticed
        answering = "watched" if self.neighbour.look()[1] else "no answer, so its requests are not seen"
        self.installed = f"port {args.production_port}: {answering}"

    def git(self, *arguments: str) -> str:
        done = subprocess.run(["git", "-C", str(REPO), *arguments], capture_output=True, text=True)
        if done.returncode:
            raise Failed(f"git {' '.join(arguments)}: {done.stderr.strip()}")
        return done.stdout.strip()

    def main_ref(self) -> str:
        for ref in ("refs/remotes/origin/main", "refs/heads/main"):
            if subprocess.run(["git", "-C", str(REPO), "rev-parse", "-q", "--verify", ref],
                              capture_output=True).returncode == 0:
                return ref
        raise Failed("this checkout has no main branch; say which commit with --main-rev")

    def extract_main(self) -> None:
        """main as a folder of its own, beside this checkout."""
        folder = self.work / "main"
        stamp = folder / ".revision"
        if stamp.is_file() and stamp.read_text() == self.main_rev:
            return
        shutil.rmtree(folder, ignore_errors=True)
        archive = self.work / "main.tar"
        self.git("archive", "-o", str(archive), self.main_rev)
        with tarfile.open(archive) as packed:
            packed.extractall(folder, filter="data")
        archive.unlink()
        stamp.write_text(self.main_rev)

    def tree(self, setup: Setup) -> Path:
        return REPO if setup.tree == "port" else self.work / "main"

    def signature(self, name: str, phase: str) -> dict[str, Any]:
        setup = SETUPS[name]
        return {"code": self.port_rev if setup.tree == "port" else self.main_rev,
                "setup": dataclasses.asdict(setup), "fast": self.workers(setup), "dual": self.dual,
                "limit": self.args.limit, "requests": self.args.requests if phase == "timing" else None,
                "minutes": self.args.soak_minutes if phase == "soak" else None}

    def workers(self, setup: Setup) -> int:
        return max(1, int(self.fast * setup.times))

    def environment(self, name: str, flash: bool) -> dict[str, str]:
        """Only what is named here: nothing of the caller's OCR_ settings reaches the test service."""
        setup = SETUPS[name]
        env = {key: os.environ[key] for key in ("HOME", "PATH", "TMPDIR", "USER", "LOGNAME", "LANG")
               if key in os.environ}
        overrides: dict[str, Any] = {"cache_dir": str(self.work / "cache" / name)}
        if setup.det_shapes is not None:
            overrides["det_shapes"] = setup.det_shapes
        if setup.parallel:
            overrides["parallel"] = True
        config = self.work / "config" / f"{name}.yaml"
        config.write_text(json.dumps({"coreml": overrides}))  # JSON is YAML
        tree = self.tree(setup)
        ocr = tree / "services/ocr"
        absent = self.work / "no-model-here"
        env.update({
            "OCR_CONFIG": str(config), "OCR_COREML": "true" if setup.coreml else "false",
            "OCR_FAST_WORKERS": str(self.workers(setup)), "OCR_DUAL_WORKERS": str(self.dual),
            "OCR_PORT": str(self.args.port), "DOCUMENTS_DIR": str(self.work / "documents"),
            "PPOCR_MODEL_DIR": str(self.models / "pp-ocrv6"),
            "ORIENTATION_MODEL_DIR": str(self.models / "orientation"),
            "STRUCTURE_MODEL_DIR": str(self.models / "structure"),
            "SIKADEER_MODEL_DIR": str(self.models / "sikadeer-flash-ocr" if flash else absent),
            "SIKADEER_FULL_MODEL_DIR": str(absent),
            "PYTHONPATH": f"{tree}/lib:{ocr}/src:{ocr}", "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        })
        return env

    def quiet(self, need_idle: bool) -> dict[str, Any]:
        """Wait until the Mac has memory to spare, and for a timing until it is idle too; at most --wait-minutes."""
        args = self.args
        deadline = time.monotonic() + args.wait_minutes * 60
        calm, told = 0, False
        while True:
            load = os.getloadavg()[0]
            others, top = others_cpu(processes(), os.getpid())
            requests, _ = self.neighbour.look()
            level, free = pressure(), free_percent()
            memory = None if level <= 1 and free >= args.start_free else f"memory pressure {level}, {free}% free"
            busy = busy_reasons(load, others, requests, args.quiet_load, args.max_others)
            calm = calm + 1 if not memory and not (need_idle and busy) else 0
            if calm >= (3 if args.wait_minutes else 1) or time.monotonic() >= deadline:
                return {"load": round(load, 1), "others": round(others), "top": top, "busy": busy, "memory": memory}
            if not told and calm == 0:
                print(f"    waiting, at most {args.wait_minutes:g} min: {memory or '; '.join(busy)} {top}", flush=True)
                told = True
            time.sleep(5)

    def wait_ready(self, service: Service, sampler: Sampler) -> None:
        started = time.monotonic()
        while True:
            state = health(self.args.port) or {}
            if state.get("fast") == "ready" and state.get("dual") == "ready":
                return
            if sampler.aborted:
                raise Failed("stopped while it started")
            if service.process.poll() is not None or "failed" in state.values() or time.monotonic() - started > 1800:
                raise Failed("the service did not start, see its log")
            time.sleep(1)

    def bench(self, concurrency: int, requests: int) -> dict[str, Any]:
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NO_PROXY": "127.0.0.1,localhost",
               "OCR_BASE_URL": f"http://127.0.0.1:{self.args.port}/v1", "OCR_API_KEY": "unused",
               "PYTHONDONTWRITEBYTECODE": "1"}
        done = subprocess.run(
            [sys.executable, str(REPO / "services/ocr/bench.py"), "pp-ocr", *map(str, self.pages.values()),
             "-c", str(concurrency), "-n", str(requests)], env=env, capture_output=True, text=True, timeout=7200)
        if done.returncode:
            raise Failed(f"bench.py: {done.stderr.strip().splitlines()[-1:]}")
        row = parse_bench(done.stdout)
        print(f"    {done.stdout.strip().replace(chr(10), '; ')}", flush=True)
        return row

    def warm(self) -> None:
        """Every worker reads something before anything is read for a result."""
        self.bench(8, min(16, self.args.requests[1]))

    def body(self, phase: str, name: str, record: dict[str, Any], sampler: Sampler) -> None:
        if phase == "flash":
            self.read(record, name, "hybrid-ocr", "hybrid-", 4)
            return
        self.warm()
        if phase == "soak":
            self.soak(record, sampler)
        elif phase == "memory":
            self.read(record, name, "pp-ocr", "", 8)
        elif phase == "timing":
            self.neighbour.look()
            sampler.watching.set()
            record["bench"] = []
            for concurrency, requests in zip((1, 8), self.args.requests):
                record["bench"].append(self.bench(concurrency, requests))
            sampler.watching.clear()

    def soak(self, record: dict[str, Any], sampler: Sampler) -> None:
        """Every page again and again, and what the processes take meanwhile."""
        started, pages, errors = time.monotonic(), 0, {}
        sampler.follow.set()
        while time.monotonic() - started < self.args.soak_minutes * 60 and not sampler.aborted:
            results, failed = read_pages(self.args.port, "pp-ocr", self.pages, 8)
            pages += len(results)
            sampler.pages = pages
            for kind, count in failed.items():
                errors[kind] = errors.get(kind, 0) + count
            if not results:
                raise Failed(f"no page was read: {errors}")
        sampler.follow.clear()
        record.update(pages_read=pages, errors=errors, seconds=round(time.monotonic() - started))

    def read(self, record: dict[str, Any], name: str, model: str, prefix: str, concurrency: int) -> None:
        started = time.monotonic()
        results, errors = read_pages(self.args.port, model, self.pages, concurrency)
        seconds = time.monotonic() - started
        record.update(pages_read=len(results), pages=len(self.pages), seconds=round(seconds),
                      errors=errors, per_minute=round(len(results) / seconds * 60, 1))
        (self.work / "readings" / f"{prefix}{name}.json").write_text(json.dumps(results, ensure_ascii=False))
        if results:
            record["accuracy"] = score(self.data, results)

    def step(self, phase: str, name: str, number: int) -> dict[str, Any]:
        setup = SETUPS[name]
        label = f"{phase}-{name}" + (f"-{number}" if number else "")
        record: dict[str, Any] = {"phase": phase, "setup": name, "round": number,
                                  "signature": self.signature(name, phase), "started": time.strftime("%F %T")}
        before = self.quiet(need_idle=phase == "timing")
        if before["memory"]:
            record["skipped"] = f"not enough memory to start: {before['memory']}"
            return record
        if answers(self.args.port):
            record["skipped"] = f"something already answers on port {self.args.port}"
            return record
        record.update(load_before=before["load"], busy=list(before["busy"]) if phase in ("timing", "flash") else [])
        command = [sys.executable, "-m", "uvicorn", "worker:app", "--host", "127.0.0.1", "--port", str(self.args.port)]
        log = self.work / "logs" / f"{label}.log"
        flash = phase == "flash"
        with Service(command, self.tree(setup) / "services/ocr", self.environment(name, flash), log) as service:
            sampler = Sampler(service.process.pid, self.limits, self.work / "footprint.json", service.kill,
                              tool=phase != "timing")
            started = time.monotonic()
            sampler.start()  # loading the models is part of the peak
            who: dict[int, str] = {}
            try:
                self.wait_ready(service, sampler)
                record["ready_after"] = round(time.monotonic() - started)
                who = roles(service.process.pid, self.workers(setup), setup.inference)
                self.body(phase, name, record, sampler)
                if setup.inference and (health(self.args.port) or {}).get("inference") != "running":
                    record.setdefault("problems", []).append("the inference process was not running at the end")
            except (Failed, subprocess.TimeoutExpired, OSError) as error:
                record["failed"] = str(error)
            finally:
                sampler.stop.set()
                sampler.join(120)
        self.finish(record, setup, sampler, who, log)
        return record

    def finish(self, record: dict[str, Any], setup: Setup, sampler: Sampler, who: dict[int, str], log: Path) -> None:
        sizes: dict[str, list[int]] = {}
        for pid, peak in sorted(sampler.each.items()):
            if role := who.get(pid):
                sizes.setdefault(role, []).append(peak)
        if sampler.curve:
            record["curve"] = [
                {"minute": round((at - sampler.curve[0][0]) / 60, 2), "pages": pages, "total": sum(taken.values()),
                 **{role: sum(size for pid, size in taken.items() if who.get(pid) == role)
                    for role in ("inference", "fast", "dual")}} for at, pages, taken in sampler.curve]
        gpu, lines = read_log(log.read_text(errors="replace"))
        record.update(peak=sampler.tool_peak or None, peak_summed=sampler.peak, processes=sizes,
                      worst_pressure=sampler.worst_pressure, min_free=sampler.min_free, gpu=gpu,
                      log_lines=lines if len(lines) <= 40 else lines[:20] + lines[-20:])
        problems = record.setdefault("problems", [])
        if not record.get("failed"):
            problems += gpu_problems(setup, gpu, lines)
        refused = dict(record.get("errors") or {})
        for row in record.get("bench", []):
            refused.update({key: value for key, value in row["outcomes"].items() if key != "ok"})
        if refused:
            problems.append(f"requests failed: {refused}")
        if sampler.aborted:
            record["aborted"] = sampler.aborted
        if record["phase"] in ("timing", "flash"):
            others = sum(sampler.others) / len(sampler.others) if sampler.others else 0.0
            requests, _ = self.neighbour.look()
            record.update(others_cpu=round(others), production_requests=requests,
                          others_top={name: share for name, share in sorted(sampler.top.items(),
                                                                            key=lambda item: -item[1])[:3]})
            during = busy_reasons(0.0, others, requests, self.args.quiet_load, self.args.max_others)
            record["busy"] += [f"while timed, {reason}" for reason in during]

    def steps(self) -> list[dict[str, Any]]:
        found = []
        for path in sorted((self.work / "steps").glob("*.json")):
            record = json.loads(path.read_text())
            if record["setup"] in SETUPS and record["signature"] == self.signature(record["setup"], record["phase"]):
                found.append(record)
        return sorted(found, key=lambda s: (PHASES.index(s["phase"]), list(SETUPS).index(s["setup"]), s["round"]))

    def write(self) -> None:
        readings = {path.stem: json.loads(path.read_text()) for path in (self.work / "readings").glob("*.json")}
        meta = {"written": time.strftime("%F %T %z"), "host": self.machine, "main": self.main_rev,
                "port": self.port_rev, "fast": {name: self.workers(setup) for name, setup in SETUPS.items()},
                "dual": self.dual,
                "limit": self.args.limit, "installed_service": self.installed,
                "options": f"rounds {self.args.rounds}, requests {self.args.requests}, quiet load below "
                           f"{self.args.quiet_load:g}, guard at {self.args.min_free}% free or "
                           f"{self.limits.max_bytes / 1e9:.0f} GB"}
        temporary = self.out.with_suffix(".part")
        temporary.write_text(render(meta, self.steps(), list(SETUPS), readings), encoding="utf-8")
        temporary.replace(self.out)


def preflight(run: Run) -> None:
    args = run.args
    problems = []
    if sys.platform != "darwin" or platform.machine() != "arm64":
        problems.append("this needs a Mac with Apple silicon")
    for part in ("pp-ocrv6/det/inference.onnx", "pp-ocrv6/rec/inference.onnx", "orientation/inference.onnx"):
        if not (run.models / part).is_file():
            problems.append(f"no {run.models / part}; give the models folder of the installed service with --models")
    if args.port == args.production_port or args.port in (8001, 8002, 4000):
        problems.append(f"port {args.port} belongs to the installed services")
    elif answers(args.port):
        problems.append(f"something already answers on port {args.port}; choose another with --port")
    if shutil.disk_usage(run.work).free < 15e9:
        problems.append("less than 15 GB of disk is free; the CoreML caches take about 4 GB")
    if problems:
        raise Failed("; ".join(problems))


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pages", type=Path, required=True, help=f"folder with {' and '.join(SETS)}")
    parser.add_argument("--work", type=Path, required=True, help="where caches, logs and finished steps are kept")
    parser.add_argument("--out", type=Path, help="the results file (default: <work>/results.md)")
    parser.add_argument("--models", type=Path, default=Path("~/macos-ai-gateway/models"),
                        help="models of the installed service, only read (default: %(default)s)")
    parser.add_argument("--setups", default=",".join(STANDARD), help=f"of {', '.join(SETUPS)}; default: %(default)s")
    parser.add_argument("--phases", default=",".join(PHASES), help="default: %(default)s")
    parser.add_argument("--workers", type=int, help="fast processes (default: as the service decides)")
    parser.add_argument("--rounds", type=int, default=2, help="timing rounds (default: %(default)s)")
    parser.add_argument("--requests", type=int, nargs=2, default=[20, 80], metavar=("ONE", "EIGHT"),
                        help="requests of the timed loads at 1 and 8 at a time (default: 20 80)")
    parser.add_argument("--soak-minutes", type=float, default=20, help="length of a soak (default: %(default)s)")
    parser.add_argument("--limit", type=int, help="only so many pages of each set: a check of the package")
    parser.add_argument("--main-rev", help="the commit to compare as main (default: where this branch left it)")
    parser.add_argument("--port", type=int, default=8911, help="of the test service (default: %(default)s)")
    installed = settings_value(SETTINGS_FILE, "OCR_PORT")
    parser.add_argument("--production-port", type=int, default=int(installed or 8001),
                        help="of the installed OCR service, watched only (default: %(default)s)")
    parser.add_argument("--wait-minutes", type=float, default=10, help="longest wait for an idle Mac, per step")
    parser.add_argument("--quiet-load", type=float, default=4.0, help="a load average below this is idle")
    parser.add_argument("--max-others", type=float, default=100.0, help="%% of a core others may take when idle")
    parser.add_argument("--start-free", type=int, default=30, help="%% of memory free before a service is started")
    parser.add_argument("--min-free", type=int, default=10, help="stop the test service below this %% free")
    parser.add_argument("--max-gb", type=float, help="stop the test service above this (default: 60%% of the memory)")
    parser.add_argument("--fresh", action="store_true", help="forget the finished steps")
    args = parser.parse_args()
    for chosen, known in ((args.setups, list(SETUPS)), (args.phases, list(PHASES))):
        if unknown := set(chosen.split(",")) - set(known):
            parser.error(f"unknown: {', '.join(sorted(unknown))}; known: {', '.join(known)}")
    return args


def interrupted(*_: object) -> None:
    raise KeyboardInterrupt


def main() -> int:
    args = arguments()
    for number in (signal.SIGTERM, signal.SIGHUP):  # a closed terminal must not leave the test service behind
        if signal.getsignal(number) != signal.SIG_IGN:  # nohup: a lost connection is meant to be ignored
            signal.signal(number, interrupted)
    try:
        run = Run(args)
        preflight(run)
        run.extract_main()
    except Failed as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    setups = [name for name in SETUPS if name in args.setups.split(",")]
    todo = plan(setups, args.phases.split(","), args.rounds, run.flash)
    print(f"installed OCR service on {run.installed}")
    if not run.flash:
        print(f"no SikaDeer-Flash weights in {run.models}: the dual processes are measured without them only")
    clean = True
    for index, (phase, name, number) in enumerate(todo, 1):
        path = run.work / "steps" / (f"{phase}-{name}" + (f"-{number}" if number else "") + ".json")
        earlier = json.loads(path.read_text()) if path.is_file() and not args.fresh else None
        print(f"[{index}/{len(todo)}] {time.strftime('%T')} {phase} {name} {number or ''}", flush=True)
        if is_done(earlier, run.signature(name, phase)):
            print("    done before, kept", flush=True)
            continue
        record = run.step(phase, name, number)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1))
        run.write()
        clean &= is_done(record, record["signature"])
        for key in ("skipped", "aborted", "failed", "busy", "problems"):
            if record.get(key):
                print(f"    {key}: {record[key]}", flush=True)
        if record.get("peak"):
            print(f"    peak {record['peak'] / 1e9:.1f} GB", flush=True)
    run.write()
    print(f"\n{'Done.' if clean else 'Done, but not every step is good: run the same command again when idle.'}"
          f"\nThe results file: {run.out}")
    return 0 if clean else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:  # the with blocks have stopped the test service
        print("\nstopped; run the same command again to go on", file=sys.stderr)
        sys.exit(130)
