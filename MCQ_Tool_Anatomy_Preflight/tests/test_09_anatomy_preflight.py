from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from mcqdesk.book import extract_book
from mcqdesk.domain import Position, Status, file_hash
from mcqdesk.outline import chapter_at, detect_outline
from mcqdesk.store import Project
from mcqdesk.workflow import configure, import_sources
from tools.build_windows import verify_x64_executable
from tools.compare_pilot_models import read_candidates, run_queue
from tools.evaluate_pilot import evaluate
from tools.pilot_inputs import SIZE, clean_sample, original_questions, validate_projection, write_json

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
ANATOMY = HERE / "local_inputs" / "Anatomy_clean (1).pdf"


class AnatomyPreflightTests(unittest.TestCase):
    def test_reviewed_denominators_and_necessary_citation_pages(self):
        filename = "ANATOMY_MCQ.json"

        def result(number, status, index=None, spans=()):
            return {"id": number, "occurrenceList": [{"file": filename, "originalNumber": number}],
                    "status": status, "platformIndex": index, "reasons": [],
                    "proof": {"necessarySpanIds": spans} if spans else None}

        def reviewed(number, status, pages="", answer=""):
            return {"input_file": filename, "original_question_id": number, "gold_status": status,
                    "answer_given_by_book": answer, "necessary_pdf_pages": pages, "reviewer": "Test reviewer"}

        gold = [reviewed("1", Status.DIRECT, "12", "A"), reviewed("2", Status.INFERRED, "11,12", "B"),
                reviewed("3", Status.DIRECT, "20", "C"), reviewed("4", Status.UNSUPPORTED),
                reviewed("5", Status.UNSUPPORTED)]
        sidecar = {"spans": [{"id": "s12", "page": 12}], "questions": [
            result("1", Status.DIRECT, 1, ("s12",)), result("2", Status.DIRECT, 2, ("s12",)),
            result("4", Status.UNSUPPORTED), result("5", Status.REVIEW)]}
        platform = {"questions": [{"correctAnswerText": "A"}, {"correctAnswerText": "D"}]}
        score = evaluate(sidecar, platform, gold)
        for metric, expected in {"supportedAnswerAccuracy": (1, 3), "correctExclusions": (1, 2),
                                 "citationPageAccuracy": (1, 3), "citationPageCoverage": (2, 3)}.items():
            self.assertEqual((score[metric]["success"], score[metric]["n"]), expected)
        self.assertEqual(score["counts"]["unmatched"], 1)
        self.assertEqual([case["match"] for case in score["citationPageChecks"]], [True, False, False])

    @unittest.skipUnless(ANATOMY.exists(), "The original private textbook is unavailable.")
    def test_actual_chapter_and_subsection_map(self):
        outline = detect_outline(extract_book(ANATOMY))
        sections = {
            (12, 15): ("Chapter 1: Skeletal system",),
            (32, 42): ("Chapter 4: Lower limb", "Muscles of anterior & medial of the thigh"),
            (55, 29): ("Chapter 4: Lower limb", "Front & lateral leg muscles"),
            (59, 4): ("Chapter 4: Lower limb", "Nerves & vessels of the front of the leg"),
            (76, 2): ("Chapter 5: Upper limb", "Muscles of pectoral and axilla"),
            (84, 5): ("Chapter 5: Upper limb", "Brachial plexus & nerves of the arm"),
            (93, 22): ("Chapter 5: Upper limb", "Vessels of the arm"),
            (120, 12): ("Chapter1: Gametogenesis",),
            (135, 13): ("Chapter 3: Second Week of Pregnancy",),
        }
        for location, expected in sections.items():
            with self.subTest(physical=location):
                path = tuple(node.title for node in chapter_at(outline, Position(*location)))
                self.assertEqual(path[-len(expected):], expected)

    def test_projection_has_no_legacy_fields_and_identity_survives(self):
        canary = "HISTORICAL_VALUE_NEVER_SENT"
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            raw, safe, lock = (folder / filename for filename in ("raw.json", "safe.json", "approved.json"))
            write_json(raw, {"questions": [
                {"questionNumber": str(i), "question": f"Which feature is shown in case {i}?",
                 "options": ["One", "Two"], "correctAnswerText": canary, "correctAnswerIndex": 0,
                 "explanation": canary, "unused": canary} for i in range(1, SIZE + 1)
            ]})
            known = original_questions(raw)
            write_json(safe, clean_sample(known.values()))
            self.assertNotIn(canary, safe.read_text())
            self.assertEqual([q.id for q in known.values()], [q.id for q in original_questions(safe).values()])
            book = FIXTURES / "synthetic_book.pdf"
            receipt = {"format": 1, "book_sha256": file_hash(book), "safe_bank_sha256": file_hash(safe),
                       "case_ids": [q.id for q in known.values()],
                       "approval": {"reviewer": "Synthetic-only test", "approved_at": datetime.now(timezone.utc).isoformat(),
                                    "workbook_sha256": sha256(b"fixture").hexdigest()}}
            write_json(lock, receipt)
            self.assertEqual(len(validate_projection(book, safe, lock)["case_ids"]), SIZE)
            data = json.loads(safe.read_text())
            data["questions"][0]["gold_answer"] = canary
            write_json(safe, data)
            with self.assertRaisesRegex(ValueError, "differ"):
                validate_projection(book, safe, lock)
            receipt["safe_bank_sha256"] = file_hash(safe)
            write_json(lock, receipt)
            with self.assertRaisesRegex(ValueError, "unapproved input fields"):
                validate_projection(book, safe, lock)

    def test_measured_queue_fixture_cold_and_warm(self):
        with TemporaryDirectory() as folder:
            project = Project(Path(folder) / "project", create=True)
            import_sources(project, FIXTURES / "synthetic_book.pdf", [FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"])
            configure(project, demo=True)
            cold = run_queue(project, 24)
            self.assertFalse(cold["partial"])
            self.assertEqual(cold["workerExit"], 0)
            self.assertEqual(sum(cold["statuses"].values()), 10)
            snapshot = project.snapshot()
            project.revise(snapshot.revision, "Fixture cache replay", reset=tuple(snapshot.outcomes))
            warm = run_queue(project, 24)
            self.assertEqual(warm["statuses"], cold["statuses"])
            self.assertEqual(warm["cachedItems"], 10)
            self.assertGreater(cold["elapsedSeconds"], 0)

    def test_two_pinned_models_and_windows_pe_guard(self):
        config = read_candidates()
        self.assertEqual([len(c["files"]) for c in config["candidates"]], [1, 2])
        for item in [*config["shared"].values(), *(f for c in config["candidates"] for f in c["files"])]:
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
        with TemporaryDirectory() as folder:
            asset = Path(folder) / "architecture-header.exe"
            header = bytearray(64)
            header[:2] = b"MZ"
            struct.pack_into("<I", header, 60, 64)
            for code, good in [(0x8664, True), (0xAA64, False), (0x14C, False)]:
                asset.write_bytes(header + b"PE\0\0" + struct.pack("<H", code))
                if good:
                    verify_x64_executable(asset)
                else:
                    with self.assertRaises(ValueError):
                        verify_x64_executable(asset)
