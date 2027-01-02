"""單機服務的有界准入與受監督的 worker 程序。

`Bodies` 在讀取請求主體之前，決定有沒有記憶體容納它。
`Lane` 決定請求能不能進來。
`Cores` 讓各 pool 共用處理器核心，使每個 pool 都能有用到全部核心的程序數。
`WorkerPool` 從一個佇列餵工作給 worker 程序、合併相容的工作，並替換卡住、終止、占用太多記憶體或載入不了
所需內容的程序，不影響其他程序。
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

# 兩次查看工作中程序記憶體之間的秒數
WATCH_EVERY = 0.1
# 載入不了所需內容的程序，隔多少秒再啟動一次：每多試一次各有一個數字
RELOAD_AFTER = (5.0, 30.0)


class Overloaded(Exception):
    """目前沒有位置給這個請求。`retry_after` 估計幾秒後會空出一個。"""

    def __init__(self, message: str, retry_after: int) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class Rejected(Exception):
    """工作發現請求本身無法接受。在 worker 程序內拋出；`status` 是 HTTP 狀態碼。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(status, message)  # 兩個引數都要給，pickle 之後才能還原
        self.status, self.message = status, message


class WorkerFailed(Exception):
    """worker 程序卡住、結束或占用太多記憶體。已經替換掉，所以請求可以重試。

    當工作自己啟動的程序發生這些事時，由工作拋出它（或它的子類別）：此時 worker 保留。"""


class _TooLarge(Exception):
    """worker 程序超過所屬 pool 的記憶體上限。"""


class JobFailed(Exception):
    """工作拋出了沒有人預期的例外。只寫錯誤種類，絕不寫訊息：訊息可能引用頁面內容，而例外的內容最後會進到
    紀錄檔。"""

    def __init__(self, kind: str) -> None:
        super().__init__(f"the job failed ({kind})")
        self.kind = kind


# 格式化 traceback 中的一次呼叫；訊息的行不會長這樣
_FRAME = re.compile(r'  File "(.+)", line (\d+), in (\S+)')


def _where(error: BaseException) -> str:
    """worker 程序出錯前的最後幾次呼叫；worker 把 traceback 以文字送回。"""
    lines = getattr(error.__cause__, "tb", "").splitlines()
    frames = [found.expand(r"\1:\2 \3") for line in lines if (found := _FRAME.fullmatch(line))]
    return " > ".join(frames[-4:]) or "an unknown place"


class Abandoned(Exception):
    """工作還在等待時呼叫端就離開了，所以從未執行。"""


_TENANT_HEADERS = ("x-project-id", "x-tenant-id", "x-litellm-user-id", "x-forwarded-user")
PRIORITY_HIGH = 0
PRIORITY_NORMAL = 1
PRIORITY_LOW = 2
_BANDS = (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW)
_BAND_NAMES = {PRIORITY_HIGH: "high", PRIORITY_NORMAL: "normal", PRIORITY_LOW: "low"}


def _clamp_priority(priority: int) -> int:
    return priority if priority in _BANDS else PRIORITY_NORMAL


class FairQueue[T]:
    """三級優先權搭配各租戶輪詢（DRR）的共用公平佇列，供 `FairLock` 與 `WorkerPool` 共用。"""

    def __init__(self) -> None:
        self._tenants: dict[int, collections.deque[str]] = {b: collections.deque() for b in _BANDS}
        self._queues: dict[tuple[int, str], collections.deque[T]] = {}

    def push(self, priority: int, tenant: str, item: T) -> int:
        band = _clamp_priority(priority)
        key = (band, tenant)
        queue = self._queues.get(key)
        if queue is None:
            queue = collections.deque[T]()
            self._queues[key] = queue
            self._tenants[band].append(tenant)
        queue.append(item)
        return band

    def has(self, band: int) -> bool:
        return bool(self._tenants[band])

    def pop(self, band: int) -> T | None:
        tenants = self._tenants[band]
        while tenants:
            tenant = tenants.popleft()
            key = (band, tenant)
            queue = self._queues[key]
            if queue:
                item = queue.popleft()
                if queue:
                    tenants.append(tenant)
                else:
                    del self._queues[key]
                return item
            del self._queues[key]
        return None

    def pop_matching(self, band: int, accept: Callable[[T], bool]) -> list[T]:
        """在同一優先權層依租戶輪詢取出所有符合 `accept` 的隊首項目（供跨租戶併批用）。"""
        taken: list[T] = []
        tenants = self._tenants[band]
        for _ in range(len(tenants)):
            tenant = tenants.popleft()
            key = (band, tenant)
            queue = self._queues[key]
            while queue and accept(queue[0]):
                taken.append(queue.popleft())
            if queue:
                tenants.append(tenant)
            else:
                del self._queues[key]
        return taken

    def stats(self) -> dict[str, int]:
        counts = {name: 0 for name in _BAND_NAMES.values()}
        for (band, _tenant), queue in self._queues.items():
            counts[_BAND_NAMES[band]] += len(queue)
        return counts


class FairLock:
    """GPU 服務用的非同步互斥鎖，含優先權級距與各租戶間的 DRR 公平排程。"""

    def __init__(self) -> None:
        self._busy = False
        self._queue: FairQueue[asyncio.Future[None]] = FairQueue()

    def _wake_next(self) -> None:
        for band in _BANDS:
            while (fut := self._queue.pop(band)) is not None:
                if not fut.done():
                    self._busy = True
                    fut.set_result(None)
                    return
        self._busy = False

    def stats(self) -> dict[str, Any]:
        return {"busy": self._busy, "queued": self._queue.stats()}

    @contextlib.asynccontextmanager
    async def hold(self, tenant: str = "default", priority: int = PRIORITY_NORMAL,
                   max_wait: float = 0) -> AsyncGenerator[None]:
        """`max_wait` 秒內鎖沒空出來就拋出 Overloaded；0 表示一直等。"""
        if not self._busy:
            self._busy = True
            try:
                yield
            finally:
                self._wake_next()
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._queue.push(priority, tenant, fut)
        try:
            if max_wait and not (await asyncio.wait([fut], timeout=max_wait))[0]:
                fut.cancel()  # _wake_next 會略過它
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
    """從 X-Priority 決定請求的優先權級距（0=高，1=一般，2=低）。"""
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
    """從 HTTP 標頭推導穩定且非機密的租戶識別碼，供 DRR 公平排隊用。"""
    lowered = {k.lower(): v for k, v in headers.items()}
    for name in _TENANT_HEADERS:
        if value := lowered.get(name, "").strip():
            return value[:64]
    if auth := lowered.get("authorization", "").strip():
        return "key:" + hashlib.sha256(auth.encode("utf-8")).hexdigest()[:12]
    return "default"


class Lane:
    """准入控制：`slots` 件工作執行、另有 `queue` 件等待；超出的一律立即拒絕。"""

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
        self.seconds = 1.0  # 單件工作耗時的移動平均，用來估計 Retry-After
        self.patient = 0  # 背景工作占住的位置
        self.freed = asyncio.Event()

    @contextlib.contextmanager
    def admit(self) -> Generator[None]:
        """做任何昂貴的工作之前先占位；額滿或記憶體壓力嚴重時拒絕。"""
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
        """給可以等待的工作用的位置，絕不拒絕。

        只在有程序閒置時才取得，讓正在等回應的呼叫端優先。另允許一件背景工作排在他們後面，使它不會永遠
        輪不到。
        """
        while (
            (self.pressure_limit and self._pressure_fn() >= self.pressure_limit)
            or (self.pending >= self.slots and (self.patient or self.pending >= self.slots + self.queue))
        ):
            if self.pressure_limit and self._pressure_fn() >= self.pressure_limit:
                await asyncio.sleep(WATCH_EVERY)
            else:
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
    """主體尚未讀取的請求。Starlette 的 Request 就是一種。"""

    @property
    def headers(self) -> Mapping[str, str]: ...

    def stream(self) -> AsyncGenerator[bytes]: ...


class Place:
    """一個請求主體占用的記憶體。知道大小後設定 `size`。"""

    def __init__(self, size: int) -> None:
        self.size = size


class Bodies:
    """所有服務中請求主體合計可用的記憶體，共 `budget` 位元組；0 表示不限。

    lane 做不到這件事：它計算的是請求數而非位元組，而且要到主體讀完後才被詢問。
    """

    def __init__(self, largest: int, budget: int) -> None:
        self.largest, self.budget = largest, budget  # `largest`：服務保留的單一主體不超過這個大小
        self.places: set[Place] = set()
        self.rejected = 0

    @contextlib.asynccontextmanager
    async def admit(self, request: Incoming) -> AsyncGenerator[Place]:
        """讀取主體前先預留記憶體，直到請求結束；沒有時拒絕。

        單獨一個請求一定進得來，所以預算小於單一主體時，不會讓那個主體永遠被拒絕。
        """
        size = self._expected(request.headers)
        used = self.used()
        if self.budget and self.places and used + size > self.budget:
            self.rejected += 1
            # 讀進來但不保留：提早回應只會讓呼叫端看到 broken pipe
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
        """請求宣告的大小。分塊傳送而沒有宣告者，視為可能是最大值。"""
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
    """等待核心的程序。"""

    def __init__(self, pool: str, cores: int) -> None:
        self.pool, self.cores = pool, cores
        self.granted: asyncio.Future[None] = asyncio.get_running_loop().create_future()


class Cores:
    """多個 pool 共用的處理器核心。只計數、不綁定：執行緒由 macOS 安排。

    每個 pool 一定能執行一件工作，所以快速工作永遠不必等另一個 pool 的慢工作結束。超出這一件之後，工作要等
    所需核心空出才開始，先到先做。因此單獨一個 pool 可用整台機器，而多個 pool 同時忙碌時，也不會啟動超過
    核心數所能執行的執行緒。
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
            if turn in self.waiting:  # 輪到之前就取消了
                self.waiting.remove(turn)
            else:
                self.used -= cores
                self.running[pool] -= 1
            self._grant()

    def _grant(self) -> None:
        full = False  # 一旦有人在等核心，後面的就不能先拿走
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
    """服務被終止時，它的 worker 也必須結束：沒有人會通知它，它會帶著模型留在記憶體中，和重啟後服務的模型
    並存。"""
    parent = multiprocessing.parent_process()
    if parent is None:  # 不是子程序：沒有要跟隨的對象
        return
    threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


class _Process:
    """一個 worker 程序。有自己的 executor，當機或終止不影響其他東西。"""

    def __init__(self, preload: Callable[[], object] | None, retried: bool) -> None:
        self.executor = ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                                            initializer=_die_with_parent)
        self.state = "absent"
        self.retried = retried  # 這個程序載入失敗時，是否再啟動一個取代它
        self.loading: Future[object] | None = None
        if preload:
            # 現在就載入所需內容，讓頭幾個請求不必等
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
        """等它完成啟動時的載入。失敗回傳 True；成功、沒有東西要載入，或 `timeout` 秒後仍未結束則回傳
        False。"""
        if not self.loading:
            return False
        waiting = asyncio.wrap_future(self.loading)
        try:
            done, _ = await asyncio.wait([waiting], timeout=timeout)
            return bool(done) and (waiting.cancelled() or waiting.exception() is not None)
        finally:
            waiting.cancel()

    def _children(self) -> dict[int, Any]:
        # Python 3.14 之前沒有公開方式取得 executor 的子程序
        return dict(getattr(self.executor, "_processes", None) or {})

    def footprint(self) -> int:
        """目前占用的記憶體位元組數。"""
        return sum(footprint(pid) for pid in self._children())

    def kill(self) -> None:
        for process in self._children().values():
            process.kill()
        self.executor.shutdown(wait=False, cancel_futures=True)


class _Job:
    """等待中的呼叫。它收什麼、回什麼由呼叫端決定，所以這裡是 `Any`；型別由 `run` 為呼叫端標註。"""

    def __init__(self, function: Callable[[Any], Any], payload: Any, batch: bool,
                 wanted: Callable[[], Awaitable[bool]] | None, tenant: str = "default",
                 priority: int = PRIORITY_NORMAL) -> None:
        self.function, self.payload, self.batch, self.wanted = function, payload, batch, wanted
        self.tenant = tenant
        self.priority = priority if priority in (PRIORITY_HIGH, PRIORITY_NORMAL, PRIORITY_LOW) else PRIORITY_NORMAL
        self.future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self.taken = False  # 已有程序接手：不再可能等太久


class WorkerPool:
    """`size` 個 worker 程序，從一個佇列先進先出地取工作。

    以 `batch=True` 送出的工作帶著一個清單。等待期間，呼叫同一函式的相鄰工作會串接起來（上限 `batch_limit`
    項）當成一次呼叫執行；每個呼叫端拿回自己的部分。

    工作中占用超過 `memory_limit` 位元組的程序，會像卡住的程序一樣被終止，因為小檔案可能展開成數 GB。
    上限包含模型；0 表示不限。

    `preload` 失敗的程序是 "failed"，直到過一段時間後另啟一個取代它，次數依 RELOAD_AFTER。在那之前，工作
    留給非 "failed" 的程序；若一個都沒有，就由它自己執行，成功一次會讓它變 "ready"，但不取消重新啟動：
    不是每件工作都會用到載入失敗的東西。最後一次嘗試之後，它和其他程序一樣接工作。

    有 `share` 時，工作要 `Cores` 的 `hold` 放行才開始：分別是核心、本 pool 的名稱、一件工作占用的核心數。
    """

    def __init__(self, size: int, preload: Callable[[], object] | None = None, batch_limit: int = 0,
                 timeout: float = 300, record: Callable[[float], None] | None = None, memory_limit: int = 0,
                 share: tuple[Cores, str, int] | None = None) -> None:
        self.preload, self.batch_limit, self.timeout, self.memory_limit = preload, batch_limit, timeout, memory_limit
        self.share = share
        self.record = record  # 以呼叫耗時為引數呼叫，每件工作一次，不含等待時間
        self.working = [asyncio.Lock() for _ in range(size)]  # 該位置的程序執行工作期間持有
        self.reloading = asyncio.Lock()
        self.reloads: set[asyncio.Task[None]] = set()
        self.processes = [self._start(index) for index in range(size)]
        self._queue: FairQueue[_Job] = FairQueue()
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
        """以優先權級距與各租戶輪流的公平性，將 `function(payload)` 排入佇列。

        `max_wait` 秒內沒有程序接手就拋出 Overloaded；0 表示一直等。"""
        band = _clamp_priority(priority)
        job = _Job(function, payload, batch, wanted, tenant=tenant, priority=band)
        self._queue.push(band, tenant, job)
        self.arrived.set()
        if not max_wait:
            return await job.future

        def expire() -> None:
            if not job.taken and not job.future.done():
                job.future.set_exception(_waited_too_long(max_wait))  # _take 會略過它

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
        """任一程序能服務時為 'ready'，否則取各程序中最有希望的狀態。"""
        states = {process.state for process in self.processes}
        return next(state for state in ("ready", "loading", "absent", "failed") if state in states)

    def _leaves_jobs(self, index: int) -> bool:
        """這個位置的程序是否即將被替換、期間可由另一個服務。"""
        process = self.processes[index]
        return (process.retried and process.state == "failed"
                and any(other.state != "failed" for other in self.processes))

    def _low_allowed(self) -> bool:
        """pool 有多個 worker 時，保留一個位置給高／一般優先權的互動工作。"""
        return len(self.processes) <= 1 or self._in_flight < len(self.processes) - 1

    def _next_eligible_priority(self) -> int | None:
        if self._queue.has(PRIORITY_HIGH):
            return PRIORITY_HIGH
        if self._queue.has(PRIORITY_NORMAL):
            return PRIORITY_NORMAL
        if self._queue.has(PRIORITY_LOW) and self._low_allowed():
            return PRIORITY_LOW
        return None

    async def _waiting(self, index: int) -> None:
        """等到這個位置的程序有可接的工作為止。"""
        while self._next_eligible_priority() is None or self._leaves_jobs(index):
            if self._next_eligible_priority() is not None:
                await asyncio.sleep(WATCH_EVERY)  # 重新查看：到時這個位置可能已換成另一個程序
            else:
                self.arrived.clear()
                await self.arrived.wait()

    async def _take(self) -> list[_Job]:
        """依優先權加上活躍租戶間的輪詢取下一件工作；`batch=True` 時可跨租戶合併相容等待工作。"""
        band = self._next_eligible_priority()
        if band is None:
            return []
        first = self._queue.pop(band)
        if first is None:
            return []
        batch = [first]
        if first.batch and self.batch_limit:
            size = len(first.payload)

            def _can_merge(job: _Job) -> bool:
                nonlocal size
                if job.batch and job.function == first.function and size + len(job.payload) <= self.batch_limit:
                    size += len(job.payload)
                    return True
                return False

            batch.extend(self._queue.pop_matching(band, _can_merge))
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
        """pool 中某個位置的程序，監看到它載入完成。"""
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
        """這個位置的程序載入不了所需內容時，隔一段時間另啟一個，最多幾次。"""
        for retry, delay in enumerate(RELOAD_AFTER, 1):
            if not await process.failed_to_load():
                return
            await asyncio.sleep(delay)
            # 一次一個：同時載入而失敗的程序不能再撞在一起
            async with self.reloading:
                async with self.working[index]:  # 絕不在工作進行中
                    if self.processes[index] is not process:
                        return  # 已經有工作讓它被替換了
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
        """等待呼叫完成，但不超過逾時，也不在其程序超過記憶體上限時繼續等。"""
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
                # 這件工作等核心時，可能已被另一個程序接走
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
        """在這個位置的程序中把各工作當成一次呼叫執行，並把答案分給每一件。"""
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
                # 它在閒置時終止：還沒執行任何東西，所以替換後繼續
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
        except Exception as error:  # 是工作本身失敗；程序仍可使用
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
        if self._too_large(self.processes[index]):  # 這件工作留下的東西不能讓下一件失敗
            self._replace(index)

    @staticmethod
    def _fail(jobs: list[_Job], error: BaseException) -> None:
        for job in jobs:
            if not job.future.done():
                job.future.set_exception(error)
