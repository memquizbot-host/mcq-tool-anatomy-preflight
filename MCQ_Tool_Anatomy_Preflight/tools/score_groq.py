"""Score the completed Groq benchmark against the separately held review."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.domain import file_hash
from tools.benchmark_groq import PHASES, prepared_input, qwen_rows
from tools.pilot_inputs import SIZE


def load_predictions(path, cases, expected_hash):
    if file_hash(path) != expected_hash:
        raise ValueError("Prediction rows differ from the completed run receipt.")
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    if [(row["id"], row["number"]) for row in cases] != [(row["id"], row["number"]) for row in rows]:
        raise ValueError("The prediction cohort does not match the prepared cases.")
    for case, row in zip(cases, rows, strict=True):
        page_by_span = {ref["id"]: ref["page"] for ref in case["citations"].values()}
        if not page_by_span.keys() >= set(row["citations"]) or row["pages"] != sorted({page_by_span[s] for s in row["citations"]}):
            raise ValueError("A prediction cites a span outside its supplied textbook passages.")
    return {row["number"]: row for row in rows}


def compute(rows, reference):
    counts = Counter()
    correct_numbers = set()
    for number, row in rows.items():
        gold = reference[number]
        if gold["gold_status"] == "unsupported":
            counts["unsupported"] += 1
            counts["exclusions"] += row["status"] == "insufficient" and row["choice"] is None
            counts["unsupported_answers"] += row["status"] == "answer"
        else:
            counts["supported"] += 1
            correct = row["status"] == "answer" and row["choice"] == gold["choice"]
            expected = sorted(int(page) for page in gold["necessary_pdf_pages"].split(","))
            pages = row["status"] == "answer" and row["pages"] == expected
            counts["correct"] += correct
            counts["pages"] += pages
            counts["joint"] += correct and pages
            if correct:
                correct_numbers.add(number)
        counts["pending"] += row["status"] == "pending"
    return counts, correct_numbers


def result_text(row):
    if row is None:
        return "n/a"
    if row["status"] != "answer":
        return row["status"].capitalize()
    pages = ", ".join(map(str, row["pages"])) or "none"
    return f"{chr(ord('A') + row['choice'])} ({pages})"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--prepared", "--results", "--gold", "--review-receipt", "--qwen-report", "--report"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    prepared = prepared_input(args.prepared)
    receipt = json.loads((args.results / "run.json").read_text(encoding="utf-8"))
    if receipt["settings"]["prepared_sha256"] != file_hash(args.prepared) or [(item["name"], item["cases"]) for item in receipt["phases"]] != list(PHASES):
        raise ValueError("Complete both Groq phases before scoring.")
    reviewed = json.loads(args.review_receipt.read_text(encoding="utf-8"))
    if reviewed["gold_sha256"] != file_hash(args.gold) or file_hash(args.qwen_report) != prepared["metadata"]["qwen_report_sha256"]:
        raise ValueError("The scoring files differ from the approved reference or Qwen baseline.")
    with args.gold.open(newline="", encoding="utf-8") as stream:
        reference = {row["original_question_id"]: row for row in csv.DictReader(stream)}
    qwen = qwen_rows(args.qwen_report)
    cases = {row["number"]: row for row in prepared["retrieved"]}
    if len(reference) != SIZE or set(reference) != set(cases) or set(qwen) != set(cases):
        raise ValueError("The reference, predictions and Qwen baseline must contain the same 30 cases.")
    for number, row in reference.items():
        options = cases[number]["payload"]["options"]
        row["choice"] = options.index(row["answer_given_by_book"]) if row["gold_status"].startswith("supported_") else None
    predictions = {phase["name"]: load_predictions(args.results / (phase["name"] + ".jsonl"),
                                                    prepared[phase["name"]], phase["sha256"])
                   for phase in receipt["phases"]}
    if set(predictions["approved"]) != {number for number, row in reference.items() if row["gold_status"].startswith("supported_")}:
        raise ValueError("The approved passages condition must contain the same 25 supported questions.")
    scores = {"Qwen 7B / retrieved": compute(qwen, reference),
              "GPT-OSS 120B / retrieved": compute(predictions["retrieved"], reference),
              "GPT-OSS 120B / approved": compute(predictions["approved"], reference)}
    report = ["# Groq Anatomy benchmark", "", "1 December 2026", "",
              "Groq `openai/gpt-oss-120b` ran first on the 30-case retrieved condition and then on the same 25 supported questions with approved book passages. The reviewed workbook and the legacy answer fields were kept outside the API requests.",
              "", "| Model and evidence condition | Correct options / supported | Correct exclusions / unsupported | Exact PDF page sets / supported | Correct option and pages | Request time |",
              "|---|---:|---:|---:|---:|---:|"]
    prior_timing = re.search(r"^\| Qwen2\.5 7B Instruct Q4_K_M \| (?:[^|]*\|){4}\s*([\d,.]+) s \(",
                             args.qwen_report.read_text(encoding="utf-8"), re.M)
    if prior_timing is None:
        raise ValueError("The Qwen report must include the measured model time.")
    times = [float(prior_timing[1].replace(",", "")), *(phase["seconds"] for phase in receipt["phases"])]
    for (name, (counts, _)), seconds in zip(scores.items(), times, strict=True):
        n = counts["supported"]
        exclusions = f"{counts['exclusions']}/{counts['unsupported']}" if counts["unsupported"] else "n/a"
        report.append(f"| {name} | {counts['correct']}/{n} | {exclusions} | {counts['pages']}/{n} | {counts['joint']}/{n} | {seconds:.2f} s |")

    _, before = scores["Qwen 7B / retrieved"]
    _, middle = scores["GPT-OSS 120B / retrieved"]
    _, after = scores["GPT-OSS 120B / approved"]
    report.extend(["", "## Paired changes in correct choices", "",
                   "| Comparison on the same 25 supported questions | Wrong to right | Right to wrong | Net |",
                   "|---|---:|---:|---:|"])
    for name, initial, later in (("Change model with retrieved passages", before, middle), ("Change passages with GPT-OSS 120B", middle, after)):
        report.append(f"| {name} | {len(later-initial)} | {len(initial-later)} | {len(later)-len(initial):+d} |")

    approved_cases = {row["number"]: row for row in prepared["approved"]}
    span_matches = page_matches = 0
    for number, sample in approved_cases.items():
        required = sample["citations"].values()
        supplied = cases[number]["citations"].values()
        span_matches += {row["id"] for row in required} <= {row["id"] for row in supplied}
        page_matches += {row["page"] for row in required} <= {row["page"] for row in supplied}
    report.extend(["", f"Retrieved passages contained every approved line for {span_matches}/25 questions and covered every approved physical PDF page for {page_matches}/25.",
                   "", "## Timing and input controls", "",
                   "The original short-answer system instructions, option order and citation label convention were reused. The wider retrieval was replayed with the same book, question-only bank and pinned local embedding and reranking assets. All 30 reconstructed contexts included the citation pages recorded by Qwen 7B. The prior report records pages and choices, so the replay check uses these observations and the pinned retrieval configuration.",
                   "The API request contained the question and options and book excerpts labeled for citation. File names, PDF page numbers, review fields and the two reference answer sets stayed local. The approved condition used only verified workbook lines marked Necessary evidence. The provider used the same temperature, seed, reasoning effort and completion budget for both API cohorts.",
                   f"Replay setup and retrieval took {prepared['metadata']['retrieval_seconds']:.2f} seconds locally. API request times include quota waits and exclude passage preparation. The previous Qwen measurement used a local CPU and includes its recorded retries.", "",
                   "| Groq phase | Cases | Pending | Time in quota waits | Input tokens | Output tokens |", "|---|---:|---:|---:|---:|---:|"])
    for phase in receipt["phases"]:
        rows = predictions[phase["name"]].values()
        token_total = Counter()
        for row in rows:
            token_total.update(row["tokens"])
        report.append(f"| {phase['name']} | {phase['cases']} | {phase['statuses'].get('pending',0)} | {phase['quota_wait_seconds']:.2f} s | {token_total['prompt_tokens']} | {token_total['completion_tokens']} |")
    report.extend(["", "Exact citation agreement requires all and only the necessary physical PDF pages in the approved record for that case. A correct option and a correct page set are scored independently. The approved-passages condition measures this sample with the evidence supplied by a reviewer and covers only supported cases.",
                   "", "## Case audit", "", "| Pilot ID | Bank number | Reviewed result | Necessary pages | Qwen 7B | Groq retrieved | Groq approved |", "|---|---:|---|---|---|---|---|"])
    for number, qwen_row in sorted(qwen.items(), key=lambda item: item[1]["pilot"]):
        gold = reference[number]
        label = chr(ord("A") + gold["choice"]) if gold["choice"] is not None else "Insufficient support"
        values = [qwen_row["pilot"], number, label, gold["necessary_pdf_pages"] or "none", result_text(qwen_row),
                  result_text(predictions["retrieved"][number]), result_text(predictions["approved"].get(number))]
        report.append("| " + " | ".join(values) + " |")
    report.extend(["", "## Reproduction", "",
                   f"- Book SHA-256 `{prepared['metadata']['book_sha256']}`",
                   f"- Question-only bank SHA-256 `{prepared['metadata']['bank_sha256']}`",
                   f"- Workbook SHA-256 `{prepared['metadata']['workbook_sha256']}`",
                   f"- Prepared cohort SHA-256 `{receipt['settings']['prepared_sha256']}`",
                   f"- Model `{receipt['settings']['model']}` with reasoning effort `{receipt['settings']['reasoning_effort']}` and completion cap `{receipt['settings']['max_completion_tokens']}`",
                   "", "[Groq model](https://console.groq.com/docs/model/openai/gpt-oss-120b) · [Groq rate limits](https://console.groq.com/docs/rate-limits)", ""])
    args.report.write_text("\n".join(report), encoding="utf-8")
    for name, (counts, _) in scores.items():
        print(name, dict(counts))
    print("Coverage", span_matches, page_matches)
    print("Timing", times)


if __name__ == "__main__":
    main()
