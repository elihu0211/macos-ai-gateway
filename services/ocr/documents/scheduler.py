"""Feeds the pages of waiting documents to the readers, a few at a time. Standard library only.

Each lane (fast, dual, full) has its own runners, so a slow document never holds up a quick one.
The reader decides how a page is read and waits for a free place in the service's queues.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
from typing import Protocol

from aigw.queueing import JobFailed, Rejected, WorkerFailed
from documents.render import select_pages

from documents.store import Store

log = logging.getLogger("uvicorn.error")

# A page that takes its worker process down (a crash, the timeout, too much memory) is tried once more. After this
# many such pages in a row the rest of the document is given up: each of them may hold a process until the timeout.
MAX_LOST = 2


class Reader(Protocol):
    async def count_pages(self, job: dict) -> int: ...

    async def read_page(self, job: dict, number: int) -> dict: ...


class Scheduler:
    def __init__(self, store: Store, reader: Reader, runners: dict[str, int], max_pages: int,
                 sweep: float = 60.0, backoff: float = 2.0):
        self.store, self.reader, self.runners = store, reader, runners
        self.max_pages, self.sweep, self.backoff = max_pages, sweep, backoff
        self.work: dict[str, asyncio.Event] = {}
        self.watchers: dict[str, asyncio.Event] = {}
        self.running: dict[str, set[asyncio.Task]] = {}
        self.crashed: dict[str, set[int]] = {}  # per job, the pages that took a worker process down once
        self.lost: collections.Counter[str] = collections.Counter()  # per job, pages lost that way since one was read
        self.tasks: list[asyncio.Task] = []
        self.stopping = False

    async def start(self) -> None:
        self.stopping = False
        await asyncio.to_thread(self.store.recover)
        self.work = {lane: asyncio.Event() for lane in self.runners}
        self.tasks = [asyncio.create_task(self._serve(lane)) for lane, count in self.runners.items() for _ in range(count)]
        self.tasks.append(asyncio.create_task(self._sweep()))

    async def stop(self) -> None:
        self.stopping = True
        running = [task for tasks in self.running.values() for task in tasks]
        for task in [*self.tasks, *running]:
            task.cancel()
        await asyncio.gather(*self.tasks, *running, return_exceptions=True)

    def wake(self) -> None:
        for event in self.work.values():
            event.set()

    def changed(self, job_id: str) -> asyncio.Event:
        """Set at the next change of the job. Take it before reading the state, so none is missed."""
        return self.watchers.setdefault(job_id, asyncio.Event())

    def notify(self, job_id: str) -> None:
        event = self.watchers.pop(job_id, None)
        if event:
            event.set()

    def cancel(self, job_id: str) -> None:
        """Drop the queued work of a deleted job. A page already inside a worker process finishes
        there, and its result is thrown away."""
        for task in self.running.get(job_id, ()):
            task.cancel()
        self.crashed.pop(job_id, None)
        self.lost.pop(job_id, None)
        self.notify(job_id)

    async def _serve(self, lane: str) -> None:
        while True:
            self.work[lane].clear()
            item = self.store.claim(lane)
            if item is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.work[lane].wait(), 5)
                continue
            job_id = item[1]["id"]
            self.notify(job_id)
            task = asyncio.create_task(self._run(*item))
            self.running.setdefault(job_id, set()).add(task)
            try:
                # wait without sharing the fate of the task: cancelling a job must not stop the runner
                await asyncio.wait([task])
            finally:
                if task.done():
                    self.running[job_id].discard(task)
                    if not self.running[job_id]:
                        del self.running[job_id]

    async def _run(self, kind: str, job: dict, number: int | None) -> None:
        job_id = job["id"]
        page = number if number is not None else 0  # a split has no page of its own
        try:
            if kind == "split":
                count = await self.reader.count_pages(job)
                numbers = select_pages(job.get("page_selection"), count)
                if not 0 < len(numbers) <= self.max_pages:
                    raise Rejected(413, f"{len(numbers)} pages; a document may have 1 to {self.max_pages}")
                self.store.set_pages(job_id, numbers)
            else:
                self.store.page_done(job_id, page, await self.reader.read_page(job, page))
                self.lost.pop(job_id, None)
        except asyncio.CancelledError:
            if self.stopping:
                self.store.release(job_id, number)
            raise
        except Rejected as error:  # the file itself is at fault: trying again cannot help
            if kind == "split":
                self.store.split_failed(job_id, error.message, retry=False)
            else:
                self.store.page_failed(job_id, page, error.message, retry=False)
        except Exception as error:
            # the message of an unexpected error may quote the document, so only its type is logged
            name = error.kind if isinstance(error, JobFailed) else type(error).__name__
            log.warning("document %s page %s: %s", job_id, number, name)
            crash = isinstance(error, WorkerFailed)
            again = not (crash and page in self.crashed.get(job_id, ()))
            if crash:
                self.crashed.setdefault(job_id, set()).add(page)
            await asyncio.sleep(self.backoff)
            if kind == "split":
                self.store.split_failed(job_id, "the file could not be processed", retry=again)
            elif not self.store.page_failed(job_id, page, "the page could not be processed", retry=again) and crash:
                self._page_lost(job_id)
        finally:
            self.notify(job_id)
            self.wake()

    def _page_lost(self, job_id: str) -> None:
        self.lost[job_id] += 1
        if self.lost[job_id] < MAX_LOST:
            return
        log.warning("document %s: %s pages in a row took their worker process down, the rest is not read",
                    job_id, self.lost[job_id])
        self.store.give_up(job_id, "not read, because other pages of this file made the worker process fail")
        for task in self.running.get(job_id, ()):
            if task is not asyncio.current_task():
                task.cancel()

    async def _sweep(self) -> None:
        while True:
            try:
                for job_id in await asyncio.to_thread(self.store.expire):
                    self.cancel(job_id)
            except Exception:
                log.exception("expiring documents failed")
            await asyncio.sleep(self.sweep)
