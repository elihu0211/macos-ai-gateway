"""Feeds the pages of waiting documents to the readers, a few at a time. Standard library only.

Each lane (fast, dual, full) has its own runners, so a slow document never holds up a quick one.
The reader decides how a page is read and waits for a free place in the service's queues.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Protocol

from aigw.queueing import JobFailed, Rejected

from documents.store import Store

log = logging.getLogger("uvicorn.error")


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
                if not 0 < count <= self.max_pages:
                    raise Rejected(413, f"{count} pages; a document may have 1 to {self.max_pages}")
                self.store.set_pages(job_id, count)
            else:
                self.store.page_done(job_id, page, await self.reader.read_page(job, page))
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
            await asyncio.sleep(self.backoff)
            if kind == "split":
                self.store.split_failed(job_id, "the file could not be processed", retry=True)
            else:
                self.store.page_failed(job_id, page, "the page could not be processed", retry=True)
        finally:
            self.notify(job_id)
            self.wake()

    async def _sweep(self) -> None:
        while True:
            try:
                for job_id in await asyncio.to_thread(self.store.expire):
                    self.cancel(job_id)
            except Exception:
                log.exception("expiring documents failed")
            await asyncio.sleep(self.sweep)
