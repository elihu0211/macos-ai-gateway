"""Bounded admission and supervised worker processes for a service running on one machine.

`Lane` decides whether a request may come in.
`WorkerPool` feeds worker processes from one queue, merges compatible jobs, and replaces a process
that hangs or dies without disturbing the others.
"""
import asyncio
import collections
import contextlib
import itertools
import logging
import math
import multiprocessing
import os
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

log = logging.getLogger("uvicorn.error")


class Overloaded(Exception):
    """The lane's queue is full. `retry_after` estimates, in seconds, when a place frees up."""

    def __init__(self, pending, retry_after):
        super().__init__(f"queue full ({pending} jobs), retry later")
        self.retry_after = retry_after


class Rejected(Exception):
    """A job found the request itself unacceptable. Raised inside a worker process; `status` is HTTP."""

    def __init__(self, status, message):
        super().__init__(status, message)  # both arguments, so that it survives pickling
        self.status, self.message = status, message


class WorkerFailed(Exception):
    """A worker process hung or exited. It has been replaced, so the request can be retried."""


class Abandoned(Exception):
    """The caller went away while the job was still waiting, so it was never run."""


class Lane:
    """Admission control: `slots` jobs run and `queue` more wait; anything beyond is rejected at once."""

    def __init__(self, slots, queue):
        self.slots, self.queue = slots, queue
        self.pending = self.done = self.rejected = 0
        self.seconds = 1.0  # moving average of one job, used to estimate Retry-After
        self.patient = 0  # places held by background work
        self.freed = asyncio.Event()

    @contextlib.contextmanager
    def admit(self):
        """Take a place before doing any expensive work; reject when there is none."""
        if self.pending >= self.slots + self.queue:
            self.rejected += 1
            retry_after = min(60, max(1, math.ceil(self.pending * self.seconds / self.slots)))
            raise Overloaded(self.pending, retry_after)
        self.pending += 1
        try:
            yield
        finally:
            self._leave()

    @contextlib.asynccontextmanager
    async def background(self):
        """A place for work that can wait, which is never rejected.

        It is taken only while a process is free, so callers waiting for an answer come first. One
        piece of background work may also queue behind them, so that it cannot be starved for ever.
        """
        while self.pending >= self.slots and (self.patient or self.pending >= self.slots + self.queue):
            self.freed.clear()
            await self.freed.wait()
        self.pending += 1
        self.patient += 1
        try:
            yield
        finally:
            self.patient -= 1
            self._leave()

    def _leave(self):
        self.pending -= 1
        self.freed.set()

    def record(self, seconds):
        self.done += 1
        self.seconds += 0.2 * (seconds - self.seconds)

    def stats(self):
        return {"slots": self.slots, "queue": self.queue, "pending": self.pending,
                "done": self.done, "rejected": self.rejected, "seconds": round(self.seconds, 3)}


def _die_with_parent():
    """A worker of a service that was killed must go too: nothing tells it, and it would keep its models
    in memory beside those of the restarted service."""
    parent = multiprocessing.parent_process()
    threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


class _Process:
    """One worker process. Its own executor, so that a crash or a kill affects nothing else."""

    def __init__(self, preload):
        self.executor = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                            initializer=_die_with_parent)
        self.state = "absent"
        if preload:
            # load whatever it needs now so that the first requests do not wait for it
            self.state = "loading"
            self.executor.submit(preload).add_done_callback(self._loaded)

    def _loaded(self, future):
        if future.cancelled():
            return
        error = future.exception()
        self.state = "failed" if error else "ready"
        if error:
            log.error("worker failed to start: %s", error)

    def kill(self):
        # before Python 3.14 there is no public way to stop a hung child of an executor
        for process in list((self.executor._processes or {}).values()):
            process.kill()
        self.executor.shutdown(wait=False, cancel_futures=True)


class _Job:
    def __init__(self, function, payload, batch, wanted):
        self.function, self.payload, self.batch, self.wanted = function, payload, batch, wanted
        self.future = asyncio.get_running_loop().create_future()


class WorkerPool:
    """`size` worker processes fed first in, first out from one queue.

    Jobs submitted with `batch=True` carry a list. While they wait, neighbours calling the same function
    are concatenated (up to `batch_limit` items) and run as one call; each caller gets its own part back.
    """

    def __init__(self, size, preload=None, batch_limit=0, timeout=300, record=None):
        self.preload, self.batch_limit, self.timeout = preload, batch_limit, timeout
        self.record = record  # called with the duration of the call, once per job, waiting time excluded
        self.processes = [_Process(preload) for _ in range(size)]
        self.jobs = collections.deque()
        self.arrived = asyncio.Event()
        self.merged = 0
        self.tasks = [asyncio.create_task(self._serve(index)) for index in range(size)]

    async def run(self, function, payload, batch=False, wanted=None):
        """Queue `function(payload)`. `wanted` is awaited just before running; False drops the job."""
        job = _Job(function, payload, batch, wanted)
        self.jobs.append(job)
        self.arrived.set()
        return await job.future

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for process in self.processes:
            process.kill()

    def state(self):
        """'ready' when any process can serve, else the most hopeful state among them."""
        states = {process.state for process in self.processes}
        return next(state for state in ("ready", "loading", "absent", "failed") if state in states)

    async def _next(self):
        while not self.jobs:
            self.arrived.clear()
            await self.arrived.wait()
        return self.jobs.popleft()

    async def _take(self):
        """The next job, plus the neighbours that can share its call."""
        batch = [await self._next()]
        first = batch[0]
        if first.batch and self.batch_limit:
            size = len(first.payload)
            while (self.jobs and self.jobs[0].batch and self.jobs[0].function == first.function
                   and size + len(self.jobs[0].payload) <= self.batch_limit):
                job = self.jobs.popleft()
                size += len(job.payload)
                batch.append(job)
        wanted = []
        for job in batch:
            if job.future.done():
                continue
            if job.wanted and not await job.wanted():
                job.future.set_exception(Abandoned())
                continue
            wanted.append(job)
        return wanted

    async def _serve(self, index):
        while True:
            jobs = await self._take()
            if not jobs:
                continue
            payload = jobs[0].payload
            if jobs[0].batch:
                payload = list(itertools.chain.from_iterable(job.payload for job in jobs))
                self.merged += len(jobs) - 1
            process = self.processes[index]
            started = time.perf_counter()
            try:
                try:
                    future = process.executor.submit(jobs[0].function, payload)
                except BrokenProcessPool:
                    # it died while idle: nothing has run yet, so replace it and carry on
                    log.error("worker process exited while idle, replacing it")
                    process.kill()
                    process = self.processes[index] = _Process(self.preload)
                    future = process.executor.submit(jobs[0].function, payload)
                result = await asyncio.wait_for(asyncio.wrap_future(future), self.timeout)
            except (TimeoutError, BrokenProcessPool) as error:
                reason = "timed out" if isinstance(error, TimeoutError) else "exited"
                log.error("worker process %s, replacing it", reason)
                process.kill()
                self.processes[index] = _Process(self.preload)
                self._fail(jobs, WorkerFailed(f"worker process {reason} and was restarted, please retry"))
            except Exception as error:  # the job itself failed; the process is still usable
                if not isinstance(error, Rejected):
                    log.exception("job failed")
                self._fail(jobs, error)
            else:
                process.state = "ready"
                if self.record:
                    for _ in jobs:
                        self.record(time.perf_counter() - started)
                start = 0
                for job in jobs:
                    if job.batch:
                        part, start = result[start:start + len(job.payload)], start + len(job.payload)
                    else:
                        part = result
                    if not job.future.done():
                        job.future.set_result(part)

    @staticmethod
    def _fail(jobs, error):
        for job in jobs:
            if not job.future.done():
                job.future.set_exception(error)
