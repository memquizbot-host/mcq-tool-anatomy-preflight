"""Measure the two local models on identical retrieved passages and short answers."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.analysis import ModelUnavailable
from mcqdesk.domain import encode, file_hash
from mcqdesk.local_models import ModelPack, engines
from mcqdesk.proof import Evidence
from mcqdesk.retrieval import ContextLimit, DenseIndex
from mcqdesk.short_answer import INSTRUCTION, labels, response_format
from mcqdesk.store import Project
from mcqdesk.workflow import ProjectData
from tools.compare_pilot_models import fingerprints, hardware, read_candidates
from tools.pilot_inputs import validate_projection, write_json


def question_input(evidence, question, selection):
    payload = evidence.payload(question, selection.span_ids, context=selection.context)
    alias = {row["id"]: f"S{i}" for i, row in enumerate(payload["bookSpans"], 1)}
    passages = {alias[row["id"]]: row for row in payload["bookSpans"]}
    payload["bookSpans"] = [dict(row, id=label, requires=[alias[ref] for ref in row["requires"]])
                            for label, row in passages.items()]
    payload["contextWindows"] = [dict(row, spanIds=[alias[ref] for ref in row["spanIds"]])
                                 for row in payload["contextWindows"]]
    return payload, passages


def answer(endpoint, payload, passages):
    choices = labels(len(payload["options"]))
    prompt_payload = {**payload, "options": [f"{label}. {option}" for label, option in zip(choices, payload["options"], strict=True)]}
    wire = endpoint.request("/v1/chat/completions", {
        "messages": [{"role": "system", "content": INSTRUCTION}, {"role": "user", "content": encode(prompt_payload)}],
        "response_format": response_format(len(choices), passages),
        "temperature": 0, "seed": 123, "max_tokens": 320, "stream": False,
    })
    top = wire["choices"][0]
    if top.get("finish_reason") == "length":
        raise ContextLimit("The answer exceeded the response token budget.")
    if top["message"].get("tool_calls"):
        raise ModelUnavailable("Unexpected local model tool call.")
    result = json.loads(top["message"]["content"])
    if set(result) != {"answer", "citations"} or not isinstance(result["citations"], list):
        raise ValueError("Invalid response fields.")
    response = result["answer"]
    status = response if response in {"review", "insufficient"} else "answer"
    choice = choices.index(response) if status == "answer" else None
    cited = [passages[label] for label in dict.fromkeys(result["citations"])]
    return {"status": status, "choice": choice, "pages": sorted({span["page"] for span in cited}),
            "citations": [span["id"] for span in cited], "tokens": wire.get("usage", {})}


def run_model(candidate, provider, prepared, directory):
    started = perf_counter()
    rows = []
    receipt = directory / (candidate["id"] + ".jsonl")
    with receipt.open("x", encoding="utf-8") as output:
        for question, payload, passages in prepared:
            item_started = perf_counter()
            try:
                result = answer(provider.endpoint, payload, passages)
            except (ContextLimit, ModelUnavailable, KeyError, IndexError, TypeError, ValueError) as error:
                result = {"status": "pending", "choice": None, "pages": [], "citations": [],
                          "reason": f"{type(error).__name__}: {error}"}
            row = {"id": question.id, "number": question.representative.original_number,
                   "elapsedSeconds": perf_counter() - item_started, **result}
            rows.append(row)
            output.write(json.dumps(row, ensure_ascii=False) + "\n")
            output.flush()
            print(candidate["id"], f"{len(rows)}/30", row["status"], f"{row['elapsedSeconds']:.2f}s", flush=True)
    return {"id": candidate["id"], "label": candidate["label"], "seconds": perf_counter() - started,
            "count": len(rows), "statuses": dict(Counter(row["status"] for row in rows)), "receiptSha256": file_hash(receipt)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("--book", "--bank", "--approved", "--layout-project", "--pack-a", "--pack-b", "--output"):
        parser.add_argument(flag, type=Path, required=True)
    args = parser.parse_args()
    signoff = validate_projection(args.book, args.bank, args.approved)
    project = Project(args.layout_project)
    # Read the already extracted book and safe inputs. Prior outcomes and answer caches stay outside the benchmark.
    data = ProjectData.load(project.snapshot(include_outcomes=False))
    if data.book.sha256 != signoff["book_sha256"] or [q.id for q in data.questions] != signoff["case_ids"]:
        raise ValueError("The reusable book layout and question identities do not match the approved inputs.")
    registry = read_candidates()
    packs = [ModelPack.load(path) for path in (args.pack_a, args.pack_b)]
    config = [fingerprints(pack, candidate, registry["shared"]) for pack, candidate in zip(packs, registry["candidates"], strict=True)]
    if config[0]["sharedRoles"] != config[1]["sharedRoles"] or config[0]["context"] != config[1]["context"]:
        raise ValueError("The comparison requires the same retrieval and runtime assets in both packs.")
    args.output.mkdir(parents=True, exist_ok=False)
    stats = {**hardware(), "mode": "grounded short-answer benchmark", "bookSha256": signoff["book_sha256"],
             "bankSha256": signoff["safe_bank_sha256"], "approvalSha256": file_hash(args.approved), "cases": 30, "models": []}
    evidence = Evidence(data.book)
    common_start = perf_counter()
    prepared = []
    with engines(packs[0]) as (encoder, reranker, provider):
        index = DenseIndex(evidence, encoder, reranker=reranker, index_folder=project.root / "index")
        budget = min(13_500, max(4700, (packs[0].context - 2200) * 3))
        for position, question in enumerate(data.questions, 1):
            selection = index.choose(question, wide=True, budget=budget)
            prepared.append((question, *question_input(evidence, question, selection)))
            if position % 5 == 0:
                print(f"Shared retrieval {position}/30", flush=True)
        stats["sharedRetrievalAndFirstSetupSeconds"] = perf_counter() - common_start
        stats["reusedBookIndex"] = index.reused
        start = run_model(registry["candidates"][0], provider, prepared, args.output)
        stats["models"].append({**start, **config[0]})
        write_json(args.output / "timing.json", stats)
    second_started = perf_counter()
    with engines(packs[1]) as (_, _, provider):
        setup_seconds = perf_counter() - second_started
        second = run_model(registry["candidates"][1], provider, prepared, args.output)
        stats["models"].append({**second, **config[1], "setupSeconds": setup_seconds})
    write_json(args.output / "timing.json", stats)
    print(args.output / "timing.json")


if __name__ == "__main__":
    main()
