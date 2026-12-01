"""Offline synthetic capacity benchmark. Fixture models are deliberately not accuracy proxies."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pypdf import PdfWriter
from reportlab.pdfgen.canvas import Canvas

from mcqdesk.analysis import AnalysisEngine
from mcqdesk.domain import Reason, Status
from mcqdesk.fixture_provider import FixtureProvider
from mcqdesk.fixture_search import FixtureEncoder, FixtureReranker
from mcqdesk.proof import Evidence, VERIFIED
from mcqdesk.retrieval import DenseIndex, words
from mcqdesk.store import Project
from mcqdesk.workflow import ProjectData, import_sources


class SyntheticAssessor:
    identity = "synthetic-assessor/1"

    def propose(self, payload):
        return FixtureProvider._response(payload, "candidate")

    def verify(self, payload):
        return FixtureProvider._response(payload, "verified")


def make_inputs(root, pages, questions):
    fixtures = ROOT / "tests" / "fixtures"
    filler = root / "filler.pdf"
    paper = Canvas(str(filler), invariant=1)
    for page in range(pages - 4):
        for row in range(14):
            paper.drawString(50, 745 - 25 * row,
                             f"Reference {page + 5:03d}.{row + 1:02d}: Archive ledgers record shipments by quarter.")
        paper.showPage()
    paper.save()
    book = root / "benchmark_book.pdf"
    writer = PdfWriter()
    writer.append(fixtures / "synthetic_book.pdf")
    writer.append(filler)
    writer.write(book)
    bank = root / "benchmark_bank.txt"
    lines = []
    for i in range(questions):
        if i % 10 < 3:
            lines.extend((f"{i + 1}. For record {i + 1}, what shuts the apparatus off?",
                          "A. Copper latch", "B. Moss label"))
        else:
            lines.extend((f"{i + 1}. Which boundary code is displayed for sample {i + 1}?",
                          "A. East", "B. North"))
    bank.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return book, bank


def percentiles(values):
    if not values:
        return {}
    ranked = sorted(values)
    return {"p50": round(statistics.median(ranked), 6),
            "p95": round(ranked[max(0, int(len(ranked) * .95 + .999999) - 1)], 6)}


def run(root, page_count, item_count, seconds):
    root.mkdir()
    book_path, bank_path = make_inputs(root, page_count, item_count)
    project = Project(root / "project", create=True)
    numbers = {}
    for name in ("cold", "warm"):
        started = perf_counter()
        revision = import_sources(project, book_path, [bank_path])
        data = ProjectData.load(project.snapshot())
        questions = {q.id: q for q in data.questions}
        import_seconds = perf_counter() - started
        if name == "warm":
            revision = project.revise(revision, "Benchmark cache replay", reset=questions)
        index_start = perf_counter()
        index = DenseIndex(Evidence(data.book), FixtureEncoder(), reranker=FixtureReranker(),
                           lexical=False, index_folder=project.root / "index")
        index_seconds = perf_counter() - index_start
        engine = AnalysisEngine(index, SyntheticAssessor(), project=project)
        decisions = []
        retrieval, verification, latency = [], [], []
        counts = {"cached": 0, "widened": 0, "recovered": 0, "correctSupported": 0, "incorrectSupported": 0,
                  "missedSupported": 0, "supported": 0, "unsupported": 0, "review": 0, "pending": 0}
        while perf_counter() - started < seconds:
            item_start = perf_counter()
            lease = project.claim(revision)
            if not lease:
                break
            question = questions[lease.item]
            outcome, stats = engine.analyze(question)
            project.finish(lease, outcome.wire())
            decisions.append((outcome, stats))
            if outcome.status in VERIFIED:
                counts["supported"] += 1
                correct = (question.representative.ordinal - 1) % 10 < 3 and question.options[outcome.selected].text == "Copper latch"
                counts["correctSupported" if correct else "incorrectSupported"] += 1
            else:
                counts[outcome.status.value] += 1
                if (question.representative.ordinal - 1) % 10 < 3:
                    counts["missedSupported"] += 1
            for key in ("cached", "widened", "recovered"):
                counts[key] += int(getattr(stats, key))
            retrieval.append(stats.retrieval_seconds)
            verification.append(stats.decision_seconds)
            latency.append(perf_counter() - item_start)
        if len(decisions) < len(questions):
            project.pause(revision, Reason.TIME_BUDGET)
        counts["pending"] += len(questions) - len(decisions)
        elapsed = perf_counter() - started
        numbers[name] = {"elapsed": round(elapsed, 3), "import": round(import_seconds, 3),
                         "index": round(index_seconds, 3), "indexReused": index.reused,
                         "retrievalSeconds": percentiles(retrieval), "decisionSeconds": percentiles(verification),
                         "perItemSeconds": percentiles(latency), "counts": counts}
        print(f"{page_count} pages / {item_count} questions: {name} {elapsed:.3f}s", flush=True)
    return {"pages": page_count, "questions": item_count, "ocrPages": 1, "indexWindows": len(index.windows),
            "lowOverlapExample": not bool(words("shuts the apparatus off") & words("disables the unit")),
            "measurements": numbers, "ocr": data.book.ocr}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--case", choices=("usual", "maximum", "all"), default="all")
    args = parser.parse_args()
    settings = [(175, 600), (400, 3500)]
    if args.case != "all":
        settings = [settings[args.case == "maximum"]]
    cpu = platform.processor()
    linux_cpu = Path("/proc/cpuinfo")
    if linux_cpu.is_file():
        cpu = next((line.partition(":")[2].strip() for line in linux_cpu.read_text().splitlines()
                    if line.startswith("model name")), cpu)
    memory = None
    if hasattr(os, "sysconf"):
        memory = round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1024 ** 3, 1)
    with TemporaryDirectory(prefix="synthetic-mcq-benchmark-") as folder:
        runs = [run(Path(folder) / str(pages), pages, questions, args.seconds) for pages, questions in settings]
    output = {"kind": "synthetic fixture models, no production speed claim", "os": platform.platform(),
              "python": platform.python_version(), "cpu": cpu, "logicalCpuCount": os.cpu_count(),
              "ramGiBVisibleToOS": memory, "gpu": "unused", "embedder": FixtureEncoder.identity,
              "model": SyntheticAssessor.identity, "runs": runs}
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
