"""Verify package inputs and contracts, without implementing the app under test.
Dependencies: python -m pip install jsonschema pypdf
Run: python tools/verify_handoff.py [PATH_TO_UPLOADED_INPUTS]
"""
import json
import re
import sys
from pathlib import Path
from jsonschema import Draft202012Validator
from pypdf import PdfReader
root = Path(__file__).resolve().parents[1]
fixtures = root / "tests" / "fixtures"
def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))
def require(condition, message):
    if not condition:
        raise SystemExit(message)
def pdf_text(path):
    return [re.sub(r"\s+", " ", page.extract_text()).strip() for page in PdfReader(path).pages]
schemas = {}
for file in (root / "schemas").glob("*.schema.json"):
    schema = load(file)
    Draft202012Validator.check_schema(schema)
    schemas[file.name] = Draft202012Validator(schema)
require(len(schemas) == 3, "Expected three JSON schemas.")
golden = load(fixtures / "golden.json")
book = pdf_text(fixtures / "synthetic_book.pdf")
bank = pdf_text(fixtures / "split_bank.pdf")
require(len(book) == golden["bookPages"], "Incorrect synthetic book length.")
require(len(bank) == golden["questionPdfPages"], "Incorrect question PDF length.")
require(bank[0].endswith("Which registry marker is"), "Stem must start on question PDF p1.")
require(bank[1].startswith("listed in the closed registry?") and bank[1].endswith("Initiate periodic"),
        "Question PDF p2 must complete stem and begin split option.")
require(bank[2].startswith("unit inspection.") and golden["answerCanary"] in bank[2],
        "Question PDF p3 must complete option and provide isolated key.")
stem = bank[0].rsplit("101. ", 1)[1] + " " + bank[1].split(" A. ", 1)[0]
option = bank[1].rsplit(" A. ", 1)[1] + " " + bank[2].split(" B. ", 1)[0]
require(stem == golden["pdfExpected"]["101"]["stem"], "Split stem golden drift.")
require(option == golden["pdfExpected"]["102"]["firstOption"], "Split option golden drift.")
require("Initiate periodic" in book[1] and book[2].startswith("unit inspection."),
        "Synthetic book lacks physical cell continuation.")
require("Schedule action" not in book[2], "Continuation unexpectedly repeats header.")
txt_ids = re.findall(r"^(\d+)\.", (fixtures / "split_bank.txt").read_text(), re.M)
require(txt_ids == list(golden["txtExpected"]), "TXT fixture question IDs drifted.")
for item in golden["policyOnlyOrderingCases"]:
    if "input" in item:
        order = sorted(range(len(item["input"])), key=lambda n: item["input"][n])
        require(order == item["expectedInputIndices"], f"Invalid sort gold: {item['name']}")
    if "proof" in item:
        require(max(item["proof"]) == item["expectedCompletion"], "Invalid completion gold.")
    if "proofs" in item:
        endpoints = [max(proof) for proof in item["proofs"]]
        require(min(endpoints) == item["expectedDefault"] and endpoints[1] == item["expectedWithLaterReviewSelection"],
                "Invalid independent proof gold.")
cases = load(fixtures / "adversarial_cases.json")
require(len({case["id"] for case in cases}) == len(cases), "Duplicate adversarial fixture ID.")
alias = next(case for case in cases if case["id"] == "SEM_NO_SHARED_TOKENS")
def terms(text):
    return set(re.findall(r"[a-z]+", text.lower()))
require(not terms(alias["book"]) & terms(alias["stem"] + " " + " ".join(alias["options"])),
        "No-overlap fixture has keyword overlap.")
if len(sys.argv) > 1:
    reference = Path(sys.argv[1])
    expected = [("ANATOMY_MCQ.json", 451), ("RESPIRATORY_VIP_Exact_Schema.json", 387)]
    for filename, expected_count in expected:
        bank_data = load(reference / filename)
        schemas["platform-export.schema.json"].validate(bank_data)
        records = bank_data["questions"]
        require(len(records) == expected_count == bank_data["questionCount"], "Reference count mismatch.")
        for ordinal, row in enumerate(records, 1):
            require(row["index"] == ordinal and row["questionNumber"] == str(ordinal), "Reference numbering mismatch.")
            require(row["correctAnswerIndex"] < len(row["options"]) and
                    row["options"][row["correctAnswerIndex"]] == row["correctAnswerText"], "Reference answer-index mismatch.")
    pages = pdf_text(reference / "Anatomy_clean (1).pdf")
    require(len(pages) == 175 and "Index" in pages[5], "Anatomy physical structure changed.")
    require("By the end of this chapter" in pages[8] and "Articular cartilages" in pages[9],
            "Anatomy observed anchors changed.")
print("PASS: 3 schemas, fixture page boundaries, split fields, test IDs and ordering expectations.")
if len(sys.argv) > 1:
    print("PASS: both attached JSON structures and the Anatomy spot fixture.")
