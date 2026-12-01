import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mcqdesk.bank import Bank, parse_banks
from mcqdesk.domain import Reason, encode

FIXTURES = Path(__file__).parent / "fixtures"
GOLD = json.loads((FIXTURES / "golden.json").read_text(encoding="utf-8"))


class BankTests(unittest.TestCase):
    def test_split_pdf_and_txt_golden_T02(self):
        sources, bank = parse_banks([FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"])
        self.assertEqual(len(sources), 2)
        self.assertEqual(Bank.load(bank.wire()), bank)
        numbers = {o.original_number: o for o in bank.occurrences}
        self.assertEqual(set(numbers), GOLD["pdfExpected"].keys() | GOLD["txtExpected"].keys())
        self.assertEqual(numbers["101"].stem, GOLD["pdfExpected"]["101"]["stem"])
        self.assertEqual(numbers["102"].options[0].text, GOLD["pdfExpected"]["102"]["firstOption"])
        self.assertEqual((numbers["101"].first_page, numbers["101"].last_page), (1, 2))
        self.assertEqual((numbers["102"].first_page, numbers["102"].last_page), (2, 3))
        self.assertEqual(numbers["23"].kind, "true_false")
        self.assertFalse(bank.fragments)
        self.assertNotIn(GOLD["answerCanary"], encode(bank.wire()))

    def test_metadata_exact_reordering_and_shared_case_T11_T20(self):
        data = """MID 68 (2ND)
2022
7. [FINAL 69 | UNIVERSITY BANK] What is the mark? A. Red B. Blue
QUIZ
7. What is the mark? A. Blue B. Red
Case 1: A red container is sealed.
8. What is the mark?
- Blue
- Red
Case 2: A blue container is sealed.
8. What is the mark?
- Blue
- Red
9. What mark should be used?
A. Blue
B. Red
"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bank.txt"
            path.write_text(data, encoding="utf-8")
            _, bank = parse_banks([path])
        self.assertEqual(len(bank.occurrences), 5)
        self.assertEqual(len(bank.questions), 4)
        self.assertEqual(bank.questions[0].labels, ("MID 68 (2ND)", "FINAL 69", "UNIVERSITY BANK", "QUIZ"))
        self.assertEqual([item.original_number for item in bank.questions[0].occurrences], ["7", "7"])
        self.assertEqual([option.text for option in bank.questions[0].occurrences[1].options], ["Blue", "Red"])
        self.assertEqual(bank.fragments[0].text, "2022")

    def test_distinct_compound_semantics_and_cycles_T08(self):
        data = """1. Which choices describe the unit?
A. Silent
B. Green
C. Cold
D. A and B
2. Which choices describe the unit?
A. Cold
B. Green
C. Silent
D. A and B
3. Which choices describe the unit?
A. Green
B. Silent
C. Cold
D. A+B
4. Which choices describe the unit?
A. B and C
B. A or D
C. Cold
D. Red
5. Which choices describe the unit?
A. Green
B. A and E
C. Cold
"""
        with TemporaryDirectory() as folder:
            path = Path(folder) / "bank.txt"
            path.write_text(data, encoding="utf-8")
            _, bank = parse_banks([path])
        self.assertEqual(len(bank.questions), 4)
        self.assertEqual([len(q.occurrences) for q in bank.questions], [2, 1, 1, 1])
        self.assertEqual([bool(Reason.COMPOUND_INVALID in q.issues) for q in bank.questions], [False, False, True, True])

    def test_answer_only_fields_and_markup_T12(self):
        secret = GOLD["answerCanary"]
        content = f"""1. What is listed? A. **Blue** ✓ B. Red (correct)
The correct answer is {secret}.
Explanation: {secret}
2. Which label is displayed? A. Green B. Gold Answer: {secret}
ANSWER KEY
[FINAL 70]
99. Which is correct? {secret}
A. {secret} B. Invisible
"""
        with TemporaryDirectory() as folder:
            txt = Path(folder) / "markup.txt"
            legacy = Path(folder) / "legacy.json"
            txt.write_text(content, encoding="utf-8")
            legacy.write_text(json.dumps({"questions": [
                {"questionNumber": "4", "question": f"[FINAL 70] What is listed?\nAnswer: {secret}", "options": ["Blue", "Red"],
                 "explanation": secret, "correctAnswerText": secret, "correctAnswerIndex": 1, "sectionTitle": secret},
            ]}), encoding="utf-8")
            _, bank = parse_banks([txt, legacy])
        self.assertEqual(len(bank.occurrences), 3)
        self.assertEqual(bank.occurrences[0].options[0].text, "Blue")
        self.assertEqual(bank.occurrences[0].options[1].text, "Red")
        self.assertNotIn(secret, encode(bank.wire()))
        self.assertNotIn(secret, encode([q.solver_input() for q in bank.questions]))

    def test_invalid_and_unparsed_fragments_T16(self):
        with TemporaryDirectory() as folder:
            corrupt = Path(folder) / "corrupt.pdf"
            corrupt.write_bytes(b"This is not a PDF")
            txt = Path(folder) / "bank.txt"
            txt.write_bytes(b"an unbound fragment\n1. Use the diagram below.\nA. Blue\nB. Green\n\xff\n")
            _, bank = parse_banks([corrupt, txt])
        self.assertEqual([fragment.reason for fragment in bank.fragments],
                         ["UNREADABLE_QUESTION_FILE", "UNPARSED_BANK_TEXT", "ENCODING_ERROR"])
        self.assertEqual(bank.fragments[-1].line, 5)
        self.assertIn(Reason.IMAGE_DEPENDENT, bank.questions[0].issues)
        self.assertIn(Reason.PARSE_AMBIGUOUS, bank.questions[0].issues)
