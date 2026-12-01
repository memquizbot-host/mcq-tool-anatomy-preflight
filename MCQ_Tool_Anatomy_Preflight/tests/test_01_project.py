import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from mcqdesk.domain import Reason, Status
from mcqdesk.store import MIGRATIONS, Project, RevisionChanged


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = Project(self.root / "project", create=True)

    def test_migration_and_immutable_round_trip(self):
        db = self.root / "old" / "project.sqlite3"
        db.parent.mkdir()
        with sqlite3.connect(db) as conn:
            conn.executescript(MIGRATIONS[0])
            conn.execute("PRAGMA user_version=1")
        old = Project(db.parent)
        self.assertEqual(old.revision, 1)
        with sqlite3.connect(db) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], len(MIGRATIONS))
        original = self.root / "original.pdf"
        original.write_bytes(b"source book bytes")
        first = self.project.register_source(original, "book")
        revision = self.project.revise(1, "Recorded source", documents=[first], artifacts={"book": {"source": first.sha256}})
        original.write_bytes(b"other book")
        self.assertEqual(self.project.book_path(first).read_bytes(), b"source book bytes")
        self.assertNotEqual(self.project.register_source(original, "book").sha256, first.sha256)
        self.assertEqual(Project(self.project.root).snapshot(revision).documents, (first,))

    def test_lease_resume_old_lease_and_old_revision(self):
        ready = self.project.revise(1, "Enqueued", items=[("A", 1), ("B", 2)])
        stale_lease = self.project.claim(ready, now=1, lease_seconds=3)
        reopened = Project(self.project.root)
        recovered = reopened.claim(ready, now=4)
        self.assertEqual((recovered.item, recovered.attempt), ("A", 2))
        result = {"status": Status.REVIEW, "reasons": [Reason.CONFLICT]}
        self.assertFalse(self.project.finish(stale_lease, result, now=4))
        self.assertTrue(reopened.finish(recovered, result, now=5))
        self.assertFalse(reopened.finish(recovered, result, now=6))
        active = self.project.claim(ready, now=6)
        updated = self.project.revise(ready, "Outline changed", artifacts={"outline": ["new"]})
        self.assertFalse(self.project.finish(active, result, now=7))
        with self.assertRaises(RevisionChanged):
            reopened.claim(ready)
        self.assertEqual(self.project.snapshot().outcomes["A"], result)
        next_lease = self.project.claim(updated, now=7)
        self.assertEqual(next_lease.item, "B")
        self.project.pause(updated)
        self.assertFalse(self.project.finish(next_lease, result, now=8))
        self.project.resume(updated)
        self.assertEqual(self.project.claim(updated, now=9).attempt, 1)

    def test_cli_fixture_is_idempotent(self):
        command = [sys.executable, "-m", "mcqdesk", "fixture", str(self.root / "fixture project")]
        first = json.loads(subprocess.check_output(command))
        next_run = json.loads(subprocess.check_output(command))
        self.assertEqual(first, next_run)
        self.assertEqual(len(first["sources"]), 3)
