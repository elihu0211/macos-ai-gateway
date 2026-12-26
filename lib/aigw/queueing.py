"""Bounded admission and supervised worker processes for a service running on one machine.

`Bodies` decides whether there is memory for the body of a request, before it is read.
`Lane` decides whether a request may come in.
`Cores` shares the processor cores between pools, so that each pool may have processes for all of them.
`WorkerPool` feeds worker processes from one queue, merges compatible jobs, and replaces a process
that hangs, dies, takes too much memory or cannot load what it needs without disturbing the others.
"""
import asyncio
import collections
import contextlib
import hashlib
import itertools
import logging
import math
import multiprocessing
import os
import re
import threading
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator, Mapping
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Literal, Protocol, overload

from aigw.memory import MB, footprint, memory_pressure_level

log = logging.getLogger("uvicorn.error")

# seconds between two looks at the memory of a process that is working
WATCH_EVERY = 0.1
# seconds before a process that could not load what it needs is started again: one number for each further try
RELOAD_AFTER = (5.0, 30.0)


class Overloaded(Exception):
    """There is no place for the request now. `retry_after` estimates, in seconds, when one frees up."""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class Rejected(Exception):
    """A job found the request itself unacceptable. Raised inside a worker process; `status` is HTTP."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(status, message)  # both arguments, so that it survives pickling
        self.status, self.message = status, message


class WorkerFailed(Exception):
    """A worker process hung, exited or took too much memory. It has been replaced, so the request can be retried.

    A job raises it, or a kind of it, when a process it started itself did: the worker stays then."""


class _TooLarge(Exception):
    """A worker process went over the memory limit of its pool."""


class JobFailed(Exception):
    """A job raised something nobody expected. It names the kind of error and never its message: that may quote
    the page, and what an exception says ends up in logs."""

    def __init__(self, kind: str) -> None:
        super().__init__(f"the job failed ({kind})")
        self.kind = kind


# one call in a formatted traceback; the lines of the message do not look like this
_FRAME = re.compile(r'  File "(.+)", line (\d+), in (\S+)')


def _where(error: BaseException) -> str:
    """The last calls before an error in a worker process, which sends its traceback home as text."""
    lines = getattr(error.__cause__, "tb", "").splitlines()
    frames = [found.expand(r"\1:\2 \3") for line in lines if (found := _FRAME.fullmatch(line))]
    return " > ".join(frames[-4:]) or "an unknown place"


class Abandoned(Exception):
    """The caller went away while the job was still waiting, so it was never run."""


_TENANT_HEADERS = ("x-project-id", "x-tenant-id", "x-litellm-user-id", "x-forwarded-user")
PRIORITY_HIGH = 0
PRIORITY_NORMAL = 1
PRIORITY_LOW = 2


class FairLock:
    """Async exclusive lock with priority bands and per-tenant DRR fairness for GPU services."""

    def __init__(self) -> None:
        self._busy = False
        self._bands: dict[int, collections.deque[str]] = {
            PRIORITY_HIGH: collections.deque(),
            PRIORITY_NORMAL: collections.deque(),
            PRIORITY_LOW: collections.deque(),
        }
        self._waiters: dict[tuple[int, str], collections.deque[asyncio.Future[None]]] = {}

    def _wake_next(self) -> None:
        for band in (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW):
            tenants = self._bands[band]
            while tenants:
                tenant = tenants.popleft()
                key = (band, tenant)
                queue = self._waiters[key]
                while queue:
                    fut = queue.popleft()
                    if not fut.done():
                        if queue:
                            tenants.append(tenant)
                        else:
                            del self._waiters[key]
                        self._busy = True
                        fut.set_result(None)
                        return
                del self._waiters[key]
        self._busy = False

    @contextlib.asynccontextmanager
    async def hold(self, tenant: str = "default", priority: int = PRIORITY_NORMAL,
                   max_wait: float = 0) -> AsyncGenerator[None]:
        """Raises Overloaded when the lock is not free within `max_wait` seconds; 0 waits as long as it takes."""
        band = priority if priority in (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW) else PRIORITY_NORMAL
        if not self._busy:
            self._busy = True
            try:
                yield
            finally:
                self._wake_next()
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        key = (band, tenant)
        queue = self._waiters.get(key)
        if queue is None:
            queue = collections.deque[asyncio.Future[None]]()
            self._waiters[key] = queue
            self._bands[band].append(tenant)
        queue.append(fut)
        try:
            if max_wait and not (await asyncio.wait([fut], timeout=max_wait))[0]:
                fut.cancel()  # _wake_next passes over it
                raise _waited_too_long(max_wait)
            await fut
        except BaseException:
            if fut.done() and not fut.cancelled():
                self._wake_next()
            raise
        try:
            yield
        finally:
            self._wake_next()


def _waited_too_long(max_wait: float) -> Overloaded:
    return Overloaded(f"waited more than {max_wait:g} seconds in the queue, retry later", 10)


def priority_from_headers(headers: Mapping[str, str]) -> int:
    """Resolve request priority band (0=high, 1=normal, 2=low) from X-Priority."""
    raw = ""
    for key, value in headers.items():
        if key.lower() == "x-priority":
            raw = value.strip().lower()
            break
    if raw in ("high", "urgent", "0"):
        return PRIORITY_HIGH
    if raw in ("low", "batch", "2"):
        return PRIORITY_LOW
    return PRIORITY_NORMAL


def tenant_from_headers(headers: Mapping[str, str]) -> str:
    """Derive a stable, non-secret tenant identifier from HTTP headers for DRR fair queueing."""
    lowered = {k.lower(): v for k, v in headers.items()}
    for name in _TENANT_HEADERS:
        if value := lowered.get(name, "").strip():
            return value[:64]
    if auth := lowered.get("authorization", "").strip():
        return "key:" + hashlib.sha256(auth.encode("utf-8")).hexdigest()[:12]
    return "default"


class Lane:
    """Admission control: `slots` jobs run and `queue` more wait; anything beyond is rejected at once."""

    def __init__(
        self,
        slots: int,
        queue: int,
        *,
        pressure_limit: int = 4,
        pressure_fn: Callable[[], int] | None = None,
    ) -> None:
        self.slots, self.queue = slots, queue
        self.pressure_limit = pressure_limit
        self._pressure_fn = pressure_fn or memory_pressure_level
        self.pending = self.done = self.rejected = 0
        self.seconds = 1.0  # moving average of one job, used to estimate Retry-After
        self.patient = 0  # places held by background work
        self.freed = asyncio.Event()

    @contextlib.contextmanager
    def admit(self) -> Generator[None]:
        """Take a place before doing any expensive work; reject when full or memory pressure is critical."""
        if self.pressure_limit and self._pressure_fn() >= self.pressure_limit:
            self.rejected += 1
            raise Overloaded("system memory pressure critical, retry later", 10)
        if self.pending >= self.slots + self.queue:
            self.rejected += 1
            retry_after = min(60, max(1, math.ceil(self.pending * self.seconds / self.slots)))
            raise Overloaded(f"queue full ({self.pending} jobs), retry later", retry_after)
        self.pending += 1
        try:
            yield
        finally:
            self._leave()

    @contextlib.asynccontextmanager
    async def background(self) -> AsyncGenerator[None]:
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

    def _leave(self) -> None:
        self.pending -= 1
        self.freed.set()

    def record(self, seconds: float) -> None:
        self.done += 1
        self.seconds += 0.2 * (seconds - self.seconds)

    def stats(self) -> dict[str, float]:
        return {"slots": self.slots, "queue": self.queue, "pending": self.pending,
                "done": self.done, "rejected": self.rejected, "seconds": round(self.seconds, 3)}


class Incoming(Protocol):
    """A request whose body has not been read. Starlette's Request is one."""

    @property
    def headers(self) -> Mapping[str, str]: ...

    def stream(self) -> AsyncGenerator[bytes]: ...


class Place:
    """The memory one request body holds. Set `size` once it is known."""

    def __init__(self, size: int) -> None:
        self.size = size


class Bodies:
    """Memory for the bodies of all requests being served, `budget` bytes together; 0 is no limit.

    A lane cannot do this: it counts requests, not bytes, and is asked only after a body has been read.
    """

    def __init__(self, largest: int, budget: int) -> None:
        self.largest, self.budget = largest, budget  # `largest`: the service keeps no more than this of one body
        self.places: set[Place] = set()
        self.rejected = 0

    @contextlib.asynccontextmanager
    async def admit(self, request: Incoming) -> AsyncGenerator[Place]:
        """Set the memory aside before the body is read, until the request ends; reject when there is none.

        A request alone always comes in, so a budget smaller than one body does not refuse that body for ever.
        """
        size = self._expected(request.headers)
        used = self.used()
        if self.budget and self.places and used + size > self.budget:
            self.rejected += 1
            # read it and keep nothing: answering early only shows the caller a broken pipe
            async for _ in request.stream():
                pass
            raise Overloaded(f"request bodies already take {used // MB} of {self.budget // MB} MB, retry later", 5)
        place = Place(size)
        self.places.add(place)
        try:
            yield place
        finally:
            self.places.remove(place)

    def _expected(self, headers: Mapping[str, str]) -> int:
        """The size a request announces. One that does not, because it comes in chunks, may be the largest."""
        length = headers.get("content-length", "")
        if "transfer-encoding" in headers or not length.isdecimal():
            return self.largest
        return min(int(length), self.largest)

    def used(self) -> int:
        return sum(place.size for place in self.places)

    def stats(self) -> dict[str, int]:
        return {"budget_mb": self.budget // MB, "used_mb": self.used() // MB, "requests": len(self.places),
                "rejected": self.rejected}


class _Turn:
    """A process waiting for cores."""

    def __init__(self, pool: str, cores: int) -> None:
        self.pool, self.cores = pool, cores
        self.granted: asyncio.Future[None] = asyncio.get_running_loop().create_future()


class Cores:
    """The processor cores that several pools share. They are counted, not bound: macOS places the threads.

    A pool may always run one job, so quick work never waits for the slow work of another pool to end. Beyond that one
    a job starts when its cores are free, first come, first served. So a pool alone gets the whole machine, and pools
    that are busy together do not start more threads than there are cores to run them.
    """

    def __init__(self, total: int) -> None:
        self.total, self.used = total, 0
        self.running: collections.Counter[str] = collections.Counter()
        self.waiting: collections.deque[_Turn] = collections.deque()

    @contextlib.asynccontextmanager
    async def hold(self, pool: str, cores: int) -> AsyncGenerator[None]:
        turn = _Turn(pool, cores)
        self.waiting.append(turn)
        self._grant()
        try:
            await turn.granted
            yield
        finally:
            if turn in self.waiting:  # cancelled before its turn came
                self.waiting.remove(turn)
            else:
                self.used -= cores
                self.running[pool] -= 1
            self._grant()

    def _grant(self) -> None:
        full = False  # once somebody has to wait for cores, nobody behind may take them
        for turn in list(self.waiting):
            if self.running[turn.pool] and (full or self.used + turn.cores > self.total):
                full = True
                continue
            self.waiting.remove(turn)
            self.used += turn.cores
            self.running[turn.pool] += 1
            if not turn.granted.done():
                turn.granted.set_result(None)

    def stats(self) -> dict[str, int]:
        return {"total": self.total, "used": self.used}


def _die_with_parent() -> None:
    """A worker of a service that was killed must go too: nothing tells it, and it would keep its models
    in memory beside those of the restarted service."""
    parent = multiprocessing.parent_process()
    if parent is None:  # not a child: nothing to follow
        return
    threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


class _Process:
    """One worker process. Its own executor, so that a crash or a kill affects nothing else."""

    def __init__(self, preload: Callable[[], object] | None, retried: bool) -> None:
        self.executor = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                            initializer=_die_with_parent)
        self.state = "absent"
        self.retried = retried  # whether another process is started in its place if this one cannot load
        self.loading: Future[object] | None = None
        if preload:
            # load whatever it needs now so that the first requests do not wait for it
            self.state = "loading"
            self.loading = self.executor.submit(preload)
            self.loading.add_done_callback(self._loaded)

    def _loaded(self, future: Future[object]) -> None:
        if future.cancelled():
            return
        error = future.exception()
        self.state = "failed" if error else "ready"
        if error:
            log.error("worker failed to start: %s", error)

    async def failed_to_load(self, timeout: float | None = None) -> bool:
        """Wait for what it loads when it starts. True when that failed; False when it worked, when there is
        nothing to load, or when it is not over after `timeout` seconds."""
        if not self.loading:
            return False
        waiting = asyncio.wrap_future(self.loading)
        try:
            done, _ = await asyncio.wait([waiting], timeout=timeout)
            return bool(done) and (waiting.cancelled() or waiting.exception() is not None)
        finally:
            waiting.cancel()

    def _children(self) -> dict[int, Any]:
        # before Python 3.14 there is no public way to reach the child of an executor
        return dict(getattr(self.executor, "_processes", None) or {})

    def footprint(self) -> int:
        """Bytes of memory it takes now."""
        return sum(footprint(pid) for pid in self._children())

    def kill(self) -> None:
        for process in self._children().values():
            process.kill()
        self.executor.shutdown(wait=False, cancel_futures=True)


class _Job:
    """A call that is waiting. What it takes and gives is the caller's business, so it is `Any` in here; `run`
    is typed for the caller."""

    def __init__(self, function: Callable[[Any], Any], payload: Any, batch: bool,
                 wanted: Callable[[], Awaitable[bool]] | None, tenant: str = "default",
                 priority: int = PRIORITY_NORMAL) -> None:
        self.function, self.payload, self.batch, self.wanted = function, payload, batch, wanted
        self.tenant = tenant
        self.priority = priority if priority in (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW) else PRIORITY_NORMAL
        self.future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.taken = False  # a process has it: it can no longer wait too long


class WorkerPool:
    """`size` worker processes fed first in, first out from one queue.

    Jobs submitted with `batch=True` carry a list. While they wait, neighbours calling the same function
    are concatenated (up to `batch_limit` items) and run as one call; each caller gets its own part back.

    A process that takes more than `memory_limit` bytes while it works is killed like one that hangs, because a
    small file can unfold into gigabytes. The limit covers the models too; 0 is no limit.

    A process whose `preload` fails is "failed" until another is started in its place, after a while and as often as
    RELOAD_AFTER says. Till then it leaves the jobs to processes that are not "failed"; when there is none it runs
    them itself, and one that succeeds makes it "ready" but does not call the new start off: not every job uses what
    could not load. After the last try it takes jobs like any other.

    With `share` a job starts only when `hold` of `Cores` lets it: the cores, the name of this pool and what one job
    takes of them.
    """

    def __init__(self, size: int, preload: Callable[[], object] | None = None, batch_limit: int = 0,
                 timeout: float = 300, record: Callable[[float], None] | None = None, memory_limit: int = 0,
                 share: tuple[Cores, str, int] | None = None) -> None:
        self.preload, self.batch_limit, self.timeout, self.memory_limit = preload, batch_limit, timeout, memory_limit
        self.share = share
        self.record = record  # called with the duration of the call, once per job, waiting time excluded
        self.working = [asyncio.Lock() for _ in range(size)]  # held while the process in that place runs a job
        self.reloading = asyncio.Lock()
        self.reloads: set[asyncio.Task[None]] = set()
        self.processes = [self._start(index) for index in range(size)]
        self._priority_tenants: dict[int, collections.deque[str]] = {
            PRIORITY_HIGH: collections.deque(),
            PRIORITY_NORMAL: collections.deque(),
            PRIORITY_LOW: collections.deque(),
        }
        self._tenant_queues: dict[tuple[int, str], collections.deque[_Job]] = {}
        self._in_flight = 0
        self.arrived = asyncio.Event()
        self.merged = 0
        self.tasks = [asyncio.create_task(self._serve(index)) for index in range(size)]

    @overload
    async def run[T, R](self, function: Callable[[list[T]], list[R]], payload: list[T], batch: Literal[True],
                        wanted: Callable[[], Awaitable[bool]] | None = None,
                        tenant: str = "default", priority: int = PRIORITY_NORMAL, max_wait: float = 0) -> list[R]: ...

    @overload
    async def run[P, R](self, function: Callable[[P], R], payload: P, batch: Literal[False] = False,
                        wanted: Callable[[], Awaitable[bool]] | None = None,
                        tenant: str = "default", priority: int = PRIORITY_NORMAL, max_wait: float = 0) -> R: ...

    @overload
    async def run(self, function: Callable[[Any], Any], payload: Any, batch: bool,
                  wanted: Callable[[], Awaitable[bool]] | None = None,
                  tenant: str = "default", priority: int = PRIORITY_NORMAL, max_wait: float = 0) -> Any: ...

    async def run(self, function: Callable[[Any], Any], payload: Any, batch: bool = False,
                  wanted: Callable[[], Awaitable[bool]] | None = None,
                  tenant: str = "default", priority: int = PRIORITY_NORMAL, max_wait: float = 0) -> Any:
        """Queue `function(payload)` with priority bands and per-tenant round-robin fairness.

        Raises Overloaded when no process has taken it within `max_wait` seconds; 0 waits as long as it takes."""
        band = priority if priority in (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW) else PRIORITY_NORMAL
        job = _Job(function, payload, batch, wanted, tenant=tenant, priority=band)
        key = (band, tenant)
        queue = self._tenant_queues.get(key)
        if queue is None:
            queue = collections.deque[_Job]()
            self._tenant_queues[key] = queue
            self._priority_tenants[band].append(tenant)
        queue.append(job)
        self.arrived.set()
        if not max_wait:
            return await job.future

        def expire() -> None:
            if not job.taken and not job.future.done():
                job.future.set_exception(_waited_too_long(max_wait))  # _take passes over it

        timer = asyncio.get_running_loop().call_later(max_wait, expire)
        try:
            return await job.future
        finally:
            timer.cancel()

    async def close(self) -> None:
        tasks = [*self.tasks, *self.reloads]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for process in self.processes:
            process.kill()

    def state(self) -> str:
        """'ready' when any process can serve, else the most hopeful state among them."""
        states = {process.state for process in self.processes}
        return next(state for state in ("ready", "loading", "absent", "failed") if state in states)

    def _leaves_jobs(self, index: int) -> bool:
        """Whether the process in this place is to be replaced and another one may serve meanwhile."""
        process = self.processes[index]
        return (process.retried and process.state == "failed"
                and any(other.state != "failed" for other in self.processes))

    def _low_allowed(self) -> bool:
        """Reserve one worker slot for high/normal interactive jobs when pool has multiple workers."""
        return len(self.processes) <= 1 or self._in_flight < len(self.processes) - 1

    def _next_eligible_priority(self) -> int | None:
        if self._priority_tenants[PRIORITY_HIGH]:
            return PRIORITY_HIGH
        if self._priority_tenants[PRIORITY_NORMAL]:
            return PRIORITY_NORMAL
        if self._priority_tenants[PRIORITY_LOW] and self._low_allowed():
            return PRIORITY_LOW
        return None

    async def _waiting(self, index: int) -> None:
        """Until there is an eligible job for the process in this place."""
        while self._next_eligible_priority() is None or self._leaves_jobs(index):
            if self._next_eligible_priority() is not None:
                await asyncio.sleep(WATCH_EVERY)  # look again: there may be another process in this place by then
            else:
                self.arrived.clear()
                await self.arrived.wait()

    async def _take(self) -> list[_Job]:
        """The next job via priority + deficit round-robin across active tenants, plus compatible neighbours."""
        band = self._next_eligible_priority()
        if band is None:
            return []
        tenants = self._priority_tenants[band]
        tenant = tenants.popleft()
        key = (band, tenant)
        queue = self._tenant_queues[key]
        first = queue.popleft()
        batch = [first]
        if first.batch and self.batch_limit:
            size = len(first.payload)
            while (queue and queue[0].batch and queue[0].function == first.function
                   and size + len(queue[0].payload) <= self.batch_limit):
                job = queue.popleft()
                size += len(job.payload)
                batch.append(job)
        if queue:
            tenants.append(tenant)
        else:
            del self._tenant_queues[key]
        wanted: list[_Job] = []
        for job in batch:
            if job.future.done():
                continue
            job.taken = True
            if job.wanted and not await job.wanted():
                job.future.set_exception(Abandoned())
                continue
            wanted.append(job)
        return wanted

    def _start(self, index: int) -> _Process:
        """A process for one place in the pool, watched until it has loaded."""
        process = _Process(self.preload, bool(RELOAD_AFTER))
        if self.preload:
            task = asyncio.create_task(self._reload(index, process))
            self.reloads.add(task)
            task.add_done_callback(self.reloads.discard)
        return process

    def _replace(self, index: int) -> _Process:
        self.processes[index].kill()
        self.processes[index] = self._start(index)
        return self.processes[index]

    async def _reload(self, index: int, process: _Process) -> None:
        """While the process in this place cannot load what it needs, start another after a while, a few times."""
        for retry, delay in enumerate(RELOAD_AFTER, 1):
            if not await process.failed_to_load():
                return
            await asyncio.sleep(delay)
            # one at a time: processes that failed while loading together must not meet again
            async with self.reloading:
                async with self.working[index]:  # never under a job
                    if self.processes[index] is not process:
                        return  # a job has had it replaced
                    log.warning("starting the worker process again, retry %d of %d", retry, len(RELOAD_AFTER))
                    process.kill()
                    process = self.processes[index] = _Process(self.preload, retry < len(RELOAD_AFTER))
                await process.failed_to_load(self.timeout)

    def _too_large(self, process: _Process) -> bool:
        used = process.footprint() if self.memory_limit else 0
        if used <= self.memory_limit:
            return False
        log.error("worker process takes %d MB of memory, over its limit of %d MB", used // MB, self.memory_limit // MB)
        return True

    async def _result(self, process: _Process, future: Future[Any]) -> Any:
        """Wait for a call, but not beyond the timeout and not while its process grows over the memory limit."""
        waiting = asyncio.wrap_future(future)
        try:
            async with asyncio.timeout(self.timeout):
                while not (await asyncio.wait([waiting], timeout=WATCH_EVERY if self.memory_limit else None))[0]:
                    if self._too_large(process):
                        raise _TooLarge
            return waiting.result()
        finally:
            waiting.cancel()

    async def _serve(self, index: int) -> None:
        while True:
            await self._waiting(index)
            async with self._cores():
                # another process may have taken the job while this one waited for cores
                if self._next_eligible_priority() is not None and not self._leaves_jobs(index) and (jobs := await self._take()):
                    async with self.working[index]:
                        self._in_flight += 1
                        try:
                            await self._call(index, jobs)
                        finally:
                            self._in_flight -= 1
                            self.arrived.set()

    def _cores(self) -> contextlib.AbstractAsyncContextManager[None]:
        if not self.share:
            return contextlib.nullcontext()
        cores, name, one = self.share
        return cores.hold(name, one)

    async def _call(self, index: int, jobs: list[_Job]) -> None:
        """Run the jobs as one call in the process of this place, and give each its answer."""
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
                process = self._replace(index)
                future = process.executor.submit(jobs[0].function, payload)
            result = await self._result(process, future)
        except (TimeoutError, BrokenProcessPool, _TooLarge) as error:
            reason = ("timed out" if isinstance(error, TimeoutError) else
                      "took too much memory" if isinstance(error, _TooLarge) else "exited")
            log.error("worker process %s, replacing it", reason)
            self._replace(index)
            self._fail(jobs, WorkerFailed(f"worker process {reason} and was restarted, please retry"))
        except Exception as error:  # the job itself failed; the process is still usable
            if not isinstance(error, (Rejected, WorkerFailed)):
                kind = type(error).__name__
                log.error("job failed: %s at %s", kind, _where(error))
                error = JobFailed(kind)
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
        if self._too_large(self.processes[index]):  # what this job left behind must not fail the next one
            self._replace(index)

    @staticmethod
    def _fail(jobs: list[_Job], error: BaseException) -> None:
        for job in jobs:
            if not job.future.done():
                job.future.set_exception(error)
