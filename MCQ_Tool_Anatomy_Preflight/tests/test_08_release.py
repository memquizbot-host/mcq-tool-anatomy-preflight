from importlib import metadata
from pathlib import Path
import unittest

from mcqdesk.bank import parse_banks
from mcqdesk.book import extract_book
from mcqdesk.domain import Status
from mcqdesk.proof import Coverage, Evidence, evaluate
from test_04_proof import response

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "tests" / "local_inputs"


class ReleaseTests(unittest.TestCase):
    def test_runtime_lock_and_bundled_prompt_schema_match(self):
        for line in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines():
            if line and not line.startswith("#"):
                name, version = line.split("==")
                self.assertEqual(metadata.version(name), version, name)
        for original in (*ROOT.glob("schemas/*.json"), *ROOT.glob("prompts/*.md")):
            self.assertEqual(original.read_bytes(), (ROOT / "mcqdesk" / "assets" / original.name).read_bytes(), original.name)

    @unittest.skipUnless(all((PRIVATE / name).is_file() for name in ("Anatomy_clean (1).pdf", "ANATOMY_MCQ.json")),
                         "Optional private Anatomy book and bank")
    def test_first_anatomy_record_uses_original_cartilage_lines_T01(self):
        book = extract_book(PRIVATE / "Anatomy_clean (1).pdf", selected_pages=range(6, 11))
        evidence = Evidence(book)
        bank = parse_banks([PRIVATE / "ANATOMY_MCQ.json"])[1]
        self.assertEqual(len(bank.occurrences), 451)
        question = bank.questions[0]
        self.assertIn("persist throughout life", question.representative.stem)
        candidate = next(index for index, option in enumerate(question.options) if option.text == "Articular")
        refs = tuple(span.id for span in book.pages[9].spans if span.text.startswith((
            "Cartilage:", "• In certain sites", "1. Articular cartilages"
        )))
        self.assertEqual(len(refs), 3)
        judgments = [("supported", refs) if index == candidate else ("unknown", ()) for index, _ in enumerate(question.options)]
        proposal = response(question, candidate, "candidate", judgments)
        verifier = response(question, candidate, "verified", judgments)
        outcome = evaluate(question, evidence, refs, proposal, verifier, Coverage(True, False, 1))
        self.assertEqual(outcome.status, Status.DIRECT)
        self.assertEqual(evidence.position(outcome.proof).page, 10)
        self.assertEqual(evidence.position(outcome.proof).line_rank, 9)
