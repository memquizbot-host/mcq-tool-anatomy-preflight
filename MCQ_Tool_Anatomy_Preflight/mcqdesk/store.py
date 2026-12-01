from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from uuid import uuid4

from .domain import Reason, Source, Status, digest, encode, file_hash

MIGRATIONS = (
    """
    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE revisions (
        revision INTEGER PRIMARY KEY, parent INTEGER REFERENCES revisions,
        why TEXT NOT NULL, created REAL NOT NULL
    );
    CREATE TABLE sources (
        digest TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL, kind TEXT NOT NULL,
        path TEXT NOT NULL, PRIMARY KEY (digest, name, kind)
    );
    CREATE TABLE documents (
        revision INTEGER NOT NULL REFERENCES revisions, ordinal INTEGER NOT NULL,
        digest TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL,
        PRIMARY KEY (revision, ordinal),
        FOREIGN KEY (digest, name, kind) REFERENCES sources
    );
    CREATE TABLE blobs (digest TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE artifacts (
        revision INTEGER NOT NULL REFERENCES revisions, name TEXT NOT NULL,
        digest TEXT NOT NULL REFERENCES blobs, PRIMARY KEY (revision, name)
    );
    """,
    """
    CREATE TABLE jobs (
        revision INTEGER NOT NULL REFERENCES revisions, item TEXT NOT NULL, ordinal INTEGER NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('queued','leased','done','pending')),
        attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, expiry REAL, result TEXT,
        PRIMARY KEY (revision, item)
    );
    CREATE INDEX queue_order ON jobs (revision, state, ordinal);
    CREATE TABLE cache (kind TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY (kind, key));
    """,
    """
    CREATE TABLE worker_lock (
        id INTEGER PRIMARY KEY CHECK(id=1), token TEXT NOT NULL, revision INTEGER NOT NULL REFERENCES revisions,
        expires REAL NOT NULL
    );
    """,
)
WRITE_ONCE_KINDS = {"book", "bank"}


class RevisionChanged(RuntimeError):
    pass


@dataclass(frozen=True)
class Lease:
    revision: int
    item: str
    token: str
    attempt: int


@dataclass(frozen=True)
class Snapshot:
    project_id: str
    revision: int
    documents: tuple[Source, ...]
    artifacts: dict
    outcomes: dict


class Project:
    """One SQLite project directory. Transactions are short and opened per operation."""

    def __init__(self, root: Path, *, create=False):
        self.root = Path(root).resolve()
        self.db = self.root / "project.sqlite3"
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        elif not self.db.is_file():
            raise FileNotFoundError(f"No project at {self.root}. Open the folder that contains project.sqlite3.")
        self._migrate()

    @contextmanager
    def _connection(self, *, write=False, exclusive=False):
        db = sqlite3.connect(self.db, timeout=20, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN EXCLUSIVE" if exclusive else "BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _migrate(self):
        db = sqlite3.connect(self.db, timeout=20)
        try:
            db.execute("PRAGMA journal_mode=WAL")
        finally:
            db.close()
        with self._connection(exclusive=True) as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise RuntimeError("This project requires a newer version of Book-grounded MCQ Desktop.")
            for index in range(version, len(MIGRATIONS)):
                for statement in MIGRATIONS[index].split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version={index + 1}")
            conn.execute("INSERT OR IGNORE INTO revisions VALUES (1,NULL,?,?)", ("Created project", time.time()))
            conn.execute("INSERT OR IGNORE INTO metadata VALUES ('project_id',?)", (str(uuid4()),))
            conn.execute("INSERT OR IGNORE INTO metadata VALUES ('revision','1')")

    @staticmethod
    def _revision(conn):
        return int(conn.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])

    @classmethod
    def _check(cls, conn, revision):
        if cls._revision(conn) != revision:
            raise RevisionChanged("The project changed. Reload the current revision and retry.")

    @property
    def revision(self):
        with self._connection() as conn:
            return self._revision(conn)

    def register_source(self, path: Path, kind: str) -> Source:
        if kind not in WRITE_ONCE_KINDS:
            raise ValueError("Unknown source kind.")
        path = Path(path).resolve(strict=True)
        if not path.is_file():
            raise ValueError("Choose a regular input file.")
        if kind == "bank":
            with path.open("rb") as stream:
                checksum = sha256()
                size = 0
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    checksum.update(block)
                    size += len(block)
            return Source(checksum.hexdigest(), path.name, size, kind, "")
        directory = self.root / "sources"
        directory.mkdir(exist_ok=True)
        checksum = sha256()
        size = 0
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
            temporary = Path(output.name)
            try:
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        checksum.update(block)
                        output.write(block)
                        size += len(block)
                output.flush()
                os.fsync(output.fileno())
            except BaseException:
                output.close()
                temporary.unlink(missing_ok=True)
                raise
        checksum = checksum.hexdigest()
        relative = Path("sources") / f"{checksum}.pdf"
        final = self.root / relative
        try:
            if not final.is_file() or file_hash(final) != checksum:
                temporary.replace(final)
        finally:
            temporary.unlink(missing_ok=True)
        return Source(checksum, path.name, size, kind, relative.as_posix())

    def book_path(self, source: Source, *, verify=True) -> Path:
        if source.kind != "book" or not re.fullmatch(r"[0-9a-f]{64}", source.sha256):
            raise ValueError("A valid book source is required.")
        path = self.root / "sources" / f"{source.sha256}.pdf"
        if verify and (not path.is_file() or file_hash(path) != source.sha256):
            raise ValueError("The stored PDF does not match the project's book digest. Reimport the original book.")
        return path

    def revise(self, expected: int, why: str, *, documents=None, artifacts=None, items=None, reset=(), replace=None, requeue=None):
        """Advance the project and copy only unaffected results into the new revision."""
        artifacts = artifacts or {}
        replace = replace or {}
        requeue = requeue or {}
        with self._connection(write=True) as conn:
            self._check(conn, expected)
            revision = expected + 1
            conn.execute("INSERT INTO revisions VALUES (?,?,?,?)", (revision, expected, why, time.time()))
            if documents is None:
                conn.execute("INSERT INTO documents SELECT ?,ordinal,digest,name,kind FROM documents WHERE revision=?",
                             (revision, expected))
            else:
                documents = tuple(documents)
                if not documents or documents[0].kind != "book" or any(d.kind != "bank" for d in documents[1:]):
                    raise ValueError("The book must precede the ordered question files.")
                for ordinal, source in enumerate(documents):
                    conn.execute("INSERT OR IGNORE INTO sources VALUES (?,?,?,?,?)",
                                 (source.sha256, source.name, source.size, source.kind, source.path))
                    conn.execute("INSERT INTO documents VALUES (?,?,?,?,?)",
                                 (revision, ordinal, source.sha256, source.name, source.kind))
            conn.execute("INSERT INTO artifacts SELECT ?,name,digest FROM artifacts WHERE revision=?",
                         (revision, expected))
            for name, value in artifacts.items():
                if value is None:
                    conn.execute("DELETE FROM artifacts WHERE revision=? AND name=?", (revision, name))
                    continue
                key = digest(value)
                conn.execute("INSERT OR IGNORE INTO blobs VALUES (?,?)", (key, encode(value)))
                conn.execute("INSERT OR REPLACE INTO artifacts VALUES (?,?,?)", (revision, name, key))
            conn.execute(
                """INSERT INTO jobs (revision,item,ordinal,state,attempts,result)
                SELECT ?, item, ordinal, CASE WHEN state='leased' THEN 'queued' ELSE state END,
                       CASE WHEN state='leased' THEN 0 ELSE attempts END, result
                FROM jobs WHERE revision=?""",
                (revision, expected),
            )
            if items is not None:
                item_ordinals = dict(items)
                existing = {row["item"] for row in conn.execute("SELECT item FROM jobs WHERE revision=?", (revision,))}
                conn.executemany("DELETE FROM jobs WHERE revision=? AND item=?",
                                 ((revision, item) for item in existing - item_ordinals.keys()))
                conn.executemany(
                    """INSERT INTO jobs (revision,item,ordinal,state) VALUES (?,?,?,'queued')
                    ON CONFLICT(revision,item) DO UPDATE SET ordinal=excluded.ordinal""",
                    ((revision, item, ordinal) for item, ordinal in item_ordinals.items()),
                )
            conn.executemany(
                "UPDATE jobs SET state='queued',attempts=0,result=NULL WHERE revision=? AND item=?",
                ((revision, item) for item in reset),
            )
            for item, outcome in replace.items():
                cursor = conn.execute("UPDATE jobs SET state='done', result=? WHERE revision=? AND item=?",
                                      (encode(outcome), revision, item))
                if cursor.rowcount != 1:
                    raise ValueError("Cannot replace a result for an unknown question.")
            for item, outcome in requeue.items():
                if conn.execute("UPDATE jobs SET state='queued',attempts=0,result=? WHERE revision=? AND item=?",
                                (encode(outcome), revision, item)).rowcount != 1:
                    raise ValueError("Cannot requeue an unknown question.")
            conn.execute("UPDATE metadata SET value=? WHERE key='revision'", (str(revision),))
            return revision

    def claim(self, revision: int, *, lease_seconds=180, maximum_attempts=3, now=None) -> Lease | None:
        now = time.time() if now is None else now
        with self._connection(write=True) as conn:
            self._check(conn, revision)
            conn.execute(
                """UPDATE jobs SET state='pending',lease=NULL,expiry=NULL,result=COALESCE(result,?)
                WHERE revision=? AND state='leased' AND expiry<=? AND attempts>=?""",
                (encode({"status": Status.PENDING, "reasons": [Reason.WORKER_ERROR]}), revision, now, maximum_attempts),
            )
            row = conn.execute(
                """SELECT item,attempts FROM jobs WHERE revision=? AND attempts<?
                AND (state='queued' OR (state='leased' AND expiry<=?)) ORDER BY ordinal,item LIMIT 1""",
                (revision, maximum_attempts, now),
            ).fetchone()
            if row is None:
                return None
            lease = Lease(revision, row["item"], uuid4().hex, row["attempts"] + 1)
            conn.execute(
                "UPDATE jobs SET state='leased',lease=?,expiry=?,attempts=? WHERE revision=? AND item=?",
                (lease.token, now + lease_seconds, lease.attempt, revision, lease.item),
            )
            return lease

    def finish(self, lease: Lease, outcome: dict, *, now=None) -> bool:
        now = time.time() if now is None else now
        state = "pending" if outcome["status"] == Status.PENDING else "done"
        with self._connection(write=True) as conn:
            if self._revision(conn) != lease.revision:
                return False
            updated = conn.execute(
                """UPDATE jobs SET state=?,result=?,lease=NULL,expiry=NULL WHERE revision=? AND item=?
                AND state='leased' AND lease=? AND expiry>?""",
                (state, encode(outcome), lease.revision, lease.item, lease.token, now),
            )
            return updated.rowcount == 1

    def resume(self, revision: int, *, recover_leases=False):
        with self._connection(write=True) as conn:
            self._check(conn, revision)
            states = "('pending','leased')" if recover_leases else "('pending')"
            conn.execute(f"""UPDATE jobs SET state='queued',attempts=0,lease=NULL,expiry=NULL
                WHERE revision=? AND state IN {states}""", (revision,))

    def pause(self, revision: int, reason: Reason = Reason.PAUSED):
        with self._connection(write=True) as conn:
            self._check(conn, revision)
            conn.execute(
                """UPDATE jobs SET state='pending',lease=NULL,expiry=NULL,result=COALESCE(result,?)
                WHERE revision=? AND state IN ('queued','leased')""",
                (encode({"status": Status.PENDING, "reasons": [reason]}), revision),
            )

    def begin_run(self, revision, *, ttl=20, now=None):
        now = time.time() if now is None else now
        token = uuid4().hex
        with self._connection(write=True) as conn:
            self._check(conn, revision)
            lock = conn.execute("SELECT revision,expires FROM worker_lock WHERE id=1").fetchone()
            if lock and lock["revision"] == revision and lock["expires"] > now:
                raise RuntimeError("Analysis is already running, or its recovery lease has not expired.")
            conn.execute("INSERT OR REPLACE INTO worker_lock VALUES (1,?,?,?)", (token, revision, now + ttl))
        return token

    def heartbeat(self, revision, token, *, ttl=20):
        with self._connection(write=True) as conn:
            if self._revision(conn) != revision:
                return False
            return conn.execute(
                "UPDATE worker_lock SET expires=? WHERE id=1 AND token=? AND revision=? AND expires>?",
                (time.time() + ttl, token, revision, time.time())
            ).rowcount == 1

    def release_run(self, token):
        with self._connection(write=True) as conn:
            conn.execute("DELETE FROM worker_lock WHERE id=1 AND token=?", (token,))

    def cache_get(self, kind: str, key: str):
        with self._connection() as conn:
            row = conn.execute("SELECT value FROM cache WHERE kind=? AND key=?", (kind, key)).fetchone()
            return json.loads(row[0]) if row else None

    def cache_put(self, kind: str, key: str, value):
        with self._connection(write=True) as conn:
            conn.execute("INSERT OR IGNORE INTO cache VALUES (?,?,?)", (kind, key, encode(value)))

    def outcome(self, revision, item):
        with self._connection() as conn:
            row = conn.execute("SELECT result FROM jobs WHERE revision=? AND item=?", (revision, item)).fetchone()
            return json.loads(row[0]) if row and row[0] else None

    def snapshot(self, revision=None, *, artifact_names=None, include_outcomes=True) -> Snapshot:
        with self._connection() as conn:
            revision = self._revision(conn) if revision is None else revision
            if conn.execute("SELECT 1 FROM revisions WHERE revision=?", (revision,)).fetchone() is None:
                raise ValueError("Unknown project revision.")
            project_id = conn.execute("SELECT value FROM metadata WHERE key='project_id'").fetchone()[0]
            documents = tuple(
                Source(*row) for row in conn.execute(
                    """SELECT s.digest,s.name,s.size,s.kind,s.path FROM documents d JOIN sources s
                    USING (digest,name,kind) WHERE d.revision=? ORDER BY d.ordinal""", (revision,)
                )
            )
            artifacts = {}
            if artifact_names is None or artifact_names:
                clause = "" if artifact_names is None else " AND a.name IN (" + ",".join("?" for _ in artifact_names) + ")"
                arguments = (revision, *(artifact_names or ()))
                artifacts = {row[0]: json.loads(row[1]) for row in conn.execute(
                    "SELECT a.name,b.data FROM artifacts a JOIN blobs b USING (digest) WHERE a.revision=?" + clause, arguments
                )}
            outcomes = {}
            if include_outcomes:
                outcomes = {
                    row["item"]: json.loads(row["result"]) if row["result"] else
                    {"status": Status.PENDING, "reasons": [Reason.QUEUED]}
                    for row in conn.execute(
                        "SELECT item,result FROM jobs WHERE revision=? ORDER BY ordinal,item", (revision,)
                    )
                }
            return Snapshot(project_id, revision, documents, artifacts, outcomes)
