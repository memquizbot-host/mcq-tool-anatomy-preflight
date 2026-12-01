"""Installed desktop smoke path for a disconnected Windows test machine."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from time import monotonic, sleep
import tkinter as tk

from .domain import Status
from .export import export_project
from .gui import App, fixture_folder
from .local_models import ModelPack
from .store import Project
from .workflow import configure


def wait_until(root, predicate, limit):
    end = monotonic() + limit
    while not predicate():
        if monotonic() >= end:
            raise TimeoutError("The desktop workflow exceeded the smoke-test time budget.")
        root.update()
        sleep(.05)


def run_smoke(output: Path, manifest: Path, timeout: int) -> int:
    output.mkdir(parents=True, exist_ok=False)
    receipt = output / "desktop-smoke.json"
    report = {"status": "failed"}
    root = None
    app = None
    started = monotonic()
    try:
        pack = ModelPack.load(manifest)
        project = Project(output / "project", create=True)
        configure(project, manifest=manifest)
        root = tk.Tk()
        app = App(root)
        app.attach(project)
        fixtures = fixture_folder()
        app.import_paths(fixtures / "synthetic_book.pdf", [fixtures / "split_bank.pdf", fixtures / "split_bank.txt"])
        wait_until(root, lambda: not app.busy, min(timeout, 180))
        if app.data is None or len(app.data.questions) != 10:
            raise ValueError("The two bundled question files did not produce the expected ten records.")
        node = next(item for item in app.data.outline if item.title == "Registry rules")
        app.outline_tree.selection_set(node.id)
        root.update()
        if app.map_viewer.physical_page != 2 or not app.map_viewer.canvas.find_withtag("anchor"):
            raise ValueError("The desktop did not navigate to the expected physical source anchor.")
        app.start_button.invoke()
        root.update()
        if app.runner is None:
            raise ValueError("The desktop did not start the configured local model worker.")
        remaining = max(1, timeout - (monotonic() - started))
        wait_until(root, lambda: app.runner is None, remaining)
        final = project.snapshot()
        statuses = dict(Counter(value["status"] for value in final.outcomes.values()))
        report.update(packIdentity=pack.identity, statuses=statuses)
        if len(final.outcomes) != 10 or statuses.get(Status.PENDING):
            raise ValueError("The installed model worker left one or more fixture records pending.")
        exported = export_project(project, output / "report")
        report.update(status="passed", physicalPdfAnchorPage=2, exported=exported.name,
                      files=sorted(file.name for file in exported.iterdir()))
    except (OSError, ValueError, RuntimeError, tk.TclError, StopIteration) as error:
        report.update(reason=str(error))
    finally:
        if app and app.runner and app.runner.running:
            app.runner.request_pause()
            if not app.runner.close(timeout=68):
                report["workerShutdown"] = "Worker did not exit before the shutdown time limit."
        if root:
            try:
                root.destroy()
            except tk.TclError:
                pass
        report["elapsedSeconds"] = monotonic() - started
        receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["status"] == "passed" else 1
