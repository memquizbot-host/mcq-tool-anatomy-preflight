from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from .domain import Reason, Status, digest
from .proof import Outcome, POLICY, VERIFIED, assess, pending
from .resources import asset
from .retrieval import ContextLimit, Selection

PROMPT_HASH = digest([asset(name) for name in ("retrieval.md", "proposer.md", "verifier.md")])


class ModelUnavailable(RuntimeError):
    pass


class RunStopped(RuntimeError):
    pass


@dataclass(frozen=True)
class AnalysisStats:
    retrieval_seconds: float
    decision_seconds: float
    widened: bool
    recovered: bool
    cached: bool
    candidates: int


class AnalysisEngine:
    def __init__(self, index, provider, *, project=None, budget=13_500, stop=None):
        self.index = index
        self.evidence = index.evidence
        self.provider = provider
        self.checks_candidate = callable(getattr(provider, "verify_candidate", None))
        self.project = project
        self.budget = budget
        self.stop = stop or (lambda: False)
        self.identity = digest([index.identity, provider.identity, PROMPT_HASH, POLICY, budget])

    def _guard(self):
        if self.stop():
            raise RunStopped("Analysis paused or timed out.")

    def candidates(self, question, *, wide, prior=()):
        self._guard()
        key = digest([question.solver_input(), self.index.identity, self.budget, wide, prior])
        cached = self.project.cache_get("candidates", key) if self.project else None
        if cached:
            return Selection.load(cached)
        result = self.index.choose(question, wide=wide, prior=prior, budget=self.budget)
        if self.project:
            self.project.cache_put("candidates", key, result.wire())
        return result

    def analyze(self, question):
        self._guard()
        if question.issues:
            return Outcome(Status.REVIEW, question.issues), AnalysisStats(0, 0, False, False, False, 0)
        key = digest([self.identity, question.solver_input()])
        cached = self.project.cache_get("decisions", key) if self.project else None
        if cached:
            result = Outcome.load(cached)
            return result, AnalysisStats(0, 0, result.coverage.widened, False, True, len(result.partial))
        retrieval_seconds = 0.0
        decision_seconds = 0.0
        selected = None
        result = pending(Reason.WORKER_ERROR)
        initial_supported = False
        widened = False
        try:
            for wide in (False, True):
                self._guard()
                started = perf_counter()
                prior = result.proof.necessary if result.proof else ()
                selected = self.candidates(question, wide=wide, prior=prior)
                retrieval_seconds += perf_counter() - started
                if not selected.span_ids and not wide:
                    continue
                self._guard()
                started = perf_counter()
                widened = wide
                try:
                    result = assess(question, self.evidence, self.provider, selected.span_ids, selected.coverage,
                                    context=selected.context, material_ocr=selected.material_ocr, guard=self._guard)
                finally:
                    decision_seconds += perf_counter() - started
                if not wide:
                    initial_supported = result.status in VERIFIED
                if wide or (initial_supported and (self.checks_candidate or not self._has_unsettled_material(question, result))):
                    break
        except ContextLimit:
            result = pending(Reason.CONTEXT_LIMIT, coverage=selected.coverage if selected else result.coverage,
                             partial=result.partial)
        except ModelUnavailable:
            result = pending(Reason.MODEL_UNAVAILABLE, coverage=selected.coverage if selected else result.coverage,
                             partial=result.partial)
        self._guard()
        if self.project and result.status != Status.PENDING:
            self.project.cache_put("decisions", key, result.wire())
        stats = AnalysisStats(retrieval_seconds, decision_seconds, widened,
                              widened and not initial_supported and result.status in VERIFIED, False,
                              len(selected.span_ids) if selected else 0)
        return result, stats

    @staticmethod
    def _has_unsettled_material(question, result):
        return (any(question.compounds) or question.kind == "true_false" or result.polarity != "positive"
                or any(item.truth == "unknown" for item in result.judgments)
                or result.status == Status.INFERRED)
