"""Compare completed decisions with separately adjudicated private labels."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from itertools import combinations
import json
from math import sqrt
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.domain import Status
from mcqdesk.export import snapshot_report
from mcqdesk.proof import VERIFIED
from mcqdesk.store import Project


def ratio(success, total):
    if not total:
        return {"success": success, "n": total, "rate": None, "wilson95": None}
    z = 1.96
    rate = success / total
    den = 1 + z ** 2 / total
    center = (rate + z ** 2 / (2 * total)) / den
    width = z * sqrt(rate * (1 - rate) / total + z ** 2 / (4 * total * total)) / den
    return {"success": success, "n": total, "rate": rate, "wilson95": [max(0, center - width), min(1, center + width)]}


def evaluate(sidecar, platform, gold):
    paths = {span["id"]: span for span in sidecar["spans"]}
    questions = {}
    for record in sidecar["questions"]:
        for occurrence in record["occurrenceList"]:
            key = (occurrence["file"], occurrence["originalNumber"])
            rows = questions.setdefault(key, {})
            rows[record["id"]] = record
    results = Counter()
    matrix = Counter()
    coverage = Counter()
    cases = []
    page_checks = []
    positions = []
    used = set()
    labeled = set()
    for row in gold:
        key = row["input_file"], row["original_question_id"]
        label = row["gold_status"].strip()
        if label in {"disputed", "unreviewable", ""}:
            results[label or "unlabeled"] += 1
            continue
        if label not in {Status.DIRECT, Status.INFERRED, Status.REVIEW, Status.UNSUPPORTED} or not row.get("reviewer", "").strip():
            raise ValueError("Every determinate gold case needs a reviewed status and reviewer.")
        matches = questions.get(key, {})
        record = next(iter(matches.values())) if len(matches) == 1 else None
        if key in labeled or (record is not None and record["id"] in used):
            results["duplicateLabel"] += 1
            continue
        labeled.add(key)
        expected_supported = label in VERIFIED
        coverage[label] += 1
        if row.get("form"):
            coverage["form/" + row["form"]] += 1
        results["expectedSupported"] += expected_supported
        results["expectedUnsupported"] += label == Status.UNSUPPORTED
        reference = row.get("necessary_pdf_pages", "").strip()
        if expected_supported and reference:
            expected_pages = sorted({int(page) for page in reference.split(",")})
            if expected_pages[0] < 1:
                raise ValueError("The reviewed physical PDF pages must be positive.")
            results["expectedPageSets"] += 1
            proof = (record or {}).get("proof") or {}
            necessary = proof.get("necessarySpanIds", []) if record and record["status"] in VERIFIED else []
            actual_pages = sorted({paths[span_id]["page"] for span_id in necessary if span_id in paths})
            page_match = bool(necessary and all(span_id in paths for span_id in necessary) and expected_pages == actual_pages)
            results["reportedPageSets"] += bool(actual_pages)
            results["matchedPageSets"] += page_match
            page_checks.append({"file": key[0], "inputId": key[1], "expectedPages": expected_pages,
                                "citedPages": actual_pages, "match": page_match})
        if record is None:
            cases.append({"file": key[0], "inputId": key[1], "issue": "missing or ambiguous occurrence"})
            results["unmatched"] += 1
            continue
        used.add(record["id"])
        actual = record["status"]
        actual_supported = actual in VERIFIED
        matrix[f"{'supported' if expected_supported else 'other'}__{'supported' if actual_supported else 'other'}"] += 1
        results["actualSupported"] += actual_supported
        results["trueSupported"] += expected_supported and actual_supported
        entry = platform["questions"][record["platformIndex"] - 1] if record["platformIndex"] else None
        answer = entry and entry["correctAnswerText"] == row["answer_given_by_book"]
        results["rightAnswer"] += bool(expected_supported and actual_supported and answer)
        correct_exclusion = label == Status.UNSUPPORTED and actual == Status.UNSUPPORTED and entry is None
        results["rightExclusion"] += correct_exclusion
        anchor = record.get("anchor")
        target_page = row.get("last_necessary_pdf_page", "").strip()
        target_line = row.get("last_necessary_line", "").strip()
        if expected_supported and actual_supported and target_page:
            results["citedEvaluable"] += 1
            correct = anchor and anchor["page"] == int(target_page) and (
                not target_line or anchor["lineRank"] == int(target_line))
            results["citedCorrect"] += bool(correct)
        proof = record.get("proof")
        quote = row.get("line_or_quote", "").strip().casefold()
        if expected_supported and actual_supported and quote and proof:
            results["quoteEvaluable"] += 1
            source = " ".join(" ".join(paths[id]["excerpt"].casefold().split())
                              for id in proof["necessarySpanIds"] if id in paths)
            results["quoteMatched"] += " ".join(quote.split()) in source
        chapter = row.get("chapter_path", "").strip()
        if expected_supported and actual_supported and chapter:
            results["chapterEvaluable"] += 1
            results["chapterCorrect"] += record["chapterPath"] == [part.strip() for part in re.split(r"[>›]", chapter)]
        if target_page and target_line and anchor and actual_supported and expected_supported:
            positions.append(((int(target_page), int(target_line), record["importOrdinal"]),
                              (anchor["page"], anchor["lineRank"], record["importOrdinal"])))
        if expected_supported != actual_supported or actual_supported and not answer:
            issue = "unexpected automatic support" if not expected_supported else (
                "wrong answer" if actual_supported else "pending" if actual == Status.PENDING else "support not established")
            cases.append({"file": key[0], "inputId": key[1], "canonicalId": record["id"], "issue": issue,
                          "status": actual, "reasons": record["reasons"]})
        elif label == Status.UNSUPPORTED and not correct_exclusion:
            cases.append({"file": key[0], "inputId": key[1], "canonicalId": record["id"],
                          "issue": "exclusion not established", "status": actual, "reasons": record["reasons"]})
    ordering = [(a < b) == (x < y) for (a, x), (b, y) in combinations(positions, 2)]
    return {"labelCoverage": dict(coverage), "confusionMatrix": dict(matrix), "counts": dict(results), "cases": cases,
            "supportedAnswerAccuracy": ratio(results["rightAnswer"], results["expectedSupported"]),
            "correctExclusions": ratio(results["rightExclusion"], results["expectedUnsupported"]),
            "citationPageAccuracy": ratio(results["matchedPageSets"], results["expectedPageSets"]),
            "citationPageCoverage": ratio(results["reportedPageSets"], results["expectedPageSets"]),
            "citationPageChecks": page_checks,
            "conditionalCorrectAnswers": ratio(results["rightAnswer"], results["actualSupported"]),
            "supportRecall": ratio(results["trueSupported"], results["expectedSupported"]),
            "anchorValidity": ratio(results["citedCorrect"], results["citedEvaluable"]),
            "goldExcerptMatch": ratio(results["quoteMatched"], results["quoteEvaluable"]),
            "outlinePath": ratio(results["chapterCorrect"], results["chapterEvaluable"]),
            "pairwiseOrder": ratio(sum(ordering), len(ordering)),
            "limitations": ["Citation page accuracy is exact agreement with reviewed necessary physical PDF pages.",
                            "Gold excerpts check citation overlap. Review full proof adequacy independently.",
                            "Assign extraction, retrieval or verification root causes during adjudication."]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--gold", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = snapshot_report(Project(args.project).snapshot())
    with args.gold.open(encoding="utf-8-sig", newline="") as file:
        metrics = evaluate(report.sidecar, report.platform, csv.DictReader(file))
    args.output.write_text(json.dumps(metrics, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
