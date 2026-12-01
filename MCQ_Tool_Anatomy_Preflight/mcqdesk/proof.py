from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from decimal import Decimal
import re

from .bank import Question
from .book import Book
from .domain import Reason, Status, digest
from .outline import chapter_at
from .resources import validator

POLICY = "evidence-1"
VERIFIED = {Status.DIRECT, Status.INFERRED}
CLOSED = re.compile(r"\b(?:exactly|the only|only (?:the|these|accepted|allowed|valid)|consists (?:only|solely) of|exhaustive|no other)\b", re.I)
EXPLICIT_NEGATIVE = re.compile(r"\b(?:absent|exclude[ds]?|never|neither|not|non[- ]|prohibited|lacks?|forbidden|invalid|disallowed|fails?)\b", re.I)
RANKING = re.compile(r"\b(?:most|least|first[- ]line|best|highest|lowest|largest|smallest|prefer(?:red|ence)?|primary)\b", re.I)
RANK_EVIDENCE = re.compile(r"\b(?:most|least|first|best|highest|lowest|larger|largest|smallest|preferred|primary|priority|greater than|higher than|lower than|in descending order)\b", re.I)
CAUSAL = re.compile(r"\b(?:because|due to|caus(?:e[sd]?|ing)|results? (?:in|from)|leads? to|therefore|owing to)\b", re.I)
APPROX = re.compile(r"\b(?:nearest|closest|approximat\w*|round(?:ed|ing)?)\b", re.I)
UNIVERSAL = re.compile(r"\b(?:always|every|all|never|necessarily|invariably)\b", re.I)
WEAK = re.compile(r"\b(?:sometimes|usually|typically|may|might|often|can|occasional\w*)\b", re.I)
NEGATION = re.compile(r"\b(?:except|false|incorrect|not|absent|excluded|disallowed|never)\b", re.I)
QUANTITY = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-zµμ]+)\s*[.]?\s*$", re.I)
UNITS = {
    "unit": ("unit", "1"), "units": ("unit", "1"),
    "g": ("mass", "1"), "mg": ("mass", ".001"), "kg": ("mass", "1000"),
    "m": ("length", "1"), "cm": ("length", ".01"), "mm": ("length", ".001"), "km": ("length", "1000"),
    "l": ("volume", "1"), "ml": ("volume", ".001"),
    "s": ("time", "1"), "sec": ("time", "1"), "min": ("time", "60"), "h": ("time", "3600"),
}


@dataclass(frozen=True)
class Coverage:
    widened: bool = False
    incomplete: bool = True
    queries_run: int = 0
    search_limits: tuple[str, ...] = ()


@dataclass(frozen=True)
class Judgment:
    index: int
    truth: str
    spans: tuple[str, ...]
    rationale: str = ""

    def wire(self):
        return {"optionIndex": self.index, "judgment": self.truth, "spanIds": list(self.spans), "rationale": self.rationale}


@dataclass(frozen=True)
class Step:
    claim: str
    span_ids: tuple[str, ...]
    premise_ids: tuple[str, ...]
    previous: tuple[int, ...]

    def wire(self):
        return {"claim": self.claim, "spanIds": list(self.span_ids), "premiseIds": list(self.premise_ids),
                "previousStepIndices": list(self.previous)}


@dataclass(frozen=True)
class Proof:
    id: str
    necessary: tuple[str, ...]
    additional: tuple[str, ...] = ()
    premises: tuple[tuple[str, str], ...] = ()
    steps: tuple[Step, ...] = ()
    explanation: str = ""

    @property
    def direct(self):
        return not self.steps

    def wire(self):
        return {"id": self.id, "direct": self.direct, "necessarySpanIds": list(self.necessary),
                "additionalSpanIds": list(self.additional), "questionPremises": [{"id": name, "text": text} for name, text in self.premises],
                "steps": [step.wire() for step in self.steps], "explanation": self.explanation}

    @classmethod
    def load(cls, data):
        if not data:
            return None
        steps = tuple(Step(row["claim"], tuple(row["spanIds"]), tuple(row["premiseIds"]),
                           tuple(row["previousStepIndices"])) for row in data["steps"])
        return cls(data["id"], tuple(data["necessarySpanIds"]), tuple(data["additionalSpanIds"]),
                   tuple((p["id"], p["text"]) if isinstance(p, dict) else tuple(p.split(": ", 1))
                         for p in data["questionPremises"]), steps, data["explanation"])


@dataclass(frozen=True)
class Outcome:
    status: Status = Status.PENDING
    reasons: tuple[str, ...] = (Reason.QUEUED,)
    selected: int | None = None
    proof: Proof | None = None
    partial: tuple[str, ...] = ()
    judgments: tuple[Judgment, ...] = ()
    coverage: Coverage = Coverage()
    confidence: str = "unassessed"
    confidence_reasons: tuple[str, ...] = ()
    polarity: str = "positive"
    history: tuple[dict, ...] = ()
    chapter_override: str | None = None
    manual_spans: tuple[str, ...] = ()

    def wire(self):
        return {"status": self.status, "reasons": list(self.reasons), "selected": self.selected,
                "proof": self.proof.wire() if self.proof else None, "partial": list(self.partial),
                "judgments": [item.wire() for item in self.judgments], "coverage": asdict(self.coverage),
                "confidence": self.confidence, "confidence_reasons": list(self.confidence_reasons),
                "polarity": self.polarity, "history": list(self.history), "chapter_override": self.chapter_override,
                "manual_spans": list(self.manual_spans)}

    @classmethod
    def load(cls, row):
        if not row:
            return cls()
        coverage = row.get("coverage", {})
        return cls(Status(row["status"]), tuple(row["reasons"]), row.get("selected"), Proof.load(row.get("proof")),
                   tuple(row.get("partial", ())),
                   tuple(Judgment(j["optionIndex"], j["judgment"], tuple(j["spanIds"]), j["rationale"])
                         for j in row.get("judgments", ())),
                   Coverage(coverage.get("widened", False), coverage.get("incomplete", True),
                            coverage.get("queries_run", 0), tuple(coverage.get("search_limits", ()))),
                   row.get("confidence", "unassessed"), tuple(row.get("confidence_reasons", ())),
                   row.get("polarity", "positive"), tuple(row.get("history", ())), row.get("chapter_override"),
                   tuple(row.get("manual_spans", ())))


def order_unique(ids):
    return tuple(dict.fromkeys(ids))


def premises_for(question):
    fields = (question.representative.case_text, question.representative.stem)
    parts = [part.strip() for text in fields for part in re.split(r"(?<=[.!?])\s+(?=[A-Z])|\n+", text)
             if part.strip() and not part.rstrip().endswith("?")]
    return {f"p{index}": part for index, part in enumerate(parts, 1)}


def polarity_for(question):
    stem = question.representative.stem
    if question.kind == "true_false":
        return "positive"
    stem = re.sub(r"\bnot only\b|\bfalse[- ]positive\b", "", stem, flags=re.I)
    markers = NEGATION.findall(stem)
    return "ambiguous" if len(markers) > 2 else "negative" if len(markers) == 1 else "positive"


def polarity_description(question):
    form = polarity_for(question)
    if question.kind == "true_false":
        return "True/False statement evaluated as written"
    if form == "negative":
        return "Negative stem selects an exception or false alternative"
    stem = re.sub(r"\bnot only\b|\bfalse[- ]positive\b", "", question.representative.stem, flags=re.I)
    if len(NEGATION.findall(stem)) == 2:
        return "Positive selection after normalizing two negation markers"
    return ""


class Evidence:
    def __init__(self, book: Book):
        self.book = book
        self.spans = book.span_map
        self.requires = {span.id: span.depends for span in book.spans if span.depends}
        for row in book.tables:
            for index, cell in enumerate(row.cells):
                if not cell.spans or cell.inherited or index == 0:
                    continue
                identifiers = order_unique((*row.key_spans, *cell.headers, *cell.spans))
                for span_id in cell.spans:
                    self.requires[span_id] = order_unique((*self.requires.get(span_id, ()), *(i for i in identifiers if i != span_id)))

    def closure(self, ids):
        pending = list(ids)
        seen = set()
        while pending:
            span_id = pending.pop()
            if span_id in seen:
                continue
            if span_id not in self.spans or not self.spans[span_id].eligible:
                raise ValueError("A proof cites an absent or ineligible span.")
            seen.add(span_id)
            pending.extend(self.requires.get(span_id, ()))
        return tuple(sorted(seen, key=lambda id: self.spans[id].position))

    def position(self, proof):
        if proof and proof.necessary:
            return max(self.spans[span_id].position for span_id in self.closure(proof.necessary))
        return None

    def select(self, proofs, explicit_id=None):
        adequate = [proof for proof in proofs if proof.necessary]
        if explicit_id:
            return next((proof for proof in adequate if proof.id == explicit_id), None)
        return min(adequate, key=lambda proof: (self.position(proof),
                    sum(self.spans[span_id].quality != "high" for span_id in self.closure(proof.necessary)), proof.id), default=None)

    def texts(self, ids):
        return tuple(self.spans[span_id].text for span_id in ids)

    def payload(self, question, ids, *, context=()):
        eligible = self.closure(ids)
        return {**question.solver_input(), "polarity": polarity_for(question),
                "premises": premises_for(question), "contextWindows": list(context),
                "bookSpans": [{"id": span.id, "page": span.position.page, "line": span.position.line_rank,
                               "text": span.text, "quality": span.quality, "requires": list(self.requires.get(span.id, ()))}
                              for span in (self.spans[span_id] for span_id in eligible)]}


def review(reason, **kwargs):
    return Outcome(Status.REVIEW, (reason,), **kwargs)


def pending(reason, **kwargs):
    return Outcome(Status.PENDING, (reason,), **kwargs)


def insufficient(coverage, **kwargs):
    if coverage.widened:
        return Outcome(Status.UNSUPPORTED, (Reason.NO_SUPPORT,), coverage=coverage, **kwargs)
    return review(Reason.SEARCH_INCOMPLETE, coverage=coverage, **kwargs)


def parse_assessment(response, question, evidence, eligible):
    if not validator("model-response").is_valid(response) or response["questionId"] != question.id:
        raise ValueError("The provider returned an invalid question response.")
    selected = response["selectedOptionIndex"]
    if selected is not None and selected >= len(question.options):
        raise ValueError("Selected option is out of range.")
    eligible = set(eligible)
    inputs = premises_for(question)

    def spans(raw):
        required = evidence.closure(raw)
        if not eligible.issuperset(raw) or not eligible.issuperset(required):
            raise ValueError("The provider cited evidence outside the request.")
        return required

    verdicts = {}
    for item in response["optionJudgments"]:
        index = item["optionIndex"]
        if index in verdicts or index >= len(question.options):
            raise ValueError("Duplicate or out-of-range option judgment.")
        refs = spans(item["spanIds"])
        truth = item["judgment"]
        if truth != "unknown" and not refs:
            raise ValueError("A truth claim requires cited textbook evidence.")
        verdicts[index] = Judgment(index, truth, refs)
    if len(verdicts) != len(question.options):
        raise ValueError("Every option requires an explicit assessment.")
    steps = []
    for index, row in enumerate(response["steps"]):
        refs = spans(row["spanIds"])
        before = tuple(row["previousStepIndices"])
        premise = tuple(row["premiseIds"])
        if not row["claim"].strip() or len(row["claim"]) > 600 or not set(premise).issubset(inputs) or any(
            source >= index for source in before
        ) or not (refs or before) or (index and 0 not in before):
            raise ValueError("An inference has invalid or ungrounded premises.")
        steps.append(Step(row["claim"].strip(), refs, premise, before))
    return response["outcome"], selected, tuple(verdicts[index] for index in range(len(question.options))), spans(
        response["necessarySpanIds"]), tuple(steps)


def _qty(text):
    match = QUANTITY.fullmatch(text)
    if not match or match.group(2).lower() not in UNITS:
        return None
    amount, unit = match.groups()
    family, scale = UNITS[unit.lower()]
    return family, Decimal(amount) * Decimal(scale)


def check_numeric(question, texts):
    stem = question.representative.stem
    if not APPROX.search(stem):
        return None, ""
    options = [_qty(option.text) for option in question.options]
    if any(option is None for option in options):
        return None, ""
    context = question.representative.case_text + " " + stem
    base = re.findall(r"\bbaseline\s*(?:of|is|=|:)\s*([+-]?\d+(?:\.\d+)?\s+[A-Za-zµμ]+)", context, re.I)
    if len(base) != 1 or not (amount := _qty(base[0])):
        return -1, ""
    candidates = []
    # This deterministic branch implements explicitly stated baseline arithmetic only.
    for text in texts:
        if re.search(r"\b(?:unless|if|except|only if)\b", text, re.I):
            continue
        match = re.search(r"\b(add|subtract)\s+([+-]?\d+(?:\.\d+)?\s+[A-Za-zµμ]+)\s+(to|from)\s+(?:the\s+)?baseline\b",
                          text, re.I)
        if not match:
            continue
        op, addition, connector = match.groups()
        if (op.lower(), connector.lower()) not in {("add", "to"), ("subtract", "from")}:
            continue
        qualifier = text[:match.start()].strip().casefold()
        if qualifier.startswith("for ") and qualifier[4:] not in context.casefold():
            continue
        if converted := _qty(addition):
            if converted[0] == amount[0]:
                candidates.append((converted[1], op.casefold(), addition, match.group()))
    computed = {(amount[1] + (mod if op == "add" else -mod), operation) for mod, op, _, operation in candidates}
    if len(computed) != 1 or any(value[0] != amount[0] for value in options):
        return -1, ""
    target, operation = computed.pop()
    distances = [abs(target - option[1]) for option in options]
    closest = [index for index, distance in enumerate(distances) if distance == min(distances)]
    if len(closest) != 1:
        return -1, ""
    return closest[0], f"Apply “{operation}” to {base[0]}. The result is {target.normalize():f} in normalized units. The closest choice is {question.options[closest[0]].text}."


def _derived(question, primitive):
    memo = {}

    def visit(i):
        if i in memo:
            return memo[i]
        compound = question.compounds[i]
        if not compound:
            memo[i] = primitive[i], {i}
            return memo[i]
        parts = [visit(n) for n in compound.indices]
        required = set().union(*(ids for _, ids in parts))
        states = [judgment for judgment, _ in parts]
        if compound.op == "none":
            truth = "supported" if all(item == "contradicted" for item in states) else (
                "contradicted" if "supported" in states else "unknown")
            if truth == "contradicted":
                required = next(ids for state, ids in parts if state == "supported")
        elif compound.op == "or":
            truth = "supported" if "supported" in states else (
                "contradicted" if all(state == "contradicted" for state in states) else "unknown")
            if truth == "supported":
                required = next(ids for state, ids in parts if state == "supported")
        else:
            truth = "supported" if all(state == "supported" for state in states) else (
                "contradicted" if "contradicted" in states else "unknown")
            if truth == "contradicted":
                required = next(ids for state, ids in parts if state == "contradicted")
        if compound.only and truth == "supported":
            outside = {n for n, node in enumerate(question.compounds) if node is None and n not in required}
            if any(primitive[n] == "supported" for n in outside):
                truth, required = "contradicted", outside
            elif any(primitive[n] != "contradicted" for n in outside):
                truth = "unknown"
            else:
                required = required | outside
        memo[i] = truth, required
        return memo[i]

    return [visit(i) for i in range(len(primitive))]


def _select_choice(question, resolved, polarity):
    target = "contradicted" if polarity == "negative" else "supported"
    valid = [i for i, (truth, _) in enumerate(resolved) if truth == target]
    if polarity == "positive":
        def leaves(index):
            node = question.compounds[index]
            if not node or node.op not in {"and", "all"}:
                return {index}
            return set().union(*(leaves(ref) for ref in node.indices))

        composites = [i for i in valid if question.compounds[i] and question.compounds[i].op in {"and", "all"}]
        valid = [i for i in valid if not any(leaves(i) < leaves(other) for other in composites)]
    return valid


def _weak_quantifier(question, index, texts):
    if question.kind == "true_false":
        phrase = question.representative.stem
    else:
        phrase = question.options[index].text
    return UNIVERSAL.search(phrase) and any(WEAK.search(text) for text in texts) and not any(UNIVERSAL.search(text) for text in texts)


def evaluate(question: Question, evidence: Evidence, allowed, proposal, verification, coverage: Coverage,
             *, material_ocr=False, selected_proof=None, check_candidate=False):
    if question.issues:
        return Outcome(Status.REVIEW, question.issues, coverage=coverage)
    polarity = polarity_for(question)
    if polarity == "ambiguous":
        return review(Reason.SCOPE_UNPROVEN, polarity=polarity, coverage=coverage)
    core = {"coverage": coverage, "polarity": polarity}
    try:
        p_out, p_selected, proposed, p_needed, p_steps = parse_assessment(proposal, question, evidence, allowed)
        v_out, v_selected, verified, v_needed, v_steps = parse_assessment(verification, question, evidence, allowed)
    except (ValueError, TypeError, KeyError):
        return review(Reason.INVALID_PROOF, **core)
    if proposal["polarity"] != polarity or verification["polarity"] != polarity or "conflict" in {p_out, v_out}:
        return review(Reason.CONFLICT, **core)
    combined = []
    for new, old in zip(verified, proposed):
        shared = order_unique((*new.spans, *old.spans))
        if {new.truth, old.truth} == {"supported", "contradicted"}:
            return review(Reason.CONFLICT, partial=shared, **core)
        truth = new.truth if new.truth == old.truth else "unknown"
        combined.append(Judgment(new.index, truth, new.spans if truth != "unknown" else shared))
    primitive = [result.truth for result in combined]
    resolved = _derived(question, primitive)
    judgments = tuple(replace(item, truth=resolved[i][0], spans=evidence.closure(
        span_id for j in sorted(resolved[i][1]) for span_id in combined[j].spans))
                      if question.compounds[i] else item for i, item in enumerate(combined))
    partial = order_unique(span_id for item in judgments for span_id in item.spans)
    details = {**core, "judgments": judgments, "partial": partial}

    def missing_scope(reason):
        if check_candidate:
            return insufficient(coverage, polarity=polarity, partial=partial)
        return review(reason, **details)

    if check_candidate and material_ocr:
        return review(Reason.OCR_AMBIGUOUS, **details)
    if check_candidate and (v_out in {"needs_evidence", "rejected"} or not v_needed or not set(v_needed) <= set(p_needed)):
        return insufficient(coverage, polarity=polarity, partial=partial)
    for index, node in enumerate(question.compounds):
        if not node or resolved[index][0] != "unknown":
            continue
        if node.op == "none" and sum(resolved[ref][0] == "contradicted" for ref in node.indices) >= 2:
            return missing_scope(Reason.NONE_PARTIAL)
        if node.op == "all" and any(resolved[ref][0] == "supported" for ref in node.indices):
            return missing_scope(Reason.ALL_PARTIAL)
        if node.only and all(resolved[ref][0] == "supported" for ref in node.indices):
            return missing_scope(Reason.SCOPE_UNPROVEN)
    candidates = _select_choice(question, resolved, polarity)
    if len(candidates) > 1:
        return review(Reason.CONFLICT, **details)
    if material_ocr:
        return review(Reason.OCR_AMBIGUOUS, **details)
    if not candidates:
        if check_candidate:
            return insufficient(coverage, polarity=polarity, partial=partial)
        if not coverage.widened or coverage.incomplete:
            return review(Reason.SEARCH_INCOMPLETE, **details)
        return Outcome(Status.UNSUPPORTED, (Reason.NO_SUPPORT,), **details)
    chosen = candidates[0]
    if p_selected != chosen or v_selected != chosen or p_out != "candidate" or v_out != "verified":
        return review(Reason.CONFLICT, **details)
    if bool(p_steps) != bool(v_steps):
        return review(Reason.INVALID_PROOF, **details)
    if question.kind == "true_false" and primitive[1 - chosen] != "contradicted":
        return missing_scope(Reason.SCOPE_UNPROVEN)
    if not p_needed or not v_needed:
        return review(Reason.INVALID_PROOF, **details)
    required_atoms = resolved[chosen][1]
    if polarity == "negative":
        direct_text = " ".join(evidence.texts(verified[chosen].spans))
        if CLOSED.search(direct_text) and not EXPLICIT_NEGATIVE.search(direct_text):
            if any(i != chosen and resolved[i][0] != "supported" for i in range(len(resolved))):
                return missing_scope(Reason.SCOPE_UNPROVEN)
            required_atoms = set().union(*(atoms for _, atoms in resolved))
    v_support = evidence.closure((*[s for i in sorted(required_atoms) for s in verified[i].spans],
                                   *[s for step in v_steps for s in step.span_ids]))
    p_support = evidence.closure((*[s for i in sorted(required_atoms) for s in proposed[i].spans],
                                   *[s for step in p_steps for s in step.span_ids]))
    if not v_support or not set(v_support).issubset(v_needed) or not set(p_support).issubset(p_needed):
        return review(Reason.INVALID_PROOF, **details)
    needs = []
    for support, reported, steps in ((v_support, v_needed, v_steps), (p_support, p_needed, p_steps)):
        if support == p_support and steps and p_support != v_support:
            continue  # An independent derivation needs verifier-confirmed dependencies.
        if support != v_support:
            # The verifier must explicitly corroborate the proposer proof's original spans.
            corroboration = {evidence.spans[span].text for span in v_support}
            if not all(evidence.spans[span].text in corroboration for span in support):
                continue
        texts = evidence.texts(support)
        all_text = " ".join(texts)
        if polarity == "negative" and not (CLOSED.search(all_text) or EXPLICIT_NEGATIVE.search(all_text)):
            if check_candidate:
                return missing_scope(Reason.SCOPE_UNPROVEN)
            return Outcome(Status.UNSUPPORTED if coverage.widened and not coverage.incomplete else Status.REVIEW,
                           (Reason.NO_SUPPORT if coverage.widened and not coverage.incomplete else Reason.SCOPE_UNPROVEN,),
                           **details)
        ranking_stem = re.sub(r"\bbest (?:describes?|defines?|explains?)\b", "", question.representative.stem, flags=re.I)
        if question.kind != "true_false" and RANKING.search(ranking_stem) and not RANK_EVIDENCE.search(all_text):
            return missing_scope(Reason.RANKING_UNPROVEN)
        if _weak_quantifier(question, chosen, texts) or (
            CAUSAL.search(question.representative.stem) and not CAUSAL.search(all_text)
        ):
            return missing_scope(Reason.SCOPE_UNPROVEN)
        numeric, calculation = check_numeric(question, texts)
        if numeric is not None:
            if numeric != chosen or not steps:
                return review(Reason.NUMERIC_AMBIGUOUS, **details)
            steps = (replace(steps[0], claim=calculation), *steps[1:])
        explanation = " ".join(step.claim for step in steps) if steps else "Textbook evidence supports this selection. See the cited passages."
        premise_ids = order_unique(premise for step in steps for premise in step.premise_ids)
        premises = premises_for(question)
        proof_id = "p-" + digest([question.id, support, [step.wire() for step in steps]])[:24]
        needs.append(Proof(proof_id, support, tuple(s for s in reported if s not in support),
                           tuple((premise, premises[premise]) for premise in premise_ids), steps, explanation))
    proof = evidence.select(needs, selected_proof)
    if proof is None:
        return review(Reason.INVALID_PROOF, **details)
    low_quality = any(evidence.spans[span_id].quality == "medium" for span_id in proof.necessary)
    confidence_reasons = ("Independent assessments agree",) + (("Confirmed OCR",) if low_quality else ()) + (
        ("Evidence-bound inference",) if proof.steps else ("Directly anchored textbook text",)
    )
    return Outcome(Status.DIRECT if proof.direct else Status.INFERRED, (), chosen, proof,
                   partial, judgments, coverage, "medium" if low_quality or proof.steps else "high",
                   confidence_reasons, polarity)


def assess(question, evidence, provider, ids, coverage, *, context=(), material_ocr=False, guard=lambda: None):
    if question.issues:
        return Outcome(Status.REVIEW, question.issues, coverage=coverage)
    payload = evidence.payload(question, ids, context=context)
    allowed = tuple(row["id"] for row in payload["bookSpans"])
    verify_candidate = getattr(provider, "verify_candidate", None)
    if verify_candidate and payload["polarity"] == "ambiguous":
        return review(Reason.SCOPE_UNPROVEN, polarity=payload["polarity"], coverage=coverage)
    if verify_candidate and not allowed:
        return insufficient(coverage, polarity=payload["polarity"])
    p_response = provider.propose(payload)
    guard()
    if verify_candidate:
        polarity = payload["polarity"]
        try:
            verdict, selected, judgments, cited, _ = parse_assessment(p_response, question, evidence, allowed)
        except (ValueError, TypeError, KeyError):
            return review(Reason.INVALID_PROOF, polarity=polarity, coverage=coverage)
        if verdict == "conflict" or p_response["polarity"] != polarity:
            return review(Reason.CONFLICT, polarity=polarity, coverage=coverage)
        if verdict != "candidate" or selected is None or not cited:
            partial = order_unique((*cited, *(ref for item in judgments for ref in item.spans)))
            if material_ocr:
                return review(Reason.OCR_AMBIGUOUS, polarity=polarity, coverage=coverage, partial=partial)
            return insufficient(coverage, polarity=polarity, partial=partial)
        v_response = verify_candidate(payload, (selected, cited))
    else:
        v_response = provider.verify(payload)
    return evaluate(question, evidence, allowed, p_response, v_response, coverage, material_ocr=material_ocr,
                    check_candidate=bool(verify_candidate))


def display_outcome(raw, evidence, nodes):
    try:
        anchor = evidence.position(raw.proof)
    except ValueError:
        return replace(raw, status=Status.REVIEW, reasons=(Reason.RECONFIRM,), selected=None), None, ()
    chapter = chapter_at(nodes, anchor)
    if raw.chapter_override:
        node_map = {node.id: node for node in nodes}
        node = node_map.get(raw.chapter_override)
        chain = []
        while node and node.id not in {item.id for item in chain}:
            chain.append(node)
            node = node_map.get(node.parent_id)
        if chain:
            chapter = tuple(reversed(chain))
    if raw.status in VERIFIED and not chapter:
        raw = replace(raw, status=Status.REVIEW, reasons=(Reason.UNCLASSIFIED,), selected=None)
    return raw, anchor, chapter


def sort_key(item):
    point, ordinal = item
    return (point is None, point, ordinal)
