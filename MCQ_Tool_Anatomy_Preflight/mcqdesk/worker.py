from __future__ import annotations

from dataclasses import asdict, replace
from multiprocessing import get_context
from queue import Empty
from threading import Event, Thread
from time import monotonic, perf_counter

from .analysis import AnalysisEngine, ModelUnavailable, RunStopped
from .domain import Reason, Status
from .proof import Evidence, Outcome, pending
from .retrieval import DenseIndex, ContextLimit
from .store import Project, RevisionChanged
from .workflow import ProjectData, provider_for


def work(root, revision, token, seconds, cancelled, messages, *, test_crash_after=None):
    project = Project(root)
    deadline = monotonic() + seconds
    watch_stop = Event()
    stale = Event()

    def heartbeat():
        while not watch_stop.wait(2):
            if not project.heartbeat(revision, token):
                stale.set()
                break

    def stopped():
        return stale.is_set() or cancelled.is_set() or monotonic() >= deadline

    def send(kind, data):
        messages.put((kind, data))

    watcher = Thread(target=heartbeat, daemon=True)
    watcher.start()
    active_lease = None
    finished = 0
    initial = perf_counter()
    try:
        data = ProjectData.load(project.snapshot(revision, include_outcomes=False))
        questions = {question.id: question for question in data.questions}
        send("stage", "Loading local retrieval for Groq verification" if data.settings.get("groq") else "Loading local models")
        with provider_for(data.settings, data.book.sha256, stopped) as (encoder, reranker, model):
            def index_progress(count, total):
                if stopped():
                    raise RunStopped()
                send("stage", f"Indexing book evidence {count:,}/{total:,}")
            index_started = perf_counter()
            index = DenseIndex(Evidence(data.book), encoder, reranker=reranker, index_folder=None if data.settings.get("ports") else project.root / "index",
                               on_batch=index_progress)
            send("index", {"seconds": perf_counter() - index_started, "reused": index.reused})
            budget = min(13_500, max(4700, (getattr(model, "context", 8192) - 2200) * 3))
            cache = project if not data.settings.get("ports") else None
            engine = AnalysisEngine(index, model, project=cache, budget=budget, stop=stopped)
            send("stage", "Analyzing questions")
            while not stopped():
                lease = project.claim(revision, lease_seconds=max(360, seconds + 5))
                if lease is None:
                    break
                active_lease = lease
                if test_crash_after is not None and finished >= test_crash_after:
                    from os import _exit
                    _exit(88)
                question = questions[lease.item]
                try:
                    result, stats = engine.analyze(question)
                except (OSError, ValueError, RuntimeError) as error:
                    if isinstance(error, RunStopped):
                        raise
                    result, stats = pending(Reason.WORKER_ERROR), None
                former = Outcome.load(project.outcome(revision, question.id))
                if former.history:
                    result = replace(result, history=former.history, chapter_override=former.chapter_override)
                if not stopped() and project.finish(lease, result.wire()):
                    finished += 1
                    send("item", {"id": question.id, "status": result.status, "stats": asdict(stats) if stats else None})
                active_lease = None
            if stopped():
                raise RunStopped()
        send("done", {"processed": finished, "seconds": perf_counter() - initial})
    except RunStopped:
        if not stale.is_set():
            try:
                project.pause(revision, Reason.TIME_BUDGET if monotonic() >= deadline else Reason.PAUSED)
            except RevisionChanged:
                pass
        send("stage", "Analysis paused. Saved decisions are available.")
    except (ModelUnavailable, ContextLimit, OSError, ValueError, RuntimeError) as error:
        if not isinstance(error, RevisionChanged):
            try:
                reason = (Reason.MODEL_UNAVAILABLE if isinstance(error, ModelUnavailable) else
                          Reason.CONTEXT_LIMIT if isinstance(error, ContextLimit) else Reason.WORKER_ERROR)
                if active_lease:
                    project.finish(active_lease, pending(reason).wire())
                project.pause(revision, reason)
            except RevisionChanged:
                pass
            send("error", str(error))
    finally:
        watch_stop.set()
        watcher.join(timeout=3)
        project.release_run(token)


class Runner:
    def __init__(self, project, *, seconds=3600, crash_after=None):
        self.project = project
        self.revision = project.revision
        self.seconds = max(0.01, float(seconds))
        self.crash_after = crash_after
        self.process = None
        self.context = get_context("spawn")
        self.messages = self.context.Queue()
        self.cancelled = self.context.Event()
        self.token = None
        self.started = None

    def start(self):
        if self.process is not None:
            raise RuntimeError("This analysis session has already started.")
        self.token = self.project.begin_run(self.revision)
        try:
            self.project.resume(self.revision, recover_leases=True)
            self.process = self.context.Process(target=work,
                                                args=(self.project.root, self.revision, self.token, self.seconds,
                                                      self.cancelled, self.messages),
                                                kwargs={"test_crash_after": self.crash_after})
            self.process.start()
            self.started = monotonic()
        except BaseException:
            self.project.release_run(self.token)
            raise
        return self

    def request_pause(self, reason=Reason.PAUSED):
        self.cancelled.set()
        try:
            self.project.pause(self.revision, reason)
        except RevisionChanged:
            pass

    @property
    def running(self):
        return self.process is not None and self.process.is_alive()

    def poll(self):
        if self.running and self.started is not None and monotonic() - self.started >= self.seconds and not self.cancelled.is_set():
            self.request_pause(Reason.TIME_BUDGET)
        results = []
        while True:
            try:
                results.append(self.messages.get_nowait())
            except Empty:
                break
        return results

    def close(self, *, timeout=0):
        if self.process is None:
            self.messages.close()
            return True
        self.process.join(timeout=timeout)
        if self.running:
            return False
        self.project.release_run(self.token)
        self.messages.close()
        return True
