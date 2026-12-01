from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import json
import unittest
from unittest.mock import patch

from pypdf import PdfReader

from mcqdesk.domain import Status, file_hash
from mcqdesk.export import ITEM_ID, export_project, snapshot_report
from mcqdesk.store import Project
from mcqdesk.worker import Runner
from mcqdesk.workflow import ProjectData, amend_decision, configure, correct_question, import_sources
from test_03_bank import FIXTURES, GOLD
from test_06_workflow import completed


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project = Project(self.root / "project with spaces", create=True)
        import_sources(self.project, FIXTURES / "synthetic_book.pdf", [FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"])
        configure(self.project, demo=True)
        result, log = completed(Runner(self.project).start())
        self.assertEqual(result, 0, log)

    def test_complete_parity_reconciles_original_occurrences_and_links_T12_T15(self):
        report = export_project(self.project, self.root / "full export")
        platform = json.loads((report / "platform.json").read_text())
        evidence = json.loads((report / "evidence.json").read_text())
        manifest = json.loads((report / "manifest.json").read_text())
        self.assertEqual((len(platform["questions"]), platform["originalQuestionCount"]), (8, 10))
        self.assertEqual(len(evidence["questions"]), 10)
        self.assertEqual(evidence["counts"]["review"], 1)
        self.assertEqual(evidence["counts"]["unsupported"], 1)
        supported = [question for question in evidence["questions"] if question["platformIndex"]]
        positions = [(q["anchor"]["page"], q["anchor"]["lineRank"], q["importOrdinal"]) for q in supported]
        self.assertEqual(positions, sorted(positions))
        self.assertTrue(any(q["proof"]["steps"] and q["proof"]["questionPremises"] for q in supported))
        for name, digest in manifest["sha256"].items():
            self.assertEqual(file_hash(report / name), digest)
        self.assertFalse(manifest["partial"])
        for name in ("Report.txt", "evidence.json", "platform.json"):
            self.assertNotIn(GOLD["answerCanary"], (report / name).read_text(encoding="utf-8"))

    def test_long_body_reflows_across_pages_T15(self):
        data = ProjectData.load(self.project.snapshot())
        row = data.bank.occurrences[0]
        text = "OPENINGMARKER " + " ".join(
            f"Line {i} contains a description of the synthetic device and its context." for i in range(350)
        ) + " ENDINGMARKER"
        corrected = correct_question(self.project, data.snapshot.revision, row.id, stem=text, labels=row.labels,
                                     case=row.case_text, options=[(o.label, o.raw) for o in row.options],
                                     reviewer="Tester", reason="Expanded stress-test wording")
        current = ProjectData.load(self.project.snapshot(corrected))
        self.assertEqual(current.bank.occurrences[0].original["raw_stem"], row.raw_stem)
        report = export_project(self.project, self.root / "long", formats=("pdf", "docx", "txt"))
        with (report / "Report.pdf").open("rb") as file:
            pages = [page.extract_text() for page in PdfReader(file).pages]
        first = next(i for i, page in enumerate(pages) if "OPENINGMARKER" in page)
        last = next(i for i, page in enumerate(pages) if "ENDINGMARKER" in page)
        self.assertGreater(last, first)
        self.assertEqual(len(ITEM_ID.findall("\n".join(pages))), 10)

    def test_concurrent_edit_keeps_single_report_revision_T18(self):
        original = self.project.snapshot()
        data = ProjectData.load(original)
        item = data.questions[0]
        captured, unblock = Event(), Event()

        def hold(snapshot):
            captured.set()
            unblock.wait(6)
            return snapshot_report(snapshot)

        with patch("mcqdesk.export.snapshot_report", side_effect=hold):
            with ThreadPoolExecutor(max_workers=1) as pool:
                before = pool.submit(export_project, self.project, self.root / "old", formats=("json",))
                self.assertTrue(captured.wait(5))
                new_revision = amend_decision(self.project, original.revision, item.id, mode="manual", selected=1,
                                               reviewer="Tester", reason="Simultaneous revision")
                unblock.set()
                before.result(timeout=8)
        later = export_project(self.project, self.root / "new", formats=("json",))
        left = json.loads((self.root / "old" / "evidence.json").read_text())
        right = json.loads((later / "evidence.json").read_text())
        self.assertEqual((left["revision"], right["revision"]), (original.revision, new_revision))
        self.assertEqual(left["counts"]["supported"], 8)
        self.assertEqual(right["counts"]["supported"], 7)
        self.assertEqual(next(q for q in right["questions"] if q["id"] == item.id)["status"], Status.OVERRIDE)
