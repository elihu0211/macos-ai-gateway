"""lib/aigw/queueing.py 的測試。僅用標準函式庫。"""
import asyncio
import functools
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))
from aigw import queueing  # noqa: E402
from aigw.memory import MB, footprint  # noqa: E402
from aigw.queueing import (  # noqa: E402
    Abandoned, Bodies, Cores, JobFailed, Lane, FairLock, Overloaded, Rejected, WorkerFailed, WorkerPool)

kept = []  # 下面的 job 留在記憶體中的東西


# job 函式放在模組層級，讓 spawn 出的程序能 import
def pid_of(_):
    return os.getpid()


def sleep(seconds):
    time.sleep(seconds)
    return seconds


def double(items):
    """每個結果也說明有多少項目共用該次呼叫。"""
    return [(item * 2, len(items)) for item in items]


def crash(_):
    os._exit(1)


def keep(megabytes):
    """留下真正使用到的記憶體：沒人寫過的分頁不算。"""
    kept.append(b"x" * (megabytes * MB))
    return os.getpid()


def swell(megabytes):
    keep(megabytes)
    time.sleep(60)


def fail(_):
    raise ValueError("cannot place the line SECRET OF THE PAGE")


def reject(_):
    raise Rejected(413, "too large")


def lose_a_helper(_):
    raise WorkerFailed("a process the job started was ended")


def nap(seconds):
    time.sleep(seconds)
    return os.getpid()


def load(folder, failing):
    """在屬於 `failing` 之一時失敗的 preload，跨所有程序從 0 起算。"""
    number = 0
    while True:
        try:
            os.close(os.open(os.path.join(folder, str(number)), os.O_CREAT | os.O_EXCL))
            break
        except FileExistsError:
            number += 1
    if number in failing:
        raise RuntimeError("cannot load the model")


def load_alone(folder, failing):
    """`load`，在另一個程序載入中時也會失敗。"""
    load(folder, failing)
    busy = os.path.join(folder, "busy")
    os.close(os.open(busy, os.O_CREAT | os.O_EXCL))
    time.sleep(0.5)
    os.remove(busy)


class LaneTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_beyond_running_and_waiting_places(self):
        lane = Lane(slots=1, queue=1)
        with lane.admit(), lane.admit():
            with self.assertRaises(Overloaded) as caught:
                with lane.admit():
                    pass
            self.assertGreaterEqual(caught.exception.retry_after, 1)
        self.assertEqual((lane.pending, lane.rejected), (0, 1))


class MaxWaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_job_that_no_process_takes_in_time_is_refused_and_never_run(self):
        pool = WorkerPool(1)
        try:
            running = asyncio.create_task(pool.run(time.sleep, 1.0, max_wait=0.2))
            await asyncio.sleep(0.05)
            started = time.perf_counter()
            with self.assertRaises(Overloaded):
                await pool.run(time.sleep, 30.0, max_wait=0.2)
            self.assertLess(time.perf_counter() - started, 0.8)
            await running  # 已開始的 job 不受等待上限切斷
            await asyncio.wait_for(pool.run(time.sleep, 0), 5)  # 被拒絕的那個不會擋住下一個
        finally:
            await pool.close()

    async def test_the_lock_is_given_up_after_waiting_and_stays_usable(self):
        lock = FairLock()
        async with lock.hold():
            with self.assertRaises(Overloaded):
                async with lock.hold(max_wait=0.05):
                    pass
        async with lock.hold(max_wait=0.05):
            pass


class Upload:
    """內容分塊抵達的要求。`read` 計算已取走的位元組。"""

    def __init__(self, size, headers=None, chunks=4):
        self.headers = {"content-length": str(size)} if headers is None else headers
        self.chunks, self.read = [b"x" * (size // chunks)] * chunks, 0

    async def stream(self):
        for chunk in self.chunks:
            self.read += len(chunk)
            yield chunk


class BodiesTest(unittest.IsolatedAsyncioTestCase):
    async def test_memory_is_set_aside_before_the_body_is_read_and_until_the_request_ends(self):
        bodies, request = Bodies(largest=100, budget=200), Upload(80)
        async with bodies.admit(request):
            self.assertEqual((bodies.used(), request.read), (80, 0))
        self.assertEqual(bodies.used(), 0)

    async def test_a_body_beyond_the_budget_is_refused_and_nothing_of_it_is_kept(self):
        bodies, late = Bodies(largest=100, budget=100), Upload(40)
        async with bodies.admit(Upload(80)):
            with self.assertRaises(Overloaded) as caught:
                async with bodies.admit(late):
                    self.fail("it came in")
            self.assertGreaterEqual(caught.exception.retry_after, 1)
            self.assertEqual((bodies.used(), late.read), (80, 40))  # 讀到結尾，讓呼叫端看得到 429
            async with bodies.admit(Upload(20)):  # 較小的仍裝得下
                self.assertEqual(bodies.used(), 100)
        self.assertEqual((bodies.used(), bodies.stats()["rejected"]), (0, 1))
        async with bodies.admit(late):
            pass

    async def test_a_body_of_unknown_size_counts_as_the_largest_until_it_is_read(self):
        for headers in ({}, {"content-length": "?"}, {"content-length": "8", "transfer-encoding": "chunked"}):
            bodies = Bodies(largest=100, budget=150)
            async with bodies.admit(Upload(8, headers)) as place:
                self.assertEqual(bodies.used(), 100, headers)
                place.size = 8
                self.assertEqual(bodies.used(), 8)
            self.assertEqual(bodies.used(), 0)

    async def test_a_body_that_is_too_large_takes_no_more_than_what_is_kept_of_it(self):
        bodies = Bodies(largest=100, budget=150)
        async with bodies.admit(Upload(4000)):
            self.assertEqual(bodies.used(), 100)

    async def test_the_place_is_given_back_when_the_request_fails_or_is_cancelled(self):
        bodies = Bodies(largest=100, budget=100)
        with self.assertRaises(ConnectionError):
            async with bodies.admit(Upload(100)):
                raise ConnectionError
        self.assertEqual(bodies.used(), 0)

        async def wait():
            async with bodies.admit(Upload(100)):
                await asyncio.sleep(60)

        task = asyncio.create_task(wait())
        await asyncio.sleep(0)
        self.assertEqual(bodies.used(), 100)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(bodies.used(), 0)

    async def test_a_request_alone_always_comes_in_and_no_budget_is_no_limit(self):
        async with Bodies(largest=100, budget=10).admit(Upload(80)):
            pass
        bodies = Bodies(largest=100, budget=0)
        async with bodies.admit(Upload(100)), bodies.admit(Upload(100)):
            self.assertEqual(bodies.used(), 200)


class Holder:
    """佔住核心直到被告知結束的 job。"""

    def __init__(self, cores, pool, cost, started):
        self.end = asyncio.Event()
        self.task = asyncio.create_task(self.run(cores, pool, cost, started))

    async def run(self, cores, pool, cost, started):
        async with cores.hold(pool, cost):
            started()
            await self.end.wait()


class CoresTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cores, self.started = Cores(8), []

    async def start(self, pool, cost, name=None):
        job = Holder(self.cores, pool, cost, lambda: self.started.append(name or pool))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return job

    async def finish(self, *jobs):
        for job in jobs:
            job.end.set()
        await asyncio.gather(*(job.task for job in jobs))
        await asyncio.sleep(0)

    async def test_a_pool_alone_gets_every_core_and_no_more(self):
        jobs = [await self.start("fast", 2) for _ in range(5)]
        self.assertEqual((len(self.started), self.cores.stats()), (4, {"total": 8, "used": 8}))
        await self.finish(jobs[0])
        self.assertEqual(len(self.started), 5)
        await self.finish(*jobs[1:])
        self.assertEqual(self.cores.stats()["used"], 0)

    async def test_the_first_job_of_a_pool_never_waits_for_another_pool(self):
        busy = [await self.start("dual", 4) for _ in range(2)]
        quick = await self.start("fast", 2)
        self.assertEqual(self.started, ["dual", "dual", "fast"])
        await self.finish(quick, *busy)

    async def test_a_waiting_job_starts_when_its_pool_has_none_left_though_no_core_is_free(self):
        slow = [await self.start("dual", 4), await self.start("fast", 2), await self.start("fast", 2)]
        waiting = await self.start("dual", 4, "second dual")
        await self.finish(slow[1])
        self.assertNotIn("second dual", self.started)
        more = await self.start("fast", 2, "behind it")
        self.assertNotIn("behind it", self.started)  # 雖然有兩個空閒核心
        await self.finish(slow[0])
        self.assertEqual(self.started[-2:], ["second dual", "behind it"])
        await self.finish(slow[2], waiting, more)

    async def test_one_that_is_cancelled_gives_its_place_back(self):
        jobs = [await self.start("dual", 4) for _ in range(3)]
        behind = await self.start("fast", 2)
        jobs[2].task.cancel()  # 仍在等待
        jobs[1].task.cancel()  # 執行中
        await asyncio.gather(jobs[1].task, jobs[2].task, return_exceptions=True)
        self.assertEqual(self.cores.stats()["used"], 6)
        await self.finish(jobs[0], behind)
        self.assertEqual((self.cores.stats()["used"], len(self.cores.waiting)), (0, 0))


class FootprintTest(unittest.TestCase):
    def test_it_grows_with_the_memory_a_process_uses(self):
        before = footprint(os.getpid())
        self.assertGreater(before, MB)
        block = b"x" * (50 * MB)
        self.assertAlmostEqual((footprint(os.getpid()) - before) / MB, len(block) / MB, delta=10)

    def test_a_process_that_is_gone_takes_nothing(self):
        gone = subprocess.Popen(["/usr/bin/true"])
        gone.wait()
        self.assertEqual(footprint(gone.pid), 0)


class OrphanTest(unittest.TestCase):
    def test_workers_do_not_outlive_a_killed_service(self):
        service = subprocess.Popen([sys.executable, "-B", "-c", SERVICE], stdout=subprocess.PIPE, text=True,
                                   env={**os.environ,
                                        "PYTHONPATH": os.pathsep.join([str(pathlib.Path(__file__).parent), *sys.path])})
        assert service.stdout is not None
        try:
            worker = int(service.stdout.readline())
        finally:
            service.kill()
            service.wait()
            service.stdout.close()
        for _ in range(100):
            try:
                os.kill(worker, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(worker, signal.SIGKILL)
        self.fail("the worker process was still alive 10 seconds after its parent")


SERVICE = """
import asyncio
import test_queueing
from aigw.queueing import WorkerPool

async def main():
    pool = WorkerPool(1)
    print(await pool.run(test_queueing.pid_of, None), flush=True)
    await asyncio.sleep(60)

asyncio.run(main())
"""


class WorkerPoolTest(unittest.IsolatedAsyncioTestCase):
    async def pool(self, size=1, batch_limit=0, timeout=20, memory_limit=0):
        pool = WorkerPool(size, batch_limit=batch_limit, timeout=timeout, memory_limit=memory_limit)
        self.addAsyncCleanup(pool.close)
        return pool

    async def occupy(self, pool, seconds=1.0):
        """讓唯一的程序保持忙碌，使後面的 job 必須在佇列等待。"""
        task = asyncio.create_task(pool.run(sleep, seconds))
        await asyncio.sleep(0.1)
        return task

    async def test_merges_waiting_jobs_and_returns_each_its_part(self):
        pool = await self.pool(batch_limit=10)
        busy = await self.occupy(pool)
        results = await asyncio.gather(*(pool.run(double, items, batch=True) for items in ([1, 2], [3], [4, 5])))
        await busy
        self.assertEqual(results, [[(2, 5), (4, 5)], [(6, 5)], [(8, 5), (10, 5)]])
        self.assertEqual(pool.merged, 2)

    async def test_merges_waiting_jobs_across_tenants_up_to_batch_limit(self):
        pool = await self.pool(batch_limit=4)
        busy = await self.occupy(pool)
        results = await asyncio.gather(
            pool.run(double, [1, 2], batch=True, tenant="tenant-a"),
            pool.run(double, [3, 4], batch=True, tenant="tenant-b"),
            pool.run(double, [5], batch=True, tenant="tenant-c"),
        )
        await busy
        self.assertEqual(results[:2], [[(2, 4), (4, 4)], [(6, 4), (8, 4)]])
        self.assertEqual(results[2], [(10, 1)])
        self.assertEqual(pool.merged, 1)

    async def test_batch_limit_splits_calls(self):
        pool = await self.pool(batch_limit=3)
        busy = await self.occupy(pool)
        results = await asyncio.gather(*(pool.run(double, [n, n], batch=True) for n in (1, 2, 3)))
        await busy
        self.assertEqual([part[0][1] for part in results], [2, 2, 2])

    async def test_pools_that_share_the_cores_start_one_job_more_than_fits_at_most(self):
        cores, most = Cores(4), 0
        pools = [WorkerPool(size, timeout=20, share=(cores, name, cost))
                 for name, size, cost in (("fast", 4, 1), ("dual", 2, 2))]
        for pool in pools:
            self.addAsyncCleanup(pool.close)
        await asyncio.gather(*(pool.run(pid_of, None) for pool in pools for _ in range(8)))  # 全部已開始
        jobs = [asyncio.create_task(pool.run(sleep, 0.2)) for pool in pools for _ in range(6)]
        while not all(job.done() for job in jobs):
            most = max(most, cores.used)
            await asyncio.sleep(0.01)
        self.assertEqual([await job for job in jobs], [0.2] * 12)
        self.assertEqual((most, cores.used), (6, 0))  # fast 的四個 job，以及 dual 永遠可執行的一個

    async def test_hung_job_is_killed_without_affecting_the_other_process(self):
        pool = await self.pool(size=2, timeout=3)
        hung = asyncio.create_task(pool.run(sleep, 60))
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)
        with self.assertRaises(WorkerFailed):
            await hung
        self.assertEqual(await asyncio.gather(pool.run(sleep, 0.1), pool.run(sleep, 0.2)), [0.1, 0.2])

    async def test_a_process_that_takes_too_much_memory_is_killed_without_affecting_the_other(self):
        pool = await self.pool(size=2, memory_limit=80 * MB)
        with self.assertLogs("uvicorn.error", "ERROR") as log:
            large = asyncio.create_task(pool.run(swell, 100))
            self.assertEqual(await pool.run(sleep, 0.5), 0.5)
            with self.assertRaisesRegex(WorkerFailed, "too much memory"):
                await large
        self.assertRegex(log.output[0], r"takes \d+ MB of memory, over its limit of 80 MB")
        self.assertEqual(await asyncio.gather(pool.run(sleep, 0.1), pool.run(sleep, 0.2)), [0.1, 0.2])

    async def test_a_process_under_the_limit_or_without_one_is_left_alone(self):
        for limit, megabytes in ((80 * MB, 10), (0, 100)):
            pool = await self.pool(memory_limit=limit)
            first = await pool.run(keep, megabytes)
            await pool.run(sleep, 0.3)
            self.assertEqual(await pool.run(pid_of, None), first)

    async def test_what_a_finished_job_leaves_behind_does_not_fail_the_next_one(self):
        pool = await self.pool(memory_limit=80 * MB)
        with mock.patch.object(queueing, "WATCH_EVERY", 60):  # 還沒人看，job 就結束了
            first = await pool.run(keep, 100)
            self.assertNotEqual(await pool.run(pid_of, None), first)

    async def test_crashed_process_is_replaced(self):
        pool = await self.pool()
        with self.assertRaises(WorkerFailed):
            await pool.run(crash, None)
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)

    async def test_process_that_died_while_idle_costs_no_request(self):
        pool = await self.pool()
        await pool.run(sleep, 0.1)
        for process in list(pool.processes[0].executor._processes.values()):
            process.kill()
        await asyncio.sleep(0.5)
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)

    async def test_failing_job_tells_where_and_what_kind_but_not_the_message_and_keeps_the_process(self):
        pool = await self.pool()
        with self.assertLogs("uvicorn.error", "ERROR") as log, self.assertRaises(JobFailed) as caught:
            await pool.run(fail, None)
        told = "".join(traceback.format_exception(caught.exception))  # 沒人處理時伺服器會記錄什麼
        self.assertIn("ValueError", told)
        self.assertNotIn("SECRET", told + "".join(log.output))
        self.assertRegex(log.output[0], r"ValueError at .*test_queueing\.py:\d+ fail")
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)

    async def test_a_job_that_lost_a_process_of_its_own_says_so_and_keeps_its_worker(self):
        pool = await self.pool()
        first = await pool.run(pid_of, None)
        with self.assertRaisesRegex(WorkerFailed, "a process the job started"):
            await pool.run(lose_a_helper, None)
        self.assertEqual(await pool.run(pid_of, None), first)

    async def test_rejection_reaches_the_caller_intact(self):
        pool = await self.pool()
        with self.assertRaises(Rejected) as caught:
            await pool.run(reject, None)
        self.assertEqual((caught.exception.status, caught.exception.message), (413, "too large"))

    async def test_job_of_a_departed_caller_is_not_run(self):
        pool = await self.pool()

        async def gone():
            return False

        started = time.perf_counter()
        with self.assertRaises(Abandoned):
            await pool.run(sleep, 30, wanted=gone)
        self.assertLess(time.perf_counter() - started, 5)


class FailedLoadTest(unittest.IsolatedAsyncioTestCase):
    """程序載入不了所需東西（例如它預熱的模型）時 pool 怎麼做。"""

    async def pool(self, failing, size=1, delays=(0.1, 0.1), preload=load):
        patcher = mock.patch.object(queueing, "RELOAD_AFTER", delays)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        pool = WorkerPool(size, functools.partial(preload, folder.name, failing), timeout=20)
        self.addAsyncCleanup(pool.close)
        return pool

    def loads(self):
        return len(os.listdir(self.folder))

    async def settled(self, pool):
        """等到 pool 沒有東西可再嘗試 -> 各程序的狀態。"""
        async with asyncio.timeout(30):
            while pool.reloads:
                await asyncio.sleep(0.05)
        return [process.state for process in pool.processes]

    async def test_processes_that_fail_to_load_together_are_started_again(self):
        with self.assertLogs("uvicorn.error", "WARNING") as log:
            pool = await self.pool(range(3), size=3)
            self.assertEqual(await self.settled(pool), ["ready"] * 3)
        self.assertEqual(self.loads(), 6)
        self.assertIn("worker failed to start: cannot load the model", "".join(log.output))

    async def test_they_are_started_again_one_at_a_time(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool = await self.pool(range(3), size=3, delays=(0,), preload=load_alone)
            self.assertEqual(await self.settled(pool), ["ready"] * 3)

    async def test_after_the_last_try_it_is_failed_and_still_takes_jobs(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool = await self.pool(range(99))
            self.assertEqual(await self.settled(pool), ["failed"])
        await asyncio.sleep(0.5)
        self.assertEqual((pool.state(), self.loads()), ("failed", 3))
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)
        self.assertEqual(pool.state(), "ready")

    async def one_failed_one_ready(self, delay):
        """兩個程序中有一個載入失敗 -> pool，以及成功那個程序的編號。"""
        pool = await self.pool(range(1), size=2, delays=(delay,))
        async with asyncio.timeout(30):
            while sorted(process.state for process in pool.processes) != ["failed", "ready"]:
                await asyncio.sleep(0.05)
        ready = next(process for process in pool.processes if process.state == "ready")
        return pool, next(iter(ready._children()))

    async def test_one_that_is_to_be_started_again_leaves_jobs_to_one_that_can_serve(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool, ready = await self.one_failed_one_ready(60)
            self.assertEqual(await asyncio.gather(*(pool.run(nap, 0.1) for _ in range(4))), [ready] * 4)

    async def test_once_started_again_it_takes_from_the_jobs_that_are_waiting(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool, ready = await self.one_failed_one_ready(2)
            served = await asyncio.gather(*(pool.run(nap, 0.3) for _ in range(20)))
        self.assertEqual((served[0], len(set(served))), (ready, 2))

    async def test_a_job_does_not_wait_for_the_next_try_when_no_process_can_serve(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool = await self.pool(range(2), size=2, delays=(60,))
            async with asyncio.timeout(20):
                while pool.state() != "failed":
                    await asyncio.sleep(0.05)
                await pool.run(sleep, 0.1)
        self.assertEqual((pool.state(), self.loads()), ("ready", 2))

    async def test_a_process_is_not_started_again_under_its_job(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool = await self.pool(range(1), delays=(0,))
            self.assertEqual(await pool.run(sleep, 1), 1)  # 它排在失敗的載入後面
            # job 成功，並不代表載入失敗的東西能用：仍會啟動新程序
            self.assertEqual((await self.settled(pool), self.loads()), (["ready"], 2))

    async def test_a_replacement_that_fails_to_load_is_started_again_too(self):
        with self.assertLogs("uvicorn.error", "WARNING"):
            pool = await self.pool({1})
            self.assertEqual(await self.settled(pool), ["ready"])
            with self.assertRaises(WorkerFailed):
                await pool.run(crash, None)
            self.assertEqual((await self.settled(pool), self.loads()), (["ready"], 3))


class FairQueueAndPressureTest(unittest.IsolatedAsyncioTestCase):
    async def test_lane_rejects_under_critical_memory_pressure(self):
        lane = Lane(slots=2, queue=4, pressure_limit=4, pressure_fn=lambda: 4)
        with self.assertRaises(Overloaded) as caught:
            with lane.admit():
                pass
        self.assertEqual((caught.exception.retry_after, lane.rejected), (10, 1))

        normal = Lane(slots=2, queue=4, pressure_limit=4, pressure_fn=lambda: 1)
        with normal.admit():
            self.assertEqual(normal.pending, 1)
        self.assertEqual(normal.pending, 0)

    async def test_worker_pool_serves_tenants_round_robin(self):
        pool = WorkerPool(1)
        self.addAsyncCleanup(pool.close)
        busy = asyncio.create_task(pool.run(sleep, 0.4, tenant="warmup"))
        await asyncio.sleep(0.1)

        order: list[str] = []

        async def submit(name: str, tenant: str) -> None:
            await pool.run(sleep, 0.05, tenant=tenant)
            order.append(name)

        tasks = [asyncio.create_task(submit(f"a{i}", "tenant-a")) for i in range(6)]
        tasks.append(asyncio.create_task(submit("b0", "tenant-b")))
        await asyncio.gather(busy, *tasks)
        # 租戶 B 必須排在租戶 A 佇列中的第 3 個 job 之前。
        self.assertLess(order.index("b0"), order.index("a2"))

    def test_tenant_from_headers_priority_and_secret_hashing(self):
        from aigw.queueing import tenant_from_headers

        self.assertEqual(tenant_from_headers({}), "default")
        self.assertEqual(tenant_from_headers({"X-Project-Id": "proj-1", "X-Tenant-Id": "t-1"}), "proj-1")
        self.assertEqual(tenant_from_headers({"x-tenant-id": "t-2", "x-litellm-user-id": "u-1"}), "t-2")
        self.assertEqual(tenant_from_headers({"X-LiteLLM-User-Id": "u-2", "X-Forwarded-User": "f-1"}), "u-2")
        self.assertEqual(tenant_from_headers({"X-Forwarded-User": "f-2"}), "f-2")
        self.assertEqual(len(tenant_from_headers({"X-Project-Id": "p" * 100})), 64)
        secret = "sk-super-secret-token"
        hashed = tenant_from_headers({"Authorization": f"Bearer {secret}"})
        self.assertTrue(hashed.startswith("key:"))
        self.assertNotIn(secret, hashed)
        self.assertEqual(len(hashed), 16)

    def test_priority_from_headers(self):
        from aigw.queueing import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_NORMAL, priority_from_headers

        self.assertEqual(priority_from_headers({}), PRIORITY_NORMAL)
        self.assertEqual(priority_from_headers({"X-Priority": "high"}), PRIORITY_HIGH)
        self.assertEqual(priority_from_headers({"x-priority": "URGENT"}), PRIORITY_HIGH)
        self.assertEqual(priority_from_headers({"X-Priority": "0"}), PRIORITY_HIGH)
        self.assertEqual(priority_from_headers({"X-Priority": "low"}), PRIORITY_LOW)
        self.assertEqual(priority_from_headers({"X-Priority": "batch"}), PRIORITY_LOW)
        self.assertEqual(priority_from_headers({"X-Priority": "2"}), PRIORITY_LOW)
        self.assertEqual(priority_from_headers({"X-Priority": "normal"}), PRIORITY_NORMAL)

    async def test_reserved_interactive_slot_preempts_low_priority(self):
        from aigw.queueing import PRIORITY_HIGH, PRIORITY_LOW

        pool = WorkerPool(2)
        self.addAsyncCleanup(pool.close)
        order: list[str] = []

        async def submit(name: str, secs: float, priority: int) -> None:
            await pool.run(sleep, secs, tenant=name, priority=priority)
            order.append(name)

        low_tasks = [asyncio.create_task(submit(f"low-{i}", 0.4, PRIORITY_LOW)) for i in range(4)]
        await asyncio.sleep(0.1)
        high_task = asyncio.create_task(submit("high-0", 0.05, PRIORITY_HIGH))
        await asyncio.gather(high_task, *low_tasks)
        # 因為 2 個 worker 中保留 1 個給互動流量，high-0 遠早於 low 的尾端完成。
        self.assertLess(order.index("high-0"), 2)

    async def test_fair_lock_priority_and_drr(self):
        from aigw.queueing import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_NORMAL, FairLock

        lock = FairLock()
        order: list[str] = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def holder() -> None:
            async with lock.hold(tenant="init", priority=PRIORITY_NORMAL):
                started.set()
                await release.wait()

        async def waiter(name: str, tenant: str, priority: int) -> None:
            async with lock.hold(tenant=tenant, priority=priority):
                order.append(name)

        t_init = asyncio.create_task(holder())
        await started.wait()
        tasks = [
            asyncio.create_task(waiter("low-a1", "a", PRIORITY_LOW)),
            asyncio.create_task(waiter("low-a2", "a", PRIORITY_LOW)),
            asyncio.create_task(waiter("low-b1", "b", PRIORITY_LOW)),
            asyncio.create_task(waiter("high-1", "u", PRIORITY_HIGH)),
        ]
        await asyncio.sleep(0.02)
        self.assertEqual(lock.stats(), {"busy": True, "queued": {"high": 1, "normal": 0, "low": 3}})
        release.set()
        await asyncio.gather(t_init, *tasks)
        self.assertEqual(lock.stats(), {"busy": False, "queued": {"high": 0, "normal": 0, "low": 0}})
        self.assertEqual(order[0], "high-1")
        self.assertLess(order.index("low-b1"), order.index("low-a2"))

    async def test_background_yields_under_critical_memory_pressure(self):
        pressure = 4
        lane = Lane(1, 2, pressure_limit=4, pressure_fn=lambda: pressure)
        entered = asyncio.Event()

        async def bg() -> None:
            async with lane.background():
                entered.set()

        with mock.patch.object(queueing, "WATCH_EVERY", 0.01):
            task = asyncio.create_task(bg())
            await asyncio.sleep(0.04)
            self.assertFalse(entered.is_set())
            pressure = 1
            await asyncio.wait_for(task, timeout=1.0)
            self.assertTrue(entered.is_set())


if __name__ == "__main__":
    unittest.main()
