"""Run two local models on the same approved question-only Anatomy sample."""
from __future__ import annotations

import argparse
import ctypes
from collections import Counter
import json
from math import ceil
from multiprocessing import freeze_support
from pathlib import Path
import os
import platform
import statistics
import sys
from time import monotonic, perf_counter, sleep

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcqdesk.domain import Status, file_hash
from mcqdesk.export import export_project
from mcqdesk.local_models import ModelPack
from mcqdesk.ocr import Tesseract
from mcqdesk.store import Project
from mcqdesk.worker import Runner
from mcqdesk.workflow import ProjectData, configure, import_sources
from tools.pilot_inputs import validate_projection, write_json

COMMON_ROLES = ("server", "embed", "rerank", "ocr", "english")


def read_candidates():
    return json.loads((ROOT / "docs" / "PILOT_MODELS.json").read_text(encoding="utf-8"))


def fingerprints(pack, candidate, shared):
    entries = {row["path"]: row for row in json.loads(pack.manifest.read_text(encoding="utf-8"))["files"]}

    def entry(path):
        return entries[next(name for name, local in pack.files.items() if local == path)]

    for role, pin in shared.items():
        path = pack.members[role]
        info = entry(path)
        if (path.name, info["sha256"], info["license"]) != (pin["file"], pin["sha256"], pin["license"]):
            raise ValueError(f"The {role} asset differs from the pinned comparison asset.")
    generator = pack.members["generate"]
    pins = candidate["files"]
    if generator.name != pins[0]["file"]:
        raise ValueError(f"Select the first GGUF file for {candidate['label']}.")
    verified = []
    for pin in pins:
        path = generator.parent / pin["file"]
        if path not in pack.files.values():
            raise ValueError(f"Missing required GGUF file {pin['file']}.")
        info = entry(path)
        if (info["sha256"], info["license"]) != (pin["sha256"], candidate["license"]):
            raise ValueError(f"Digest or license mismatch for {pin['file']}.")
        verified.append({"name": path.name, "sha256": info["sha256"]})
    pinned = {role: entry(pack.members[role])["sha256"] for role in COMMON_ROLES}
    return {"generation": verified, "sharedRoles": pinned, "context": pack.context, "packId": pack.identity}


def percentiles(samples):
    ordered = sorted(samples)
    return {"median": statistics.median(ordered), "p95": ordered[ceil(len(ordered) * .95) - 1]} if ordered else None


def run_queue(project, seconds):
    started = perf_counter()
    runner = Runner(project, seconds=seconds).start()
    events = []
    try:
        while runner.running:
            events.extend(runner.poll())
            sleep(.06)
        events.extend(runner.poll())
    finally:
        if runner.running:
            runner.request_pause()
        if not runner.close(timeout=70):
            raise RuntimeError("Analysis worker did not close after pause.")
    stats = [item["stats"] for kind, item in events if kind == "item" and item["stats"]]
    snap = project.snapshot()
    counts = dict(Counter(record["status"] for record in snap.outcomes.values()))
    return {
        "elapsedSeconds": perf_counter() - started,
        "statuses": counts,
        "workerExit": runner.process.exitcode,
        "errors": [message for kind, message in events if kind == "error"],
        "index": [message for kind, message in events if kind == "index"],
        "retrievalSeconds": percentiles([s["retrieval_seconds"] for s in stats if not s["cached"]]),
        "decisionSeconds": percentiles([s["decision_seconds"] for s in stats if not s["cached"]]),
        "cachedItems": sum(s["cached"] for s in stats),
        "widenedItems": sum(s["widened"] for s in stats),
        "recoveredAfterWidening": sum(s["recovered"] for s in stats),
        "candidateCounts": percentiles([s["candidates"] for s in stats if not s["cached"]]),
        "partial": bool(counts.get(Status.PENDING)),
    }


def run_trial(path, book, bank, pack, expected, seconds, warm):
    path.mkdir()
    started = perf_counter()
    project = Project(path / "project", create=True)
    tesseract = Tesseract(str(pack.members["ocr"]), pack.members["english"].parent)
    import_sources(project, book, [bank], ocr=tesseract)
    imported_seconds = perf_counter() - started
    imported = ProjectData.load(project.snapshot())
    if [q.id for q in imported.questions] != expected:
        raise ValueError("Imported questions do not match the locked set.")
    configure(project, manifest=pack.manifest)
    cold = run_queue(project, seconds)
    cold["importSeconds"] = imported_seconds
    cold["endToEndSeconds"] = perf_counter() - started
    export_project(project, path / "cold", formats=("json",))
    result = {"cold": cold, "physicalPages": len(imported.book.pages)}
    if warm and not cold["partial"] and not cold["errors"] and not cold["workerExit"]:
        project.revise(project.revision, "Measure approved bank cache replay", reset=expected)
        result["warm"] = run_queue(project, seconds)
        export_project(project, path / "warm", formats=("json",))
    write_json(path / "timing.json", result)
    return result


def hardware():
    processor = platform.processor()
    memory = None
    if sys.platform == "win32":
        import winreg

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                        ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
                        ("total_page_file", ctypes.c_uint64), ("available_page_file", ctypes.c_uint64),
                        ("total_virtual", ctypes.c_uint64), ("available_virtual", ctypes.c_uint64),
                        ("available_extended_virtual", ctypes.c_uint64)]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            memory = status.total_physical
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
            processor = winreg.QueryValueEx(key, "ProcessorNameString")[0]
    elif sys.platform.startswith("linux"):
        items = Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines()
        processor = next((line.split(":", 1)[-1].strip() for line in items if line.startswith("model name")), processor)
        memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {"host": platform.platform(), "architecture": platform.machine(), "processor": processor,
            "logicalCpus": os.cpu_count(), "physicalRamBytes": memory, "python": platform.python_version()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", type=Path, required=True)
    parser.add_argument("--bank", type=Path, required=True, help="Question-only bank")
    parser.add_argument("--approved", type=Path, required=True)
    parser.add_argument("--pack-a", type=Path, required=True)
    parser.add_argument("--pack-b", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seconds", type=float, default=3600)
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--run", action="store_true", help="Run the evaluation after review approval")
    args = parser.parse_args()
    approved = validate_projection(args.book, args.bank, args.approved)
    metadata = read_candidates()
    packs = [ModelPack.load(path) for path in (args.pack_a, args.pack_b)]
    records = [fingerprints(pack, candidate, metadata["shared"]) for pack, candidate in zip(packs, metadata["candidates"])]
    if records[0]["sharedRoles"] != records[1]["sharedRoles"] or records[0]["context"] != records[1]["context"]:
        raise ValueError("Both packs must have identical runtime, OCR, retrieval assets and context.")
    if not args.run:
        print("The approved inputs and both model packs passed preflight. No models were started.")
        return 0
    if not args.output or not 0 < args.seconds <= 3600:
        parser.error("A new output directory and a valid time limit up to 3,600 seconds are required.")
    args.output.mkdir(parents=True, exist_ok=False)
    result = {**hardware(), "book_sha256": approved["book_sha256"],
              "manifest_sha256": file_hash(args.approved), "cases": len(approved["case_ids"]), "models": []}
    files = args.output / "timing.json"
    interrupted = False
    for pack, candidate, record in zip(packs, metadata["candidates"], records):
        label = candidate["id"]
        try:
            timing = run_trial(args.output / label, args.book, args.bank, pack, approved["case_ids"], args.seconds, args.warm)
        except (ValueError, OSError, RuntimeError) as error:
            timing = {"status": "blocked", "reason": str(error)}
            interrupted = True
        result["models"].append({"id": label, "label": candidate["label"], **record, **timing})
        write_json(files, result)
    print(files)
    cold_runs = [item.get("cold", {}) for item in result["models"]]
    return int(interrupted or any(trial.get("partial") or trial.get("errors") or trial.get("workerExit") for trial in cold_runs))


if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
