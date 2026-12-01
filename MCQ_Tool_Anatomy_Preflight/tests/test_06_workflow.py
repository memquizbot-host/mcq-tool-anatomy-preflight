from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import os
import unittest
from unittest.mock import patch

from mcqdesk.domain import Position, Reason, Status
from mcqdesk.proof import Evidence, Outcome, display_outcome
from mcqdesk.store import Project
from mcqdesk.worker import Runner
from mcqdesk.workflow import ProjectData, amend_decision, configure, correct_question, import_sources, save_outline
from test_03_bank import FIXTURES


def completed(runner, seconds=16):
    deadline = monotonic() + seconds
    event_log = []
    while runner.running and monotonic() < deadline:
        event_log.extend(runner.poll())
        sleep(.035)
    event_log.extend(runner.poll())
    if not runner.close(timeout=1):
        runner.request_pause()
        runner.close(timeout=5)
        raise AssertionError("The local worker did not exit.")
    return runner.process.exitcode, event_log


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.files = TemporaryDirectory()
        self.addCleanup(self.files.cleanup)
        self.root = Path(self.files.name) / "test project"
        self.project = Project(self.root, create=True)
        self.book = FIXTURES / "synthetic_book.pdf"
        self.banks = [FIXTURES / "split_bank.pdf", FIXTURES / "split_bank.txt"]

    def imported(self):
        import_sources(self.project, self.book, self.banks)
        configure(self.project, demo=True)
        return ProjectData.load(self.project.snapshot())

    def test_fresh_crash_restart_and_pause_resume_T14_T19(self):
        data = self.imported()
        runner = Runner(self.project, crash_after=2).start()
        with self.assertRaisesRegex(RuntimeError, "already running"):
            Runner(self.project).start()
        status, _ = completed(runner)
        self.assertEqual(status, 88)
        recovered = Project(self.root)
        outcomes = recovered.snapshot().outcomes
        self.assertEqual(sum(row["status"] != Status.PENDING for row in outcomes.values()), 2)
        stopped = Runner(recovered).start()
        stopped.request_pause()
        completed(stopped)
        self.assertGreaterEqual(sum(r["status"] == Status.PENDING for r in recovered.snapshot().outcomes.values()), 1)
        exit_status, events = completed(Runner(recovered).start())
        self.assertEqual(exit_status, 0, events)
        self.assertFalse(any(row["status"] == Status.PENDING for row in recovered.snapshot().outcomes.values()))
        self.assertEqual(recovered.revision, data.snapshot.revision)
        self.assertEqual(recovered.snapshot().outcomes[data.questions[0].id], outcomes[data.questions[0].id])

    def test_outline_reclassifies_and_override_anchors_and_audit_T13(self):
        data = self.imported()
        given = next(q for q in data.questions if q.representative.original_number == "25")
        evidence = Evidence(data.book)
        early, late = [s for s in data.book.spans if "The copper latch disables" in s.text]
        basic = amend_decision(self.project, data.snapshot.revision, given.id, reviewer="Tester", reason="Cited source",
                              mode="verified", selected=0, span_ids=[early.id])
        chapter = next(n for n in data.outline if n.title == "Registry rules")
        latest = save_outline(self.project, basic, node_id=chapter.id, title="Reviewed registry", parent_id=chapter.parent_id,
                              start=chapter.start, end=chapter.end, sequence=chapter.sequence)
        edited = ProjectData.load(self.project.snapshot())
        decision = Outcome.load(edited.snapshot.outcomes[given.id])
        _, position, path = display_outcome(decision, evidence, edited.outline)
        self.assertEqual(path[-1].title, "Reviewed registry")
        self.assertEqual(position, early.position)
        later = amend_decision(self.project, latest, given.id, reviewer="Tester", reason="Later exact statement",
                               mode="verified", selected=0, span_ids=[late.id])
        later_result = Outcome.load(self.project.outcome(later, given.id))
        self.assertEqual(evidence.position(later_result.proof), late.position)
        manual = amend_decision(self.project, later, given.id, reviewer="Tester", reason="Uncited editorial decision",
                                mode="manual", selected=1)
        manual_result = Outcome.load(self.project.outcome(manual, given.id))
        self.assertEqual(manual_result.status, Status.OVERRIDE)
        self.assertIsNone(manual_result.proof)
        self.assertEqual(len(manual_result.history), 3)
        self.assertFalse(manual_result.history[-1]["spanIds"])
        pending_revision = amend_decision(self.project, manual, given.id, reviewer="Tester", reason="Re-evaluate",
                                          mode="requeue")
        self.assertEqual(Outcome.load(self.project.outcome(pending_revision, given.id)).status, Status.PENDING)

    def test_shared_outline_boundary_updates_classification_without_moving_the_proof_T13(self):
        data = self.imported()
        question = next(q for q in data.questions if q.representative.original_number == "103")
        evidence = Evidence(data.book)
        source = next(s for s in data.book.spans if "a sealed unit uses the moss label" in s.text)
        reviewed = amend_decision(self.project, data.snapshot.revision, question.id, reviewer="Tester",
                                  reason="Verified label", mode="verified", selected=0, span_ids=[source.id])
        before = ProjectData.load(self.project.snapshot(reviewed))
        result = Outcome.load(before.snapshot.outcomes[question.id])
        _, point, path = display_outcome(result, evidence, before.outline)
        self.assertEqual(path[-1].title, "Registry rules")
        procedures = next(n for n in before.outline if n.title == "Chapter 2: Procedures")
        after = save_outline(self.project, reviewed, node_id=procedures.id, title=procedures.title,
                             parent_id=procedures.parent_id, start=source.position, end=procedures.end)
        current = ProjectData.load(self.project.snapshot(after))
        revised = Outcome.load(current.snapshot.outcomes[question.id])
        _, moved, path = display_outcome(revised, evidence, current.outline)
        self.assertEqual(before.snapshot.outcomes[question.id], current.snapshot.outcomes[question.id])
        self.assertEqual(moved, point)
        self.assertEqual(path[-1].title, "Schedules")

    def test_time_budget_keeps_unprocessed_items_pending_T14(self):
        self.imported()
        runner = Runner(self.project, seconds=.01).start()
        status, _ = completed(runner)
        self.assertEqual(status, 0)
        outcomes = self.project.snapshot().outcomes.values()
        self.assertTrue(all(row["status"] == Status.PENDING and Reason.TIME_BUDGET in row["reasons"] for row in outcomes))

    def test_correction_preserves_old_occurrence_and_stale_jobs_T13(self):
        data = self.imported()
        lease = self.project.claim(data.snapshot.revision)
        source = data.bank.occurrences[0]
        changed = correct_question(self.project, data.snapshot.revision, source.id, stem="Which corrected mark is listed?",
                                   labels=("FINAL 69",), case="", options=[("A", "Amber"), ("B", "Silver")],
                                   reviewer="Tester", reason="Stem transcription repair")
        latest = ProjectData.load(self.project.snapshot())
        self.assertEqual(latest.bank.occurrences[0].id, source.id)
        self.assertEqual(latest.bank.occurrences[0].original["raw_stem"], source.raw_stem)
        self.assertNotEqual(latest.questions[0].id, data.questions[0].id)
        self.assertFalse(self.project.finish(lease, {"status": Status.UNSUPPORTED, "reasons": [Reason.NO_SUPPORT]}))
        self.assertEqual(changed, latest.snapshot.revision)

    @unittest.skipUnless(os.environ.get("MCQ_UI_SMOKE") == "1", "Set MCQ_UI_SMOKE=1 on a desktop display")
    def test_fresh_tk_desktop_navigation_review_render(self):
        import tkinter as tk
        from mcqdesk.gui import App
        root = tk.Tk()
        self.addCleanup(lambda: root.destroy() if root.winfo_exists() else None)
        app = App(root)
        app.attach(self.project)
        app.import_paths(self.book, self.banks, demo=True)
        deadline = monotonic() + 12
        while app.busy and monotonic() < deadline:
            root.update()
            sleep(.03)
        self.assertIsNotNone(app.data, app.note.get())
        root.update()
        tree = app.outline_tree
        node = next(node for node in app.data.outline if node.title == "Registry rules")
        tree.selection_set(node.id)
        root.update()
        self.assertEqual(app.map_viewer.physical_page, 2)
        self.assertTrue(app.map_viewer.canvas.find_withtag("anchor"))
        app.tabs.select(app.bank_tab)
        source = app.data.bank.occurrences[0]
        app.bank_tree.selection_set(source.id)
        root.update()
        self.assertIn("Which registry marker", app.bank_detail.get("1.0", "end"))
        app.start_button.invoke()
        deadline = monotonic() + 12
        while app.runner and monotonic() < deadline:
            root.update()
            sleep(.03)
        self.assertIsNone(app.runner, app.note.get())
        id = app.data.questions[0].id
        app.review_tree.selection_set(id)
        root.update()
        self.assertIn("Selected answer A. Amber", app.review_detail.get("1.0", "end"))
        self.assertTrue(app.review_viewer.canvas.find_withtag("anchor"))
        manifest = Path(self.files.name) / "pack.json"
        pack = SimpleNamespace(manifest=manifest, identity="test-pack")
        with patch("mcqdesk.gui.filedialog.askopenfilename", return_value=str(manifest)), \
                patch("mcqdesk.gui.messagebox.askyesno", side_effect=(False, True)), \
                patch("mcqdesk.local_models.ModelPack.load", return_value=pack):
            app.choose_pack(groq=True)
            self.assertEqual(app.data.settings, {"demo": True})
            app.choose_pack(groq=True)
            deadline = monotonic() + 12
            while app.busy and monotonic() < deadline:
                root.update()
                sleep(.03)
            self.assertFalse(app.busy, app.note.get())
            self.assertEqual(app.data.settings, {"manifest": str(manifest), "pack_identity": "test-pack", "groq": True})
            self.assertEqual(app.engine_label.get(), "Groq with local retrieval")
            self.assertTrue(all(outcome.status == Status.PENDING for outcome in app.outcomes.values()))
