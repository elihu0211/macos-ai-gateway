"""Job store, scheduler, result formats and background admission. Standard library only."""
import asyncio
import hashlib
import json
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "lib"), str(ROOT / "services" / "ocr")]

from aigw.queueing import JobFailed, Lane, Overloaded, Rejected, WorkerFailed  # noqa: E402
from documents.records import NAMESPACE, Signer, SigningError  # noqa: E402
from documents.results import as_json, as_markdown, as_text, document, to_check  # noqa: E402
from documents.scheduler import Scheduler  # noqa: E402
from documents.store import MAX_ATTEMPTS, IdempotencyConflict, NotDeleted, Store  # noqa: E402


SHA = hashlib.sha256(b"%PDF-").hexdigest()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Stored(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.clock = pathlib.Path(folder.name), Clock()
        self.store = Store(self.folder, ttl=100, clock=self.clock)
        self.addCleanup(lambda: self.store.close())

    def create(self, owner="alice", key=None, fingerprint="f", lane="dual", task="text"):
        upload = self.folder / "incoming" / f"upload-{len(list(self.folder.rglob('*')))}"
        upload.write_bytes(b"%PDF-")
        return self.store.create(owner, upload, lane=lane, model="hybrid-ocr", task=task, dpi=200,
                                 filename="王小明.pdf", media_type="application/pdf", size=5, sha256=SHA,
                                 fingerprint=fingerprint, idempotency_key=key)

    def claimed(self, lane: str) -> tuple[str, dict, Any]:
        """store.claim() for a test that has put work in: it is there."""
        claim = self.store.claim(lane)
        assert claim is not None
        return claim

    def got(self, job_id: str, owner: str) -> dict:
        job = self.store.get(job_id, owner)
        assert job is not None
        return job

    def split(self, pages):
        kind, job, _ = self.claimed("fast")
        self.assertEqual(kind, "split")
        self.store.set_pages(job["id"], pages)
        return job["id"]


class Ownership(Stored):
    def test_only_the_owner_sees_and_deletes_a_job(self):
        job, _ = self.create("alice")
        self.assertIsNone(self.store.get(job["id"], "bob"))
        self.assertFalse(self.store.delete(job["id"], "bob"))
        self.assertTrue(self.store.source(job["id"]).exists())
        self.assertTrue(self.store.delete(job["id"], "alice"))
        self.assertFalse(self.store.source(job["id"]).parent.exists())
        self.assertIsNone(self.store.get(job["id"], "alice"))

    def test_same_key_replays_and_a_changed_request_conflicts(self):
        first, created = self.create(key="k")
        again, created_again = self.create(key="k")
        self.assertEqual((created, created_again, again["id"]), (True, False, first["id"]))
        with self.assertRaises(IdempotencyConflict):
            self.create(key="k", fingerprint="other")

    def test_keys_are_private_to_a_caller(self):
        first, _ = self.create("alice", key="k")
        second, created = self.create("bob", key="k", fingerprint="other")
        self.assertTrue(created)
        self.assertNotEqual(first["id"], second["id"])

    def test_an_expired_key_can_be_used_again(self):
        first, _ = self.create(key="k")
        self.clock.now += 101
        second, created = self.create(key="k", fingerprint="other")
        self.assertTrue(created)
        self.assertNotEqual(first["id"], second["id"])


class Progress(Stored):
    def test_job_ends_when_every_page_has_and_the_upload_goes(self):
        job, _ = self.create()
        job_id = self.split(2)
        for _ in range(2):
            _, _, number = self.claimed("dual")
            self.store.page_done(job_id, number, {"text": f"page {number}", "review": number - 1})
        done = self.got(job_id, "alice")
        self.assertEqual(done["status"], "completed")
        self.assertFalse(self.store.source(job_id).exists())
        self.assertEqual([p["review"] for p in self.store.page_states(job_id)], [0, 1])
        self.assertIsNone(self.store.claim("dual"))

    def test_a_page_is_retried_and_then_given_up(self):
        self.create()
        job_id = self.split(1)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.claimed("dual")
            self.assertEqual(self.store.page_failed(job_id, 1, "boom", retry=True), attempt < MAX_ATTEMPTS)
        job = self.got(job_id, "alice")
        self.assertEqual((job["status"], job["error"]), ("failed", "1 page(s) failed"))

    def test_callers_take_turns(self):
        self.create("alice")
        self.create("bob")
        alice, bob = self.split(3), self.split(3)
        claimed = [self.claimed("dual")[1]["id"] for _ in range(4)]
        self.assertEqual(claimed, [alice, bob, alice, bob])

    def test_lanes_only_get_their_own_jobs(self):
        self.create(lane="full")
        self.split(1)
        self.assertIsNone(self.store.claim("dual"))
        self.assertIsNone(self.store.claim("fast"))
        self.assertIsNotNone(self.store.claim("full"))

    def test_restart_resumes_where_it_stopped(self):
        self.create()
        job_id = self.split(2)
        _, _, number = self.claimed("dual")
        self.store.page_done(job_id, number, {"text": "one"})
        self.claimed("dual")  # in progress when the service dies
        (self.folder / "files" / "stray").mkdir()
        self.store.close()
        self.store = Store(self.folder, ttl=100, clock=self.clock)
        self.store.recover()
        self.assertFalse((self.folder / "files" / "stray").exists())
        self.assertTrue(self.store.source(job_id).exists())
        kind, job, number = self.claimed("dual")
        self.assertEqual((kind, job["id"], number), ("page", job_id, 2))

    def test_expired_jobs_are_removed(self):
        job, _ = self.create()
        self.clock.now += 101
        self.assertEqual(self.store.expire(), [job["id"]])
        self.assertFalse(self.store.source(job["id"]).parent.exists())
        self.assertEqual(self.store.active(), 0)


class Records(Stored):
    """What can be shown afterwards about a document that is gone."""

    def record(self, job_id: str, owner: str = "alice") -> dict:
        statement = self.store.record(job_id, owner)
        assert statement is not None
        return json.loads(statement)

    def test_a_delete_leaves_a_record_without_the_name_or_the_owner(self):
        job_id = self.create()[0]["id"]
        self.assertIsNone(self.store.record(job_id, "alice"))
        self.clock.now = 1050.0
        self.store.delete(job_id, "alice")
        record = self.record(job_id)
        self.assertEqual({key: record[key] for key in ("id", "sha256", "bytes", "reason", "created_at",
                                                       "file_deleted_at", "results_deleted_at")},
                         {"id": job_id, "sha256": SHA, "bytes": 5, "reason": "requested", "created_at": 1000,
                          "file_deleted_at": 1050, "results_deleted_at": 1050})
        self.assertIn("backups and snapshots", record["not_covered"])
        statement = self.store.record(job_id, "alice")
        assert statement is not None
        self.assertNotIn("alice", statement)
        self.assertNotIn(".pdf", statement)
        self.assertTrue(statement.isascii())  # the signed bytes survive any tool that copies them
        self.assertIsNone(self.store.record(job_id, "bob"))

    def test_the_file_of_a_finished_job_was_gone_when_it_finished(self):
        self.create()
        job_id = self.split(1)
        self.claimed("dual")
        self.clock.now = 1010.0
        self.store.page_done(job_id, 1, {"text": "one"})
        self.clock.now = 1111.0
        self.store.expire()
        record = self.record(job_id)
        self.assertEqual((record["reason"], record["file_deleted_at"], record["results_deleted_at"]),
                         ("expired", 1010, 1111))

    def test_no_record_while_the_file_is_still_there(self):
        job_id = self.create()[0]["id"]
        folder = self.store.source(job_id).parent
        folder.chmod(0o500)
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        with self.assertLogs("uvicorn.error", "ERROR"), self.assertRaises(NotDeleted):
            self.store.delete(job_id, "alice")
        self.assertIsNone(self.store.record(job_id, "alice"))
        self.assertTrue(self.store.pending_deletion(job_id, "alice"))
        folder.chmod(0o700)
        self.clock.now = 1200.0
        self.store.expire()
        record = self.record(job_id)
        # asked for by the caller, even though the sweep was what managed it
        self.assertEqual((record["reason"], record["results_deleted_at"], record["file_deleted_at"]),
                         ("requested", 1000, 1200))
        self.assertFalse(self.store.pending_deletion(job_id, "alice"))

    def test_records_are_dropped_after_their_own_time(self):
        self.store.close()
        self.store = Store(self.folder, ttl=100, clock=self.clock, record_ttl=1000)
        job_id = self.create()[0]["id"]
        self.store.delete(job_id, "alice")
        self.clock.now += 1000
        self.store.expire()
        self.assertIsNotNone(self.store.record(job_id, "alice"))
        self.clock.now += 1
        self.store.expire()
        self.assertIsNone(self.store.record(job_id, "alice"))

    def test_a_database_from_before_records_is_taken_over(self):
        job_id = self.create()[0]["id"]
        self.store.close()
        db = sqlite3.connect(self.folder / "documents.db")
        for column in ("sha256", "file_deleted", "results_deleted", "delete_reason"):
            db.execute(f"alter table jobs drop column {column}")
        db.execute("drop table deletions")
        db.commit()
        db.close()
        self.store = Store(self.folder, ttl=100, clock=self.clock)
        self.store.delete(job_id, "alice")
        self.assertIsNone(self.record(job_id)["sha256"])  # it was not kept then


class Signing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.signer = Signer(self.folder / "record-key")
        self.signer.prepare()

    def verifies(self, statement: str, signature: str) -> bool:
        """As the receiver of a record would check it, with only the public key."""
        public = (self.folder / "record-key.pub").read_text().split()
        (self.folder / "signers").write_text(f"documents {public[0]} {public[1]}\n")
        (self.folder / "statement.sig").write_text(signature)
        return subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(self.folder / "signers"), "-I", "documents",
                               "-n", NAMESPACE, "-s", str(self.folder / "statement.sig")],
                              input=statement.encode(), capture_output=True).returncode == 0

    def test_the_public_key_verifies_what_was_signed_and_nothing_else(self):
        signature = self.signer.sign('{"id":"doc_1"}')
        self.assertTrue(self.verifies('{"id":"doc_1"}', signature))
        self.assertFalse(self.verifies('{"id":"doc_2"}', signature))

    def test_the_key_is_private_and_kept(self):
        key = (self.folder / "record-key").read_text()
        self.assertEqual((self.folder / "record-key").stat().st_mode & 0o777, 0o600)
        again = Signer(self.folder / "record-key")
        again.prepare()
        self.assertEqual(((self.folder / "record-key").read_text(), again.key_id), (key, self.signer.key_id))
        self.assertTrue(self.signer.key_id.startswith("SHA256:"))

    def test_a_missing_key_is_reported(self):
        (self.folder / "record-key").unlink()
        with self.assertRaises(SigningError):
            self.signer.sign("{}")


class Undeletable(Stored):
    """The disk refuses to delete an upload: nobody is told it is gone, and it is tried again."""

    def stuck(self, job_id: str) -> pathlib.Path:
        folder = self.store.source(job_id).parent
        folder.chmod(0o500)  # what is in a folder nobody may write to cannot be deleted
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        return folder

    def test_delete_says_so_and_can_be_asked_again(self):
        job, _ = self.create(key="k")
        job_id = self.split(1)
        self.claimed("dual")
        folder = self.stuck(job_id)
        for _ in range(2):
            with self.assertLogs("uvicorn.error", "ERROR"), self.assertRaises(NotDeleted):
                self.store.delete(job_id, "alice")
        self.assertIsNone(self.store.get(job_id, "alice"))
        self.assertEqual((self.store.pages(job_id), self.store.active()), ([], 0))
        self.assertFalse(self.store.delete(job_id, "bob"))
        self.assertTrue(self.create(key="k", fingerprint="other")[1])  # its key is free again
        folder.chmod(0o700)
        self.assertTrue(self.store.delete(job_id, "alice"))
        self.assertFalse(folder.exists())
        self.assertFalse(self.store.delete(job_id, "alice"))

    def test_the_sweep_tries_again_and_goes_on_with_the_others(self):
        first, second = self.create()[0]["id"], self.create()[0]["id"]
        folder = self.stuck(first)
        self.clock.now += 101
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.store.expire()
        self.assertTrue(folder.exists())
        self.assertFalse(self.store.source(second).parent.exists())
        folder.chmod(0o700)
        self.store.expire()
        self.assertFalse(folder.exists())
        self.assertEqual(self.store.expire(), [])

    def test_the_file_of_a_finished_job_is_tried_again_and_its_result_stays(self):
        self.create()
        job_id = self.split(1)
        self.claimed("dual")
        folder = self.stuck(job_id)
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.store.page_done(job_id, 1, {"text": "one"})
        self.assertEqual(self.got(job_id, "alice")["status"], "completed")
        folder.chmod(0o700)
        waiting = self.create()[0]["id"]
        self.store.expire()
        self.assertFalse(folder.exists())
        self.assertEqual(len(self.store.pages(job_id)), 1)
        self.assertTrue(self.store.source(waiting).exists())  # a job that still needs its file keeps it

    def test_half_an_upload_does_not_stop_the_start_and_is_tried_again(self):
        incoming = self.store.incoming
        self.addCleanup(incoming.chmod, 0o700)
        left = incoming / "left"
        left.write_bytes(b"half")
        incoming.chmod(0o500)
        with self.assertLogs("uvicorn.error", "ERROR"):
            self.store.recover()
        self.assertTrue(left.exists())
        incoming.chmod(0o700)
        arriving = incoming / "arriving"
        arriving.write_bytes(b"so far")
        self.store.expire()
        self.assertFalse(left.exists())
        self.assertTrue(arriving.exists())  # an upload on its way is not a stray


class Reader:
    """Stands in for the worker pools. `failures` maps a page to the errors it raises first; 0 is the counting."""

    def __init__(self, pages=3, failures=None, block: asyncio.Event | None = None):
        self.pages, self.failures, self.block = pages, failures or {}, block
        self.read, self.started = [], asyncio.Event()

    async def count_pages(self, job):
        if self.failures.get(0):
            raise self.failures[0].pop(0)
        return self.pages

    async def read_page(self, job, number):
        self.started.set()
        if self.block:
            await self.block.wait()
        if self.failures.get(number):
            raise self.failures[number].pop(0)
        self.read.append(number)
        return {"text": f"page {number}", "lines": [], "review": 0}


class Scheduling(Stored, unittest.IsolatedAsyncioTestCase):
    def scheduler(self, reader, max_pages=10, runners=2):
        return Scheduler(self.store, reader, {"fast": 1, "dual": runners}, max_pages=max_pages, backoff=0)

    async def finished(self, scheduler, job_id):
        async def wait():
            while True:
                changed = scheduler.changed(job_id)
                job = self.got(job_id, "alice")
                if job["status"] in ("completed", "failed"):
                    return job
                await changed.wait()

        return await asyncio.wait_for(wait(), 10)

    async def run_one(self, reader, **options):
        job, _ = self.create()
        scheduler = self.scheduler(reader, **options)
        await scheduler.start()
        try:
            return await self.finished(scheduler, job["id"])
        finally:
            await scheduler.stop()

    async def test_reads_every_page(self):
        reader = Reader()
        job = await self.run_one(reader)
        self.assertEqual((job["status"], sorted(reader.read)), ("completed", [1, 2, 3]))

    async def test_a_transient_error_is_retried(self):
        reader = Reader(failures={2: [RuntimeError("worker died")]})
        job = await self.run_one(reader)
        self.assertEqual((job["status"], sorted(reader.read)), ("completed", [1, 2, 3]))

    async def test_a_bad_page_is_not_retried_and_the_others_still_finish(self):
        reader = Reader(failures={2: [Rejected(400, "cannot render page 2")]})
        job = await self.run_one(reader)
        states = self.store.page_states(job["id"])
        self.assertEqual(job["status"], "failed")
        self.assertEqual([p["status"] for p in states], ["completed", "failed", "completed"])
        self.assertEqual(states[1]["error"], "cannot render page 2")

    async def test_a_page_that_takes_its_worker_down_is_tried_once_more(self):
        for crashes, expected in ((1, "completed"), (2, "failed")):
            job = await self.run_one(Reader(failures={2: [WorkerFailed("timed out")] * crashes}), runners=1)
            pages = self.store.pages(job["id"])
            self.assertEqual([p["status"] for p in pages], ["completed", expected, "completed"])
            self.assertEqual(pages[1]["attempts"], 2)

    async def test_a_document_whose_pages_keep_taking_workers_down_is_given_up(self):
        crash = {number: [WorkerFailed("exited")] * 3 for number in range(2, 11)}
        job = await self.run_one(Reader(pages=10, failures=crash), runners=1)
        pages = self.store.pages(job["id"])
        self.assertEqual((job["status"], job["error"]), ("failed", "9 page(s) failed"))
        self.assertEqual([p["attempts"] for p in pages], [1, 2, 2] + [0] * 7)
        self.assertEqual((pages[0]["status"], pages[9]["status"]), ("completed", "failed"))
        self.assertIn("other pages of this file", self.store.page_states(job["id"])[9]["error"])

    async def test_giving_up_stops_the_pages_being_read(self):
        class Stuck(Reader):
            async def read_page(self, job, number):
                if number == 1:
                    await asyncio.Event().wait()
                raise WorkerFailed("exited")

        job = await self.run_one(Stuck(pages=5))
        self.assertEqual({p["status"] for p in self.store.page_states(job["id"])}, {"failed"})

    async def test_a_page_that_is_read_in_between_keeps_the_document_going(self):
        crash = {number: [WorkerFailed("exited")] * 2 for number in (1, 3, 5)}
        job = await self.run_one(Reader(pages=6, failures=crash), runners=1)
        self.assertEqual([p["status"] for p in self.store.page_states(job["id"])], ["failed", "completed"] * 3)

    async def test_a_file_that_could_not_be_counted_is_tried_again(self):
        for error, times, status, splits in ((JobFailed("KeyError"), 2, "completed", 3),
                                             (WorkerFailed("exited"), 1, "completed", 2),
                                             (WorkerFailed("exited"), 2, "failed", 2)):
            job = await self.run_one(Reader(failures={0: [error] * times}))
            self.assertEqual((job["status"], job["splits"]), (status, splits), (error, times))

    async def test_too_many_pages(self):
        job = await self.run_one(Reader(pages=11))
        self.assertEqual(job["status"], "failed")
        self.assertIn("11 pages", job["error"])

    async def test_stop_hands_work_back_and_a_new_scheduler_finishes_it(self):
        job, _ = self.create()
        reader = Reader(pages=2, block=asyncio.Event())
        scheduler = self.scheduler(reader)
        await scheduler.start()
        await asyncio.wait_for(reader.started.wait(), 10)
        await scheduler.stop()
        self.assertEqual({p["status"] for p in self.store.page_states(job["id"])}, {"pending"})
        self.assertEqual({p["attempts"] for p in self.store.pages(job["id"])}, {0})
        second = self.scheduler(Reader(pages=2))
        await second.start()
        try:
            self.assertEqual((await self.finished(second, job["id"]))["status"], "completed")
        finally:
            await second.stop()

    async def test_cancel_stops_the_work_and_keeps_the_runners(self):
        first, _ = self.create()
        reader = Reader(pages=2, block=asyncio.Event())
        scheduler = self.scheduler(reader)
        await scheduler.start()
        try:
            await asyncio.wait_for(reader.started.wait(), 10)
            scheduler.cancel(first["id"])
            self.store.delete(first["id"], "alice")
            assert reader.block is not None  # this test made it blocking
            reader.block.set()
            second, _ = self.create()
            scheduler.wake()
            self.assertEqual((await self.finished(scheduler, second["id"]))["status"], "completed")
        finally:
            await scheduler.stop()


class Formats(unittest.TestCase):
    JOB = {"id": "doc_1", "status": "failed", "model": "hybrid-ocr", "task": "text", "filename": "a.pdf",
           "bytes": 5, "pages": 2, "error": "1 page(s) failed", "created": 1.5, "updated": 2.5, "expires": 3.5}
    PAGES = [
        {"number": 1, "status": "completed", "review": 1, "error": None, "result": json.dumps({
            "text": "# 1\n2. 重量⟦3|8⟧0", "review": 1, "lines": [
                {"status": "agreed", "marked": "# 1", "bbox": [0, 0, 1, 1]},
                {"status": "review", "marked": "2. 重量⟦3|8⟧0", "bbox": [0, 2, 1, 3]}]})},
        {"number": 2, "status": "failed", "review": 0, "error": "cannot render page 2", "result": None},
    ]

    def test_json_lists_what_needs_a_person(self):
        out = as_json(self.JOB, self.PAGES)
        self.assertEqual(out["review"], [{"page": 1, "line": 2, "text": "2. 重量⟦3|8⟧0", "bbox": [0, 2, 1, 3]}])
        self.assertEqual(out["pages"][1], {"page": 2, "status": "failed", "error": "cannot render page 2"})

    def test_text_separates_pages_with_a_form_feed(self):
        self.assertEqual(as_text(self.PAGES), "# 1\n2. 重量⟦3|8⟧0\f")

    def test_markdown_keeps_recognised_text_literal(self):
        out = as_markdown(self.JOB, self.PAGES)
        self.assertIn("\\# 1  \n2\\. 重量⟦3|8⟧0", out)
        self.assertIn("本頁有 1 處待覆核", out)
        self.assertIn("本頁未完成：cannot render page 2", out)

    def test_marks_of_the_full_model_need_a_person(self):
        result = {"text": "# 王小⟦姐|明⟧\n好\n金額⟦30|?⟧元與⟦1|7⟧", "stop": "eos"}
        self.assertEqual([(p["line"], p["bbox"]) for p in to_check(result)], [(1, None), (3, None), (3, None)])
        self.assertEqual(to_check({"text": "好", "stop": "length"})[0]["line"], 0)
        self.assertEqual(to_check({"text": "好", "stop": "eos"}), [])

    def test_an_engine_field_cannot_change_the_page_state(self):
        pages = [{"number": 1, "status": "completed", "review": 0, "error": None,
                  "result": json.dumps({"text": "好", "status": "invalid", "page": 9})}]
        page = as_json(self.JOB, pages)["pages"][0]
        self.assertEqual((page["page"], page["status"]), (1, "completed"))

    def test_summary_counts(self):
        out = document(self.JOB, self.PAGES)
        self.assertEqual(out["pages"], {"total": 2, "completed": 1, "failed": 1})
        self.assertEqual((out["review_lines"], out["expires_at"]), (1, 3))


class Background(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_a_free_process_and_leaves_the_queue_to_callers(self):
        lane = Lane(slots=1, queue=2)
        order = []

        async def batch(name, release):
            async with lane.background():
                order.append(name)
                await release.wait()

        first, second = asyncio.Event(), asyncio.Event()
        with lane.admit():  # a caller occupies the only process
            tasks = [asyncio.create_task(batch("a", first)), asyncio.create_task(batch("b", second))]
            await asyncio.sleep(0.01)
            self.assertEqual(order, ["a"])  # one may queue, so that background work is never starved
            with lane.admit():  # and a caller still gets in
                self.assertEqual(lane.pending, 3)
                with self.assertRaises(Overloaded):
                    with lane.admit():
                        pass
        first.set()
        second.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 5)
        self.assertEqual(order, ["a", "b"])
        self.assertEqual((lane.pending, lane.patient, lane.rejected), (0, 0, 1))

    async def test_is_never_rejected_by_a_full_lane(self):
        lane = Lane(slots=1, queue=0)
        with lane.admit():
            waiting = asyncio.create_task(lane.background().__aenter__())
            await asyncio.sleep(0.01)
            self.assertFalse(waiting.done())
        await asyncio.wait_for(waiting, 5)
        self.assertEqual((lane.pending, lane.rejected), (1, 0))


if __name__ == "__main__":
    unittest.main()
