"""Deletion records: what the service can state about a document it no longer holds, and the signature on it.

The statement is signed with an Ed25519 key of this server, through ssh-keygen as release tags are, so that
whoever received it can check it offline with the public key. It is the server's own statement: it is not
evidence that no other copy exists, which the record says itself. Standard library only.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

NAMESPACE = "deletion-record"  # a signature made for one purpose does not count for another
NOT_COVERED = ("backups and snapshots", "swap", "copies made outside this service", "physical blocks of the disk")


class SigningError(Exception):
    """No signature could be made: the key is missing or unreadable, or ssh-keygen failed."""


def statement(job: dict, gone: float) -> str:
    """The signed text, from the row of a job whose file is gone. Neither the file's name nor the owner is in it,
    and it is ASCII, so that any tool hands the signed bytes on unchanged."""
    return json.dumps({
        "object": "document.deletion_record", "version": 1, "id": job["id"], "sha256": job["sha256"],
        "bytes": job["bytes"], "reason": job["delete_reason"], "created_at": int(job["created"]),
        "file_deleted_at": int(job["file_deleted"] or gone), "results_deleted_at": int(job["results_deleted"]),
        "covers": "the documents service's own copy of the uploaded file and of its results",
        "not_covered": list(NOT_COVERED),
    }, sort_keys=True, separators=(",", ":"))


class Signer:
    def __init__(self, key: Path):
        self.key, self.key_id = Path(key), ""

    def _keygen(self, *arguments: str, text: str | None = None) -> str:
        try:
            # never the service's own stdin: with nothing to sign it gets an empty one, and cannot wait for an answer
            done = subprocess.run(["ssh-keygen", *arguments], input=text or "", capture_output=True, text=True,
                                  timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SigningError(f"ssh-keygen could not run: {error}") from None
        if done.returncode:
            raise SigningError(done.stderr.strip() or f"ssh-keygen ended with status {done.returncode}")
        return done.stdout

    def prepare(self) -> None:
        """Make the key on first use. It stays: the public half is what earlier records are checked with."""
        if not self.key.exists():
            self._keygen("-q", "-t", "ed25519", "-N", "", "-C", "document-deletion-records", "-f", str(self.key))
        self.key_id = self._keygen("-l", "-f", f"{self.key}.pub").split()[1]

    def sign(self, text: str) -> str:
        return self._keygen("-q", "-Y", "sign", "-f", str(self.key), "-n", NAMESPACE, text=text)
