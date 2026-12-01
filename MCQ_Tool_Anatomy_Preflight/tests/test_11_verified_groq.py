from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reportlab.pdfgen.canvas import Canvas

from mcqdesk.analysis import AnalysisEngine
from mcqdesk.book import extract_book, refresh_tables
from mcqdesk.domain import Position, Reason, Status, encode
from mcqdesk.fixture_search import FixtureEncoder
from mcqdesk.groq_provider import GroqEndpoint, GroqVerifier, MODEL
from mcqdesk.proof import Coverage, Evidence
from mcqdesk.retrieval import DenseIndex, Selection
from test_04_proof import bank_question


ANATOMY = Path(__file__).parent / "local_inputs" / "Anatomy_clean (1).pdf"


def make_ruled_table(path):
    pdf = Canvas(str(path), pagesize=(600, 800))
    xs = (40, 175, 340, 560)
    # Report each vertical border separately for each row, as in the Anatomy PDF.
    for top, bottom, edges in [(715, 680, (xs[0], xs[-1])), (680, 620, xs), (620, 515, xs)]:
        for x in edges:
            pdf.line(x, top, x, bottom)
        for a, b in zip(edges, edges[1:]):
            pdf.line(a, top, b, top)
            pdf.line(a, bottom, b, bottom)
    pdf.drawString(225, 695, "Registry of connectors")
    pdf.drawString(55, 646, "Name")
    pdf.drawString(190, 646, "Input")
    pdf.drawString(355, 646, "Output")
    pdf.drawString(55, 598, "Meridian")
    pdf.drawString(55, 576, "latch")
    pdf.drawString(190, 598, "1st socket")
    pdf.drawString(355, 598, "Base of the")
    pdf.drawString(355, 576, "2nd socket")
    pdf.drawString(55, 470, "Socket positions are listed in the registry.")
    pdf.save()


class VerifiedGroqTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.path = Path(directory.name) / "connectors.pdf"
        make_ruled_table(cls.path)
        cls.evidence = Evidence(extract_book(cls.path))
        cls.question = bank_question("The Meridian latch goes to which output socket?", ["1st", "2nd", "3rd", "4th"])
        cls.row, = cls.evidence.book.tables

    def test_a_table_hit_retrieves_the_complete_row_without_shifting_existing_anchors(self):
        book = self.evidence.book
        upgraded = refresh_tables(replace(book, table_layout=0, tables=()), self.path)
        self.assertEqual((upgraded.spans, upgraded.tables), (book.spans, book.tables))
        self.assertEqual(self.row.row_key, "Meridian latch")
        index = DenseIndex(self.evidence, FixtureEncoder())
        for wide in (False, True):
            selected = index.choose(self.question, wide=wide)
            window, = selected.context
            self.assertEqual(window["text"], "Registry of connectors | Name: Meridian latch | Input: 1st socket | Output: Base of the 2nd socket")
            expected = {ref for cell in self.row.cells for ref in (*cell.spans, *cell.headers)} | set(self.row.context_spans)
            self.assertEqual(set(window["spanIds"]), expected)
            self.assertTrue(expected <= set(selected.span_ids))
        proof = self.evidence.closure(self.row.cells[2].spans[-1:])
        self.assertEqual(set(self.evidence.texts(proof)), {"Meridian", "latch", "Output", "Base of the", "2nd socket"})

    def exercise(self, scenario):
        evidence, row = self.evidence, self.row
        requests, searches = [], []

        class Retrieval:
            identity = "table-retry-test"
            def choose(self, question, *, wide, prior, budget):
                searches.append(wide)
                refs = (ref for cell in row.cells for ref in (*cell.spans, *cell.headers))
                return Selection(evidence.closure(refs), (), Coverage(wide, True, len(searches)))

        index = Retrieval()
        index.evidence = evidence

        def transport(body):
            stage = json.loads(body["messages"][1]["content"])
            aliases = {span["text"]: span["id"] for span in stage["bookSpans"]}
            proposed = stage.get("proposedProof")
            requests.append(proposed)
            if proposed and searches[-1] and scenario == "http failure":
                return 503, {}, b"{}"
            target = "2nd socket" if searches[-1] and scenario == "recovery" else "1st socket"
            mode, selection, references = ("candidate", 1, [aliases[target]])
            if proposed:
                self.assertEqual(proposed["optionIndex"], 1)
                cell = row.cells[2 if searches[-1] and scenario == "recovery" else 1]
                self.assertEqual(set(proposed["spanIds"]), {aliases[text] for text in evidence.texts(evidence.closure(cell.spans))})
                if target == "2nd socket" or scenario == "uncited repair":
                    mode, references = "verified", [aliases["2nd socket"]]
                elif scenario == "conflict":
                    mode, selection, references = "conflict", None, []
                else:
                    mode, selection, references = "needs_evidence", None, []
            answer = {"questionId": "item", "outcome": mode, "polarity": "positive", "selectedOptionIndex": selection,
                      "necessarySpanIds": references, "steps": [], "missingClaims": [], "rationale": "",
                      "optionJudgments": [{"optionIndex": n, "judgment": "supported" if n == selection else "unknown",
                                          "spanIds": references if n == selection else [], "rationale": ""} for n in range(4)]}
            return 200, {}, encode({"model": MODEL, "choices": [{"finish_reason": "stop", "message": {
                "content": encode(answer)}}]}).encode()

        with patch.dict(os.environ, {"GROQ_API_KEY": "gsk_regression_only"}), \
                patch("mcqdesk.groq_provider.shutil.which", return_value="curl"), patch.object(GroqEndpoint, "_post", side_effect=transport):
            result, stats = AnalysisEngine(index, GroqVerifier()).analyze(self.question)
        self.assertEqual(searches, [False, True])
        self.assertEqual(len(requests), 4)
        self.assertTrue(stats.widened)
        self.assertTrue(result.coverage.widened)
        return result, stats

    def test_failed_column_check_recovers_after_one_expansion(self):
        result, stats = self.exercise("recovery")
        self.assertEqual((result.status, result.selected), (Status.DIRECT, 1))
        self.assertEqual(result.proof.necessary, self.evidence.closure(self.row.cells[2].spans))
        self.assertTrue(stats.recovered)

    def test_only_insufficient_evidence_finishes_without_a_choice(self):
        for scenario in ("missing", "uncited repair"):
            with self.subTest(scenario=scenario):
                result, _ = self.exercise(scenario)
                self.assertEqual((result.status, result.reasons), (Status.UNSUPPORTED, (Reason.NO_SUPPORT,)))
                self.assertIsNone(result.selected)
                self.assertIsNone(result.proof)

    def test_http_failure_during_wider_verification_stays_pending(self):
        result, _ = self.exercise("http failure")
        self.assertEqual((result.status, result.reasons), (Status.PENDING, (Reason.MODEL_UNAVAILABLE,)))
        self.assertIsNone(result.selected)
        self.assertIsNone(result.proof)

    def test_conflicting_evidence_stays_in_review(self):
        result, _ = self.exercise("conflict")
        self.assertEqual((result.status, result.reasons), (Status.REVIEW, (Reason.CONFLICT,)))
        self.assertIsNone(result.selected)

    @unittest.skipUnless(ANATOMY.is_file(), "Optional privately supplied Anatomy regression PDF")
    def test_anatomy_196_physical_page_55_row_and_insertion_anchor(self):
        question = bank_question("Tibialis anterior muscle is inserted into the base of which of the following metatarsal bones?",
                                 ["1st", "2nd", "3rd", "4th"])
        book = extract_book(ANATOMY, selected_pages=(55,))
        evidence = Evidence(book)
        row = next(row for row in book.tables if row.row_key == "Tibialis anterior")
        self.assertEqual(book.pages[54].printed, "48")
        self.assertEqual(row.cells[2].text, "Medial cuneiform and base of 1st metatarsal bones")
        self.assertEqual(evidence.texts(row.cells[2].headers), ("Insertion",))
        proof = evidence.closure(row.cells[2].spans)
        self.assertEqual(tuple(evidence.spans[ref].position for ref in proof),
                         tuple(Position(55, line) for line in (10, 14, 16, 19, 21, 25, 29)))
        selection = DenseIndex(evidence, FixtureEncoder()).choose(question)
        window = next(w for w in selection.context if "Muscle: Tibialis anterior |" in w["text"])
        self.assertEqual([evidence.spans[ref].position.line_rank for ref in window["spanIds"]], list(range(6, 33)))


if __name__ == "__main__":
    unittest.main()
