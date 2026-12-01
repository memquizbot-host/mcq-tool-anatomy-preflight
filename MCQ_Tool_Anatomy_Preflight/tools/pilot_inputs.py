"""Freeze a reviewed Anatomy workbook into isolated input and scoring files."""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import datetime, timezone
import json
from pathlib import Path, PurePosixPath
import re
import sys
from xml.etree import ElementTree
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.bank import normalize, parse_banks
from mcqdesk.book import extract_book
from mcqdesk.domain import file_hash

SIZE = 30
CASE_ID = re.compile(r"q-[0-9a-f]{26}$")
SHA = re.compile(r"[0-9a-f]{64}$")
BANK_NAME = "ANATOMY_MCQ.json"
NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
STATUSES = {"Supported, direct": "supported_direct", "Supported, inference": "supported_inferred",
            "Insufficient support": "unsupported", "Needs review": "review"}
COLUMNS = ("Pilot ID", "Bank Q #", "Sample group", "Question", "Choices", "Draft status", "Book answer",
           "PDF pages", "Reason / proof", "Review decision", "Reviewer notes", "Book chapter", "Canonical ID")
EVIDENCE = ("Pilot ID", "Bank Q #", "PDF page", "Reading lines", "Place in the PDF", "Use", "Textbook excerpt")
FIELDS = ("input_file", "original_question_id", "gold_status", "answer_given_by_book",
          "chapter_path", "physical_pdf_pages", "line_or_quote", "last_necessary_pdf_page", "last_necessary_line",
          "form", "reviewer", "decision_note", "necessary_pdf_pages")


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_sheet(book, title):
    workbook = ElementTree.fromstring(book.read("xl/workbook.xml"))
    sheet = next((s for s in workbook.findall("x:sheets/x:sheet", NS) if s.attrib["name"] == title), None)
    if sheet is None:
        raise ValueError(f"The review workbook requires a {title!r} sheet.")
    links = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
    link = next((x for x in links if x.attrib["Id"] == sheet.attrib[REL]), None)
    if link is None or link.attrib.get("TargetMode") == "External":
        raise ValueError("A review sheet must be stored inside the workbook.")
    target = link.attrib["Target"].lstrip("/")
    name = PurePosixPath(target) if target.startswith("xl/") else PurePosixPath("xl") / target
    if ".." in name.parts:
        raise ValueError("Invalid worksheet path.")
    strings = []
    if "xl/sharedStrings.xml" in book.namelist():
        shared = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
        strings = ["".join(text.text or "" for text in item.findall(".//x:t", NS)) for item in shared]
    declared = ElementTree.fromstring(book.read(name.as_posix()))
    rows = []
    for row in declared.findall("x:sheetData/x:row", NS):
        cells = {}
        for cell in row.findall("x:c", NS):
            address = cell.attrib["r"]
            col = re.sub(r"\d+", "", address)
            value = cell.findtext("x:v", "", NS)
            if cell.attrib.get("t") == "s":
                value = strings[int(value)]
            if cell.attrib.get("t") == "inlineStr":
                value = "".join(x.text or "" for x in cell.findall(".//x:t", NS))
            cells[col] = value
        rows.append(cells)
    return rows


def table_rows(rows, columns):
    header = next((i for i, row in enumerate(rows) if set(columns) <= set(row.values())), None)
    if header is None:
        raise ValueError("The review workbook table layout could not be identified.")
    lookup = {label: letter for letter, label in rows[header].items() if label in columns}
    return [{key: row.get(lookup[key], "") for key in columns}
            for row in rows[header + 1:] if re.fullmatch(r"A\d{2}", row.get(lookup["Pilot ID"], ""))]


def original_questions(bank):
    _, parsed = parse_banks([bank])
    by_number = {q.representative.original_number: q for q in parsed.questions}
    if len(by_number) != len(parsed.questions):
        raise ValueError("The question bank has ambiguous canonical numbering.")
    return by_number


def clean_sample(questions):
    return {"questions": [
        {"questionNumber": q.representative.original_number, "question": q.representative.stem,
         "options": [o.text for o in q.options], "sourceLabels": list(q.representative.labels)}
        for q in questions
    ]}


def sample_choices(q):
    return "\n".join(f"{opt.label}. {opt.text}" for opt in q.options)


def freeze(workbook, book, bank, output, reviewer, *, approve_all=False):
    reviewer = reviewer.strip()
    if not reviewer:
        raise ValueError("Record the reviewer who approved this set.")
    with ZipFile(workbook) as archive:
        review = table_rows(read_sheet(archive, "Review"), COLUMNS)
        evidence_sheet = read_sheet(archive, "Evidence")
        evidence = table_rows(evidence_sheet, EVIDENCE)
    expected_digest = next((r.get("C", "") for r in evidence_sheet if r.get("A") == "PDF SHA-256"), "")
    if not SHA.fullmatch(expected_digest) or file_hash(book) != expected_digest:
        raise ValueError("The selected book does not match the reviewed workbook.")
    if len(review) != SIZE or len({r["Pilot ID"] for r in review}) != SIZE:
        raise ValueError("The review workbook must contain exactly 30 unique pilot rows.")
    proof_by_id = defaultdict(list)
    for row in evidence:
        proof_by_id[row["Pilot ID"]].append(row)
    known = original_questions(bank)
    source = extract_book(book, expected_hash=expected_digest)
    spans = {(span.position.page, span.position.line_rank): span for span in source.spans if span.eligible}
    selected, gold = [], []
    for row in review:
        number = row["Bank Q #"]
        q = known.get(number)
        if (q is None or q.id != row["Canonical ID"] or row["Question"] != q.representative.stem or
                row["Choices"].replace("\r\n", "\n") != sample_choices(q)):
            raise ValueError(f"Question {number} differs from the sanitized source. Review its identity before scoring.")
        choice = row["Review decision"].strip()
        if choice not in {"Approve", "Disputed"} and (choice or not approve_all):
            raise ValueError(f"Question {number} still needs an explicit reviewer decision.")
        if row["Draft status"] not in STATUSES or (choice == "Disputed" and not row["Reviewer notes"].strip()):
            raise ValueError(f"Question {number} requires a valid status or a reason for the dispute.")
        status = "disputed" if choice == "Disputed" else STATUSES[row["Draft status"]]
        answer = ""
        last_page = last_line = ""
        quote = ""
        necessary_pages = ""
        if status.startswith("supported_"):
            option = next((o for o in q.options if f"{o.label}. {o.text}" == row["Book answer"]), None)
            refs = [r for r in proof_by_id[row["Pilot ID"]] if r["Use"] == "Necessary evidence"]
            if option is None or not refs or not row["Book chapter"]:
                raise ValueError(f"Question {number} needs a valid source option, proof and chapter.")
            answer = option.text
            ends = []
            for ref in refs:
                page = int(ref["PDF page"])
                for line in ref["Textbook excerpt"].splitlines():
                    match = re.fullmatch(r"L(\d+)\s+(.+)", line)
                    span = spans.get((page, int(match[1]))) if match else None
                    if not span or normalize(match[2]) != normalize(span.text):
                        raise ValueError(f"Question {number} has an invalid or mismatched source citation.")
                    ends.append((page, int(match[1]), match[2]))
            if not ends:
                raise ValueError(f"Question {number} has no verifiable source quotation.")
            last_page, last_line, quote = max(ends, key=lambda item: item[:2])
            necessary_pages = ",".join(str(page) for page in sorted({page for page, _, _ in ends}))
        elif status != "disputed" and row["Book answer"]:
            raise ValueError(f"Question {number} has a choice despite its non-supported label.")
        selected.append(q)
        gold.append(dict(zip(FIELDS, (BANK_NAME, number, status, answer, row["Book chapter"], row["PDF pages"],
                                     quote, last_page, last_line, row["Sample group"], reviewer,
                                     row["Reviewer notes"] or row["Reason / proof"], necessary_pages))))
    if len({q.id for q in selected}) != SIZE:
        raise ValueError("The reviewed questions must be distinct canonical records.")
    ordered = sorted(selected, key=lambda q: q.representative.ordinal)
    output.mkdir(parents=True, exist_ok=False)
    blind = output / "blind"
    blind.mkdir()
    safe = blind / BANK_NAME
    write_json(safe, clean_sample(ordered))
    projected = original_questions(safe)
    if {q.id for q in projected.values()} != {q.id for q in ordered}:
        raise ValueError("The blind projection changed canonical question identities.")
    review_file = output / "gold.csv"
    with review_file.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(gold)
    manifest = {
        "format": 1,
        "book_sha256": expected_digest,
        "safe_bank_sha256": file_hash(safe),
        "case_ids": [q.id for q in ordered],
        "approval": {"reviewer": reviewer, "approved_at": datetime.now(timezone.utc).isoformat(),
                     "workbook_sha256": file_hash(workbook)},
    }
    write_json(blind / "approved.json", manifest)
    write_json(output / "review_receipt.json",
               {"gold_sha256": file_hash(review_file), "approved_manifest_sha256": file_hash(blind / "approved.json")})
    return manifest


def validate_projection(book, safe, approved):
    approved = json.loads(Path(approved).read_text(encoding="utf-8"))
    if not isinstance(approved, dict) or set(approved) != {
        "format", "book_sha256", "safe_bank_sha256", "case_ids", "approval"
    } or approved["format"] != 1:
        raise ValueError("The approved manifest has unexpected fields.")
    signoff = approved["approval"]
    if not isinstance(signoff, dict) or set(signoff) != {"reviewer", "approved_at", "workbook_sha256"}:
        raise ValueError("The review approval record is incomplete.")
    if not isinstance(signoff["reviewer"], str) or not signoff["reviewer"].strip() or not SHA.fullmatch(signoff["workbook_sha256"]):
        raise ValueError("The review approval requires a reviewer and workbook digest.")
    approved_date = datetime.fromisoformat(signoff["approved_at"])
    if approved_date.tzinfo is None:
        raise ValueError("The approval timestamp requires a timezone.")
    if file_hash(book) != approved["book_sha256"] or file_hash(safe) != approved["safe_bank_sha256"]:
        raise ValueError("The evaluation inputs differ from the approved set.")
    payload = json.loads(safe.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or set(payload) != {"questions"} or not isinstance(payload["questions"], list):
        raise ValueError("Provide the question-only bank emitted by pilot_inputs.py.")
    for row in payload["questions"]:
        if not isinstance(row, dict) or set(row) != {"questionNumber", "question", "options", "sourceLabels"}:
            raise ValueError("The model bank contains unapproved input fields.")
    ids = approved["case_ids"]
    projected = list(original_questions(safe).values())
    if (not isinstance(ids, list) or len(ids) != SIZE or any(not isinstance(i, str) or not CASE_ID.fullmatch(i) for i in ids)
            or len(set(ids)) != SIZE or len(payload["questions"]) != SIZE or [q.id for q in projected] != ids):
        raise ValueError("The blind bank must contain the 30 locked canonical questions in original import order.")
    return approved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--book", type=Path, required=True)
    parser.add_argument("--bank", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reviewer", required=True)
    parser.add_argument("--approve-all", action="store_true", help="Record explicit approval of unmarked rows")
    args = parser.parse_args()
    manifest = freeze(args.workbook, args.book, args.bank, args.output, args.reviewer, approve_all=args.approve_all)
    print(f"Locked {len(manifest['case_ids'])} reviewed questions.")


if __name__ == "__main__":
    main()
