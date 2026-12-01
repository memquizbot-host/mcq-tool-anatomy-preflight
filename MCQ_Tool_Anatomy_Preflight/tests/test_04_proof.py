from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mcqdesk.bank import parse_banks
from mcqdesk.book import extract_book
from mcqdesk.domain import Position, Reason, Status, encode
from mcqdesk.fixture_provider import FixtureProvider
from mcqdesk.ocr import Tesseract
from mcqdesk.proof import Coverage, Evidence, Proof, assess, check_numeric, evaluate, polarity_for, sort_key
from test_03_bank import FIXTURES, GOLD

SEARCHED = Coverage(True, False, 6, ("Candidate search",))


class RecordingModel:
    def __init__(self, model):
        self.model = model
        self.calls = []

    def propose(self, payload):
        self.calls.append(("proposer", encode(payload)))
        return self.model.propose(payload)

    def verify(self, payload):
        self.calls.append(("verifier", encode(payload)))
        return self.model.verify(payload)


def bank_question(stem, options):
    with TemporaryDirectory() as folder:
        path = Path(folder) / "one.txt"
        text = "1. " + stem + "\n" + "\n".join(f"{chr(i + 65)}. {value}" for i, value in enumerate(options))
        path.write_text(text, encoding="utf-8")
        return parse_banks([path])[1].questions[0]


def response(question, selection, stage, items, needed=None, steps=()):
    return {"questionId": question.id, "outcome": stage if selection is not None else "needs_evidence",
            "polarity": polarity_for(question), "selectedOptionIndex": selection,
            "optionJudgments": [{"optionIndex": i, "judgment": truth, "spanIds": list(refs), "rationale": ""}
                                for i, (truth, refs) in enumerate(items)],
            "necessarySpanIds": list(needed if needed is not None else items[selection][1]) if selection is not None else [],
            "steps": list(steps), "missingClaims": [], "rationale": ""}


class ProofTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = extract_book(FIXTURES / "synthetic_book.pdf", ocr=Tesseract())
        cls.evidence = Evidence(cls.book)
        cls.questions = {q.representative.original_number: q for q in
                         parse_banks([FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"])[1].questions}
        cls.ids = [span.id for span in cls.book.spans if span.eligible]
        cls.model = FixtureProvider(cls.book.sha256)

    def find(self, text):
        return tuple(span.id for span in self.book.spans if text in span.text)

    def test_golden_and_real_payload_key_isolation_T06_T07_T08_T09_T12(self):
        model = RecordingModel(self.model)
        for number, expected in {**GOLD["pdfExpected"], **GOLD["txtExpected"]}.items():
            with self.subTest(number=number):
                question = self.questions[number]
                result = assess(question, self.evidence, model, self.ids, SEARCHED)
                if "status" in expected:
                    self.assertEqual(result.status, expected["status"])
                if "reason" in expected:
                    self.assertIn(expected["reason"], result.reasons)
                if "answer" in expected:
                    self.assertIsNotNone(result.selected, result)
                    self.assertEqual(question.options[result.selected].text, expected["answer"])
                if "answerIndex" in expected:
                    self.assertEqual(result.selected, expected["answerIndex"])
                if "page" in expected:
                    self.assertEqual(self.evidence.position(result.proof).page, expected["page"])
        self.assertEqual(len(model.calls), 20)
        self.assertTrue(all(GOLD["answerCanary"] not in payload for _, payload in model.calls))
        self.assertTrue(all("Decorative figure label" not in payload for _, payload in model.calls))

    def test_none_all_and_only_use_decisive_atoms_T06_T08(self):
        refs = self.find("Morning and Noon")
        none = bank_question("Which is valid?", ["Morning", "Noon", "None of the above"])
        all_item = bank_question("Which combined choice is valid?", ["Morning", "Noon", "Amber", "All of the above"])
        only = bank_question("Which choice identifies accepted markers?", ["Amber", "Violet", "Silver", "A and B only"])
        good, unknown, bad = ("supported", refs), ("unknown", ()), ("contradicted", refs)
        for question, items, selected, status, reason in [
            (none, [bad, bad, unknown], 2, Status.DIRECT, None),
            (all_item, [good, good, unknown, unknown], None, Status.REVIEW, Reason.ALL_PARTIAL),
            (only, [good, good, unknown, unknown], None, Status.REVIEW, Reason.SCOPE_UNPROVEN),
            (only, [good, good, bad, unknown], 3, Status.DIRECT, None),
        ]:
            with self.subTest(stem=question.representative.stem, reason=reason):
                prop = response(question, selected, "candidate", items, refs)
                ver = response(question, selected, "verified", items, refs)
                result = evaluate(question, self.evidence, self.ids, prop, ver, SEARCHED)
                self.assertEqual(result.status, status, result)
                self.assertEqual(result.selected, selected)
                if reason:
                    self.assertIn(reason, result.reasons)

    def test_open_list_cannot_prove_negative_guessed_end_and_double_negative_T07(self):
        question = bank_question("All these shapes are allowed EXCEPT:", ["Circle", "Square", "Triangle"])
        refs = self.find("register groups triangles")
        truths = [("supported", refs), ("supported", refs), ("contradicted", refs)]
        result = evaluate(question, self.evidence, self.ids, response(question, 2, "candidate", truths),
                          response(question, 2, "verified", truths), SEARCHED)
        self.assertEqual(result.status, Status.UNSUPPORTED)
        self.assertEqual(polarity_for(self.questions["21"]), "positive")

    def test_false_needs_explicit_contradiction_controls_T07_T09(self):
        question = bank_question("A sealed unit never needs to be logged.", ["True", "False"])
        refs = self.find("A sealed unit must be logged")
        self.assertEqual(polarity_for(question), "positive")
        claims = [("contradicted", refs), ("supported", refs)]
        result = evaluate(question, self.evidence, self.ids, response(question, 1, "candidate", claims),
                          response(question, 1, "verified", claims), SEARCHED)
        self.assertEqual(result.selected, 1)
        disputed = bank_question("The unit must be logged because of its high pressure.", ["True", "False"])
        result = evaluate(disputed, self.evidence, self.ids, response(disputed, 1, "candidate", claims),
                          response(disputed, 1, "verified", claims), SEARCHED)
        self.assertEqual(result.status, Status.REVIEW)
        weaker = bank_question("The rule always applies.", ["True", "False"])
        # This unit exercises the supplied text directly; the provider cannot establish universal force.
        wspan = replace(self.book.pages[1].spans[4], text="The rule usually applies.")
        pages = tuple(replace(page, spans=tuple(wspan if s.id == wspan.id else s for s in page.spans)) for page in self.book.pages)
        evidence = Evidence(replace(self.book, pages=pages))
        claims = [("supported", (wspan.id,)), ("contradicted", (wspan.id,))]
        verdict = evaluate(weaker, evidence, self.ids, response(weaker, 0, "candidate", claims),
                           response(weaker, 0, "verified", claims), SEARCHED)
        self.assertIn(Reason.SCOPE_UNPROVEN, verdict.reasons)

    def test_numeric_units_tie_and_unproven_assumptions_T09(self):
        question = bank_question("A baseline of 500 mg is given. What is the nearest storage result?",
                                 ["0.6 g", "1.0 g", "1.8 g"])
        self.assertEqual(check_numeric(question, ["For storage add 550 mg to the baseline."])[0], 1)
        self.assertEqual(check_numeric(question, ["If the sample is cold, add 550 mg to the baseline."])[0], -1)
        tie = bank_question("A baseline of 5 units is given. What is the closest storage result?", ["6 units", "8 units"])
        self.assertEqual(check_numeric(tie, ["For storage add 2 units to the baseline."])[0], -1)

    def test_earliest_adequate_proof_and_same_line_T10(self):
        question = self.questions["25"]
        early, late = self.find("The copper latch disables")
        initial = [("supported", (early,)), ("unknown", ())]
        later = [("supported", (late,)), ("unknown", ())]
        p = response(question, 0, "candidate", initial, (early, late))
        v = response(question, 0, "verified", later)
        result = evaluate(question, self.evidence, self.ids, p, v, SEARCHED)
        self.assertEqual(result.proof.necessary, (early,))
        self.assertEqual(result.proof.additional, (late,))
        options = [result.proof, Proof("review-late", (late,))]
        self.assertEqual(self.evidence.position(self.evidence.select(options)), Position(2, 5))
        self.assertEqual(self.evidence.position(self.evidence.select(options, "review-late")), Position(4, 2))
        samples = [(Position(2, 4), 0), (Position(2, 3), 11), (Position(2, 3), 1)]
        self.assertEqual(sorted(samples, key=sort_key), [samples[2], samples[1], samples[0]])

    def test_absent_ineligible_stale_and_low_quality_anchors_T04_T13_T14(self):
        question = self.questions["25"]
        for refs in [("nonexistent-stale-id",), self.find("Decorative figure label")]:
            judgments = [("supported", refs), ("unknown", ())]
            proof = evaluate(question, self.evidence, self.ids, response(question, 0, "candidate", judgments),
                             response(question, 0, "verified", judgments), SEARCHED)
            self.assertIn(Reason.INVALID_PROOF, proof.reasons)
        result = assess(question, self.evidence, self.model, self.ids, SEARCHED, material_ocr=True)
        self.assertIn(Reason.OCR_AMBIGUOUS, result.reasons)
