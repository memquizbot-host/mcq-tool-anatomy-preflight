"""Prepare two blind Anatomy cohorts and run the optional Groq benchmark."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import sys
from time import perf_counter
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.bank import normalize
from mcqdesk.domain import digest, file_hash
from mcqdesk.groq_provider import GroqEndpoint, GroqError, MAX_COMPLETION_TOKENS, MODEL, REASONING_EFFORT
from mcqdesk.local_models import ModelPack, engines
from mcqdesk.proof import Evidence
from mcqdesk.retrieval import ContextLimit, DenseIndex
from mcqdesk.short_answer import INSTRUCTION, external_question
from mcqdesk.store import Project
from mcqdesk.workflow import ProjectData
from tools.compare_grounded_answers import answer, question_input
from tools.compare_pilot_models import fingerprints, read_candidates
from tools.pilot_inputs import CASE_ID, EVIDENCE, read_sheet, table_rows, validate_projection, write_json

PHASES = (("retrieved", 30), ("approved", 25))
REVIEW_FIELDS = ("Pilot ID", "Bank Q #", "Draft status", "Review decision", "Canonical ID")


def qwen_rows(report):
    rows = {}
    for line in Path(report).read_text(encoding="utf-8").splitlines():
        if not re.match(r"^\| A\d{2} \|", line):
            continue
        pilot_id, number, _, _, _, result = [cell.strip() for cell in line[1:-1].split("|")]
        match = re.fullmatch(r"([A-Z]) \(([\d, ]*)\)", result)
        if not match:
            raise ValueError("The Qwen 7B report needs an explicit answer and observed citation pages for each row.")
        pages = sorted({int(page) for page in match[2].split(",") if page.strip()})
        if number in rows:
            raise ValueError("Duplicate original number in the Qwen report.")
        rows[number] = {"pilot": pilot_id, "status": "answer", "choice": ord(match[1]) - ord("A"), "pages": pages}
    if len(rows) != 30:
        raise ValueError("The Qwen 7B comparison requires the 30-case measured report.")
    return rows


def approved_cases(path, signoff, data):
    if file_hash(path) != signoff["approval"]["workbook_sha256"]:
        raise ValueError("The workbook differs from the approved reference.")
    with ZipFile(path) as workbook:
        review = table_rows(read_sheet(workbook, "Review"), REVIEW_FIELDS)
        parts = table_rows(read_sheet(workbook, "Evidence"), EVIDENCE)
    if len(review) != 30 or any(row["Review decision"] != "Approve" for row in review):
        raise ValueError("The benchmark requires 30 approved decisions.")
    rows = {row["Canonical ID"]: row for row in review}
    if set(rows) != set(signoff["case_ids"]):
        raise ValueError("The reviewed reference and the question-only bank do not match.")
    sources = {(span.position.page, span.position.line_rank): span for span in data.book.spans if span.eligible}
    proof = defaultdict(dict)
    for part in parts:
        if part["Use"] != "Necessary evidence":
            continue
        page = int(part["PDF page"])
        for quote in part["Textbook excerpt"].splitlines():
            match = re.fullmatch(r"L(\d+)\s+(.+)", quote)
            position = (page, int(match[1])) if match else None
            span = sources.get(position)
            if span is None or normalize(span.text) != normalize(match[2]):
                raise ValueError("An approved evidence line does not match the benchmark book layout.")
            proof[part["Pilot ID"]][position] = span
    selected = []
    for question in data.questions:
        row = rows[question.id]
        if row["Draft status"] == "Insufficient support":
            continue
        if row["Draft status"] not in {"Supported, direct", "Supported, inference"} or row["Bank Q #"] != question.representative.original_number:
            raise ValueError("An approved row has an unexpected decision or original number.")
        spans = proof[row["Pilot ID"]]
        if not spans:
            raise ValueError("An approved supported case lacks necessary evidence.")
        passages = {f"S{i}": {"id": span.id, "page": span.position.page, "text": span.text}
                    for i, (_, span) in enumerate(sorted(spans.items()), 1)}
        payload = {**question.solver_input(), "bookSpans": [{"id": name, "text": span["text"]} for name, span in passages.items()]}
        selected.append(case_record(question, payload, passages))
    if len(selected) != 25:
        raise ValueError("The approved evidence cohort requires exactly 25 supported cases.")
    return selected


def case_record(question, payload, passages):
    return {"id": question.id, "number": question.representative.original_number,
            "payload": external_question(payload),
            "citations": {alias: {"id": span["id"], "page": span["page"]} for alias, span in passages.items()}}


def prepare(args):
    signoff = validate_projection(args.book, args.bank, args.approved)
    project = Project(args.layout_project)
    data = ProjectData.load(project.snapshot(include_outcomes=False))
    if data.book.sha256 != signoff["book_sha256"] or [q.id for q in data.questions] != signoff["case_ids"]:
        raise ValueError("The layout project does not match the locked book and sample.")
    reviewed = approved_cases(args.workbook, signoff, data)
    baseline = qwen_rows(args.qwen_report)
    pack = ModelPack.load(args.retrieval_pack)
    pins = read_candidates()
    config = fingerprints(pack, pins["candidates"][0], pins["shared"])
    evidence = Evidence(data.book)
    retrieved = []
    started = perf_counter()
    with engines(pack) as (encoder, reranker, _):
        index = DenseIndex(evidence, encoder, reranker=reranker, index_folder=project.root / "index")
        budget = min(13_500, max(4700, (pack.context - 2200) * 3))
        for i, question in enumerate(data.questions, 1):
            selection = index.choose(question, wide=True, budget=budget)
            case = case_record(question, *question_input(evidence, question, selection))
            pages = {span["page"] for span in case["citations"].values()}
            if not pages.issuperset(baseline[case["number"]]["pages"]):
                raise ValueError("Replayed retrieval does not contain all the recorded Qwen 7B citation pages.")
            retrieved.append(case)
            if i % 5 == 0:
                print(f"Replayed retrieval {i}/30", flush=True)
    metadata = {"book_sha256": signoff["book_sha256"], "bank_sha256": signoff["safe_bank_sha256"],
                "workbook_sha256": signoff["approval"]["workbook_sha256"], "qwen_report_sha256": file_hash(args.qwen_report),
                "instruction_sha256": digest(INSTRUCTION), "retrieval_seconds": perf_counter() - started,
                "retrieval_pack": config, "book_pages": len(data.book.pages), "book_spans": len(data.book.spans)}
    if args.output.exists():
        raise ValueError("Choose a new prepared input file.")
    write_json(args.output, {"format": 1, "metadata": metadata, "retrieved": retrieved, "approved": reviewed})
    print("Prepared 30 retrieved cases and 25 approved-evidence cases without answers.", flush=True)


def prepared_input(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("format") != 1 or data["metadata"]["instruction_sha256"] != digest(INSTRUCTION):
        raise ValueError("The input file does not match the current short-answer benchmark.")
    for name, total in PHASES:
        ids = [row["id"] for row in data[name]]
        if len(ids) != total or len(set(ids)) != total or not all(CASE_ID.fullmatch(i) for i in ids):
            raise ValueError(f"The {name} cohort has an invalid number of unique cases.")
    prior = {row["id"]: row for row in data["retrieved"]}
    for row in data["approved"]:
        source = prior[row["id"]]
        if row["number"] != source["number"] or any(row["payload"][k] != source["payload"][k] for k in ("stem", "options")):
            raise ValueError("The two evidence conditions must use identical questions and choices.")
    return data


def run(args):
    data = prepared_input(args.prepared)
    provider = GroqEndpoint()
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = args.output / "run.json"
    settings = {"prepared_sha256": file_hash(args.prepared), "model": MODEL, "reasoning_effort": REASONING_EFFORT,
                "max_completion_tokens": MAX_COMPLETION_TOKENS, "instruction_sha256": digest(INSTRUCTION)}
    if receipt.exists():
        previous = json.loads(receipt.read_text(encoding="utf-8"))
        if previous["settings"] != settings:
            raise ValueError("Saved predictions belong to different inputs or model settings.")
    else:
        if any((args.output / (name + ".jsonl")).exists() for name, _ in PHASES):
            raise ValueError("The output folder already contains predictions without a run receipt.")
        write_json(receipt, {"settings": settings, "phases": []})
    metrics = []
    for name, total in PHASES:
        cases = data[name]
        path = args.output / (name + ".jsonl")
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
        if [(row["id"], row["number"]) for row in rows] != [(row["id"], row["number"]) for row in cases[:len(rows)]]:
            raise ValueError("The checkpoint does not match the locked question order.")
        with path.open("a", encoding="utf-8") as stream:
            for i, case in enumerate(cases[len(rows):], len(rows) + 1):
                started, previous_wait = perf_counter(), provider.wait_seconds
                try:
                    prediction = answer(provider, case["payload"], case["citations"])
                except (ContextLimit, KeyError, IndexError, TypeError, ValueError) as error:
                    prediction = {"status": "pending", "choice": None, "pages": [], "citations": [], "tokens": {},
                                  "error": type(error).__name__}
                usage = prediction["tokens"]
                prediction["tokens"] = {k: v for k, v in usage.items() if k in {"prompt_tokens", "completion_tokens", "total_tokens"}
                                        and type(v) is int}
                timing = {"seconds": perf_counter() - started, "quota_wait_seconds": provider.wait_seconds - previous_wait}
                row = {"id": case["id"], "number": case["number"], **prediction, **timing}
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                stream.flush()
                rows.append(row)
                print(f"{name} {i}/{total} {row['status']} {row['seconds']:.2f}s", flush=True)
        metrics.append({"name": name, "cases": len(rows), "seconds": sum(row["seconds"] for row in rows),
                        "quota_wait_seconds": sum(row["quota_wait_seconds"] for row in rows),
                        "statuses": dict(Counter(row["status"] for row in rows)), "sha256": file_hash(path)})
        write_json(receipt, {"settings": settings, "phases": metrics, "rate_limits": provider.rate_limits})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    build = commands.add_parser("prepare", help="Locally prepare the two question and passage sets")
    for flag in ("--book", "--bank", "--approved", "--workbook", "--layout-project", "--retrieval-pack", "--qwen-report", "--output"):
        build.add_argument(flag, type=Path, required=True)
    build.set_defaults(action=prepare)
    cloud = commands.add_parser("run", help="Send the two prepared cohorts to Groq in order")
    cloud.add_argument("--prepared", type=Path, required=True)
    cloud.add_argument("--output", type=Path, required=True)
    cloud.set_defaults(action=run)
    args = parser.parse_args()
    try:
        args.action(args)
    except (GroqError, OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
