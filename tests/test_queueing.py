"""Tests for lib/aigw/queueing.py. Standard library only: python3 -m unittest discover -s tests"""
import asyncio
import os
import pathlib
import signal
import subprocess
import sys
import time
import traceback
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "lib"))
from aigw.queueing import Abandoned, JobFailed, Lane, Overloaded, Rejected, WorkerFailed, WorkerPool  # noqa: E402


# job functions live at module level so that spawned processes can import them
def pid_of(_):
    return os.getpid()


def sleep(seconds):
    time.sleep(seconds)
    return seconds


def double(items):
    """Each result also says how many items shared the call."""
    return [(item * 2, len(items)) for item in items]


def crash(_):
    os._exit(1)


def fail(_):
    raise ValueError("cannot place the line SECRET OF THE PAGE")


def reject(_):
    raise Rejected(413, "too large")


class LaneTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_beyond_running_and_waiting_places(self):
        lane = Lane(slots=1, queue=1)
        with lane.admit(), lane.admit():
            with self.assertRaises(Overloaded) as caught:
                with lane.admit():
                    pass
            self.assertGreaterEqual(caught.exception.retry_after, 1)
        self.assertEqual((lane.pending, lane.rejected), (0, 1))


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
    async def pool(self, size=1, batch_limit=0, timeout=20):
        pool = WorkerPool(size, batch_limit=batch_limit, timeout=timeout)
        self.addAsyncCleanup(pool.close)
        return pool

    async def occupy(self, pool, seconds=1.0):
        """Keep the only process busy so that later jobs have to wait in the queue."""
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

    async def test_batch_limit_splits_calls(self):
        pool = await self.pool(batch_limit=3)
        busy = await self.occupy(pool)
        results = await asyncio.gather(*(pool.run(double, [n, n], batch=True) for n in (1, 2, 3)))
        await busy
        self.assertEqual([part[0][1] for part in results], [2, 2, 2])

    async def test_hung_job_is_killed_without_affecting_the_other_process(self):
        pool = await self.pool(size=2, timeout=3)
        hung = asyncio.create_task(pool.run(sleep, 60))
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)
        with self.assertRaises(WorkerFailed):
            await hung
        self.assertEqual(await asyncio.gather(pool.run(sleep, 0.1), pool.run(sleep, 0.2)), [0.1, 0.2])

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
        told = "".join(traceback.format_exception(caught.exception))  # what a server logs when nobody handles it
        self.assertIn("ValueError", told)
        self.assertNotIn("SECRET", told + "".join(log.output))
        self.assertRegex(log.output[0], r"ValueError at .*test_queueing\.py:\d+ fail")
        self.assertEqual(await pool.run(sleep, 0.1), 0.1)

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


if __name__ == "__main__":
    unittest.main()
