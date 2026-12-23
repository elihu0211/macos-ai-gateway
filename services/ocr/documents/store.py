"""Jobs and their pages in SQLite, so that work survives a restart. Standard library only.

One process owns the database. Every lookup made on behalf of a caller takes the owner, so one caller
can never reach another caller's job. Uploaded files are removed as soon as a job ends; the results
stay until the job expires. A file the disk refuses to delete is reported, and tried again at every sweep.
Once a job is gone, what was done to it stays as a deletion record (records.py), for a time of its own.
"""
from __future__ import annotations

import json
import logging
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from documents.records import statement

QUEUED, PROCESSING, COMPLETED, FAILED = "queued", "processing", "completed", "failed"
PENDING = "pending"
ACTIVE = (QUEUED, PROCESSING)
MAX_ATTEMPTS = 3

log = logging.getLogger("uvicorn.error")

SCHEMA = """
pragma journal_mode = wal;
pragma synchronous = full;
pragma foreign_keys = on;
pragma secure_delete = on;
create table if not exists jobs (
  id text primary key, owner text not null, status text not null, lane text not null,
  model text not null, task text not null, dpi integer not null,
  filename text not null, media_type text not null, bytes integer not null, fingerprint text not null,
  pages integer, splits integer not null default 0, error text, idempotency_key text,
  created real not null, updated real not null, expires real not null,
  sha256 text, file_deleted real, results_deleted real, delete_reason text, page_selection text,
  unique (owner, idempotency_key)
);
create table if not exists pages (
  job_id text not null references jobs (id) on delete cascade, number integer not null,
  status text not null, attempts integer not null default 0, review integer not null default 0,
  result text, error text, updated real not null,
  primary key (job_id, number)
);
create index if not exists pages_by_status on pages (status, job_id);
create table if not exists deletions (
  job_id text primary key, owner text not null, deleted real not null, statement text not null
);
"""
# columns a database made by an earlier version lacks; an earlier version ignores them, so it can be gone back to
ADDED = {"sha256": "text", "file_deleted": "real", "results_deleted": "real", "delete_reason": "text",
         "page_selection": "text"}


class IdempotencyConflict(Exception):
    """The same Idempotency-Key came with a different request."""


class NotDeleted(Exception):
    """The uploaded file is still on the disk. The sweep tries again, and so does another delete."""


class Store:
    def __init__(self, folder: Path, ttl: float, clock: Callable[[], float] = time.time,
                 record_ttl: float = float("inf")):
        self.folder, self.ttl, self.clock = Path(folder), ttl, clock
        self.record_ttl = record_ttl
        self.files, self.incoming = self.folder / "files", self.folder / "incoming"
        for path in (self.folder, self.files, self.incoming):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o700)
        self.leftovers: list[Path] = []  # half uploads of an earlier run
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.folder / "documents.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {row["name"] for row in self.db.execute("pragma table_info(jobs)")}
        for name, kind in ADDED.items():
            if name not in columns:
                self.db.execute(f"alter table jobs add column {name} {kind}")

    def close(self) -> None:
        self.db.close()

    def source(self, job_id: str) -> Path:
        return self.files / job_id / "source"

    def _all(self, sql: str, *values) -> list[dict]:
        with self.lock:
            return [dict(row) for row in self.db.execute(sql, values)]

    def _one(self, sql: str, *values) -> dict | None:
        rows = self._all(sql, *values)
        return rows[0] if rows else None

    def _total(self, sql: str, *values) -> dict:
        """The one row of a query that always gives one, such as an aggregate."""
        row = self._one(sql, *values)
        if row is None:
            raise RuntimeError("an aggregate query gave no row")
        return row

    # what callers see

    def get(self, job_id: str, owner: str) -> dict | None:
        return self._one("select * from jobs where id = ? and owner = ? and expires > ?", job_id, owner, self.clock())

    def pages(self, job_id: str) -> list[dict]:
        return self._all("select * from pages where job_id = ? order by number", job_id)

    def page_states(self, job_id: str) -> list[dict]:
        """pages() without the results, for the frequent questions about progress."""
        return self._all("select number, status, review, error from pages where job_id = ? order by number", job_id)

    def active(self, owner: str | None = None) -> int:
        """Jobs not finished yet, of one owner or of everybody."""
        sql = "select count(*) as n from jobs where status in ('queued', 'processing') and expires > ?"
        if owner is None:
            return self._total(sql, self.clock())["n"]
        return self._total(sql + " and owner = ?", self.clock(), owner)["n"]

    def record(self, job_id: str, owner: str) -> str | None:
        """The statement about a document of this owner that is gone."""
        row = self._one("select statement from deletions where job_id = ? and owner = ?", job_id, owner)
        return row["statement"] if row else None

    def pending_deletion(self, job_id: str, owner: str) -> bool:
        """The owner has this job and there is no record of it yet: it is alive, or its file is still there."""
        return self._one("select id from jobs where id = ? and owner = ?", job_id, owner) is not None

    def replay(self, owner: str, key: str, fingerprint: str) -> dict | None:
        """The job an earlier request with this Idempotency-Key created."""
        job = self._one("select * from jobs where owner = ? and idempotency_key = ? and expires > ?",
                        owner, key, self.clock())
        if job and job["fingerprint"] != fingerprint:
            raise IdempotencyConflict
        return job

    def create(self, owner: str, upload: Path, *, lane: str, model: str, task: str, dpi: int, filename: str,
               media_type: str, size: int, sha256: str, fingerprint: str,
               idempotency_key: str | None, page_selection: str | None = None) -> tuple[dict, bool]:
        """Takes over the uploaded file. Returns (job, created); created is False for a replay."""
        with self.lock:
            if idempotency_key:
                existing = self.replay(owner, idempotency_key, fingerprint)
                if existing:
                    upload.unlink(missing_ok=True)
                    return existing, False
                # an expired job may still hold the key until the next sweep
                for row in self._all("select id from jobs where owner = ? and idempotency_key = ?",
                                     owner, idempotency_key):
                    self._remove(row["id"], "expired")
            job_id = "doc_" + secrets.token_hex(12)
            target = self.source(job_id)
            target.parent.mkdir(mode=0o700)
            upload.replace(target)
            now = self.clock()
            with self.db:
                self.db.execute(
                    "insert into jobs (id, owner, status, lane, model, task, dpi, filename, media_type, bytes,"
                    " sha256, fingerprint, idempotency_key, created, updated, expires, page_selection)"
                    " values (?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, owner, lane, model, task, dpi, filename, media_type, size, sha256, fingerprint,
                     idempotency_key, now, now, now + self.ttl, page_selection))
            created = self.get(job_id, owner)
            if created is None:
                raise RuntimeError("the job that was just inserted is gone")
            return created, True

    def delete(self, job_id: str, owner: str) -> bool:
        """False when the caller has no such job. NotDeleted when its file could not be removed."""
        with self.lock:
            # not get(): a job whose file could not be deleted has expired, and is found here to try again
            if not self._one("select id from jobs where id = ? and owner = ?", job_id, owner):
                return False
            if not self._remove(job_id, "requested"):
                raise NotDeleted
            return True

    def _remove(self, job_id: str, reason: str) -> bool:
        """Results first, then the file, and the row only once the file is gone: it is what expire() finds.
        The record takes the row's place. Its reason is the one of the first attempt."""
        with self.lock:
            with self.db:
                self.db.execute("delete from pages where job_id = ?", (job_id,))
                self.db.execute("update jobs set expires = 0, idempotency_key = null,"
                                " results_deleted = coalesce(results_deleted, ?),"
                                " delete_reason = coalesce(delete_reason, ?) where id = ?",
                                (self.clock(), reason, job_id))
            with self.db:
                gone = self._discard(job_id)
                if gone:
                    job = self._one("select * from jobs where id = ?", job_id)
                    if job:
                        now = self.clock()
                        self.db.execute("insert into deletions (job_id, owner, deleted, statement) values (?, ?, ?, ?)",
                                        (job_id, job["owner"], now, statement(job, now)))
                        self.db.execute("delete from jobs where id = ?", (job_id,))
            # the write-ahead log still holds the deleted rows until it is truncated
            self.db.execute("pragma wal_checkpoint(truncate)")
        return gone

    def _discard(self, job_id: str) -> bool:
        """Delete the uploaded file and note when it was gone; False when the disk refuses. The caller commits."""
        try:
            shutil.rmtree(self.files / job_id)
        except FileNotFoundError:
            pass
        except OSError as error:
            log.error("the file of document %s could not be deleted: %s", job_id, error.strerror)
            return False
        self.db.execute("update jobs set file_deleted = coalesce(file_deleted, ?) where id = ?",
                        (self.clock(), job_id))
        return True

    def _discard_unneeded(self) -> None:
        """Files of no unfinished job: strays of a crash, and what could not be deleted when its job ended."""
        with self.lock, self.db:
            needed = {row["id"] for row in self._all("select id from jobs where status in ('queued', 'processing')")}
            for folder in self.files.iterdir():
                if folder.is_dir() and folder.name not in needed:
                    self._discard(folder.name)

    def _discard_leftovers(self) -> None:
        """By name, not all of incoming/: an upload may be arriving there now."""
        kept = []
        for path in self.leftovers:
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                log.error("half an upload, %s, could not be deleted: %s", path.name, error.strerror)
                kept.append(path)
        self.leftovers = kept

    # what the scheduler does

    def claim(self, lane: str) -> tuple[str, dict, int | None] | None:
        """The next unit of work for one lane: ("split", job, None) or ("page", job, number).

        Pages of the owner with the fewest pages in progress go first, so one long document
        does not hold up everybody else.
        """
        with self.lock, self.db:
            now = self.clock()
            if lane == "fast":
                job = self._one("select * from jobs where status = 'queued' and expires > ? order by created, rowid limit 1",
                                now)
                if job:
                    self.db.execute("update jobs set status = 'processing', splits = splits + 1, updated = ?"
                                    " where id = ?", (now, job["id"]))
                    job.update(status=PROCESSING, splits=job["splits"] + 1)
                    return "split", job, None
            row = self._one(
                "select p.number, j.* from pages p join jobs j on j.id = p.job_id"
                " where p.status = 'pending' and j.status = 'processing' and j.lane = ? and j.expires > ?"
                " order by (select count(*) from pages q join jobs k on k.id = q.job_id"
                "           where q.status = 'processing' and k.owner = j.owner), j.created, j.rowid, p.number limit 1",
                lane, now)
            if not row:
                return None
            number = row.pop("number")
            self.db.execute("update pages set status = 'processing', attempts = attempts + 1, updated = ?"
                            " where job_id = ? and number = ?", (now, row["id"], number))
            return "page", row, number

    def set_pages(self, job_id: str, pages: int | Sequence[int]) -> None:
        """`pages`: how many, from 1, or the numbers of those the caller chose."""
        numbers = range(1, pages + 1) if isinstance(pages, int) else pages
        with self.lock, self.db:
            if not self._one("select id from jobs where id = ?", job_id):
                return
            now = self.clock()
            self.db.executemany("insert or ignore into pages (job_id, number, status, updated) values (?, ?, 'pending', ?)",
                                [(job_id, number, now) for number in numbers])
            self.db.execute("update jobs set pages = ?, updated = ? where id = ?", (len(numbers), now, job_id))

    def page_done(self, job_id: str, number: int, result: dict) -> None:
        with self.lock, self.db:
            self.db.execute(
                "update pages set status = 'completed', result = ?, review = ?, error = null, updated = ?"
                " where job_id = ? and number = ?",
                (json.dumps(result, ensure_ascii=False), int(result.get("review", 0)), self.clock(), job_id, number))
            self._settle(job_id)

    def page_failed(self, job_id: str, number: int, error: str, retry: bool) -> bool:
        """True when the page goes back into the queue."""
        with self.lock, self.db:
            page = self._one("select attempts from pages where job_id = ? and number = ?", job_id, number)
            if not page:
                return False
            again = retry and page["attempts"] < MAX_ATTEMPTS
            self.db.execute("update pages set status = ?, error = ?, updated = ? where job_id = ? and number = ?",
                            (PENDING if again else FAILED, None if again else error, self.clock(), job_id, number))
            if not again:
                self._settle(job_id)
            return again

    def give_up(self, job_id: str, error: str) -> None:
        """Fail the pages that are left. The ones already read keep their results."""
        with self.lock, self.db:
            left = self.db.execute("update pages set status = ?, error = ?, updated = ?"
                                   " where job_id = ? and status in (?, ?)",
                                   (FAILED, error, self.clock(), job_id, PENDING, PROCESSING))
            if left.rowcount:
                self._settle(job_id)

    def split_failed(self, job_id: str, error: str, retry: bool) -> None:
        """The file could not be opened or its pages counted."""
        with self.lock, self.db:
            job = self._one("select splits from jobs where id = ?", job_id)
            if not job:
                return
            if retry and job["splits"] < MAX_ATTEMPTS:
                self.db.execute("update jobs set status = 'queued', updated = ? where id = ?", (self.clock(), job_id))
            else:
                self._finish(job_id, FAILED, error)

    def release(self, job_id: str, number: int | None) -> None:
        """Hand back work interrupted by a shutdown; the interruption does not count as an attempt."""
        with self.lock, self.db:
            if number is None:
                self.db.execute("update jobs set status = 'queued', splits = splits - 1"
                                " where id = ? and pages is null", (job_id,))
            else:
                self.db.execute("update pages set status = 'pending', attempts = attempts - 1"
                                " where job_id = ? and number = ? and status = 'processing'", (job_id, number))

    def _settle(self, job_id: str) -> None:
        counts = self._total(
            "select sum(status in ('pending', 'processing')) as open, sum(status = 'failed') as failed"
            " from pages where job_id = ?", job_id)
        if counts["open"] == 0:
            failed = counts["failed"]
            self._finish(job_id, FAILED if failed else COMPLETED, f"{failed} page(s) failed" if failed else None)
        else:
            self.db.execute("update jobs set updated = ? where id = ?", (self.clock(), job_id))

    def _finish(self, job_id: str, status: str, error: str | None) -> None:
        now = self.clock()
        self.db.execute("update jobs set status = ?, error = ?, updated = ?, expires = ? where id = ?",
                        (status, error, now, now + self.ttl, job_id))
        self._discard(job_id)

    def recover(self) -> None:
        """After a restart: whatever was in progress is waiting again, and stray files are removed. One that cannot
        be deleted does not keep the service from starting."""
        with self.lock, self.db:
            self.db.execute("update pages set status = 'pending' where status = 'processing'")
            self.db.execute("update jobs set status = 'queued' where status = 'processing' and pages is null")
        self._discard_unneeded()
        self.leftovers = list(self.incoming.iterdir())
        self._discard_leftovers()

    def expire(self) -> list[str]:
        expired = [row["id"] for row in self._all("select id from jobs where expires <= ?", self.clock())]
        for job_id in expired:
            self._remove(job_id, "expired")
        with self.lock, self.db:
            self.db.execute("delete from deletions where deleted < ?", (self.clock() - self.record_ttl,))
        self._discard_unneeded()
        self._discard_leftovers()
        return expired
