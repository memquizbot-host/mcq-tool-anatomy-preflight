from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from .analysis import PROMPT_HASH
from .bank import Bank, Option, clean_multiline, labels_in, parse_banks, token_compounds, IMAGE
from .book import Book, EXTRACTOR, TABLE_LAYOUT, extract_book, refresh_tables
from .domain import Reason, Status, digest
from .fixture_provider import FIXTURE_SHA
from .ocr import Tesseract
from .outline import Node, adjust_shared_edges, detect_outline, edit_nodes
from .pdf_layout import PasswordRequired, open_pdf
from .proof import Evidence, Outcome, POLICY, Proof


@dataclass(frozen=True)
class ProjectData:
    snapshot: object
    book: Book
    bank: Bank
    outline: tuple[Node, ...]
    settings: dict

    @classmethod
    def load(cls, snapshot):
        artifacts = snapshot.artifacts
        if not {"book", "bank", "outline"}.issubset(artifacts):
            raise ValueError("Import a book and question bank first.")
        return cls(snapshot, Book.load(artifacts["book"]), Bank.load(artifacts["bank"]),
                   tuple(Node.load(node) for node in artifacts["outline"]), artifacts.get("settings", {}))

    @property
    def questions(self):
        return self.bank.questions


def ocr_for(pack_manifest=None):
    if pack_manifest:
        from .local_models import ModelPack
        pack = ModelPack.load(pack_manifest, verify=True)
        return Tesseract(str(pack.members["ocr"]), pack.members["english"].parent)
    return Tesseract()


def import_sources(project, book_path, bank_paths, *, book_password=None, bank_passwords=None, ocr=None,
                   on_progress=lambda *_: None):
    if Path(book_path).suffix.casefold() != ".pdf":
        raise ValueError("Select one textbook PDF.")
    if not bank_paths:
        raise ValueError("Add at least one PDF, TXT, or compatible JSON question bank.")
    started = perf_counter()
    snapshot = project.snapshot()
    ocr = ocr if ocr is not None else ocr_for(snapshot.artifacts.get("settings", {}).get("manifest"))
    source = project.register_source(Path(book_path), "book")
    copied = project.book_path(source)
    identity = ocr.identity
    key = digest([source.sha256, EXTRACTOR, identity, TABLE_LAYOUT])
    cached = project.cache_get("book_layout", key) or project.cache_get("book_layout", digest([source.sha256, EXTRACTOR, identity]))
    if cached:
        with open_pdf(copied, password=book_password, maximum_pages=400):
            pass
        book = refresh_tables(Book.load(cached), copied, password=book_password)
    else:
        book = extract_book(copied, expected_hash=source.sha256, password=book_password, ocr=ocr,
                            on_page=lambda current, total: on_progress(f"Reading book page {current:,} of {total:,}"))
        if not any(span.eligible and len(span.text.split()) > 1 for span in book.spans):
            raise ValueError("No readable textbook evidence was found. Verify the PDF or install the English OCR pack.")
    project.cache_put("book_layout", key, book.wire())
    on_progress("Parsing ordered question files")
    banks, bank = parse_banks(bank_paths, passwords=bank_passwords, ocr=ocr)
    if not bank.occurrences and not bank.fragments:
        raise ValueError("The question files contain no inspectable data.")
    same_book = snapshot.artifacts.get("book", {}).get("sha256") == book.sha256
    same_geometry = same_book and all(snapshot.artifacts["book"].get(name) == value
                                      for name, value in (("extractor", book.extractor), ("ocr", book.ocr)))
    table_changed = same_geometry and snapshot.artifacts["book"].get("table_layout", 0) != book.table_layout
    nodes = tuple(Node.load(node) for node in snapshot.artifacts["outline"]) if same_geometry else detect_outline(book)
    questions = bank.questions
    former = {q.id: q for q in Bank.load(snapshot.artifacts["bank"]).questions} if "bank" in snapshot.artifacts else {}
    changed = [q.id for q in questions if not same_geometry or q.id not in former or q.solver_input() != former[q.id].solver_input()]
    reconfirmed = {}
    for question_id in changed:
        old = Outcome.load(snapshot.outcomes.get(question_id))
        if old.history:
            reconfirmed[question_id] = Outcome(Status.REVIEW, (Reason.RECONFIRM,), history=old.history).wire()
    if table_changed:
        changed = set(changed) | {q.id for q in questions if not Outcome.load(snapshot.outcomes.get(q.id)).history}
    settings = dict(snapshot.artifacts.get("settings", {}))
    if book.sha256 != FIXTURE_SHA:
        settings.pop("demo", None)
    documents = (source, *banks)
    if documents == snapshot.documents and bank.wire() == Bank.load(snapshot.artifacts["bank"]).wire() and same_geometry and not table_changed:
        return snapshot.revision
    return project.revise(snapshot.revision, "Imported textbook and ordered question sources", documents=documents,
                          artifacts={"book": book.wire(), "bank": bank.wire(), "outline": [node.wire() for node in nodes],
                                     "settings": settings, "import_metrics": {"elapsed": perf_counter() - started,
                                                                             "extractionReused": bool(cached)}},
                          items=[(q.id, q.representative.ordinal) for q in questions], reset=changed,
                          replace=reconfirmed)


def configure(project, *, manifest=None, demo=False, ports=None, groq=False, book_password=None):
    snapshot = project.snapshot(artifact_names=("book", "settings"))
    former = snapshot.artifacts.get("settings", {})
    if groq and (not manifest or demo or ports):
        raise ValueError("Groq verification requires a verified local retrieval pack. Select --pack with --groq.")
    if demo:
        if snapshot.artifacts.get("book", {}).get("sha256") != FIXTURE_SHA:
            raise ValueError("The demonstration runs only on the supplied synthetic textbook.")
        settings = {"demo": True}
    elif manifest:
        from .local_models import ModelPack
        pack = ModelPack.load(manifest, verify=True)
        settings = {"manifest": str(pack.manifest), "pack_identity": pack.identity}
        if groq:
            settings["groq"] = True
    elif ports:
        from .local_models import LocalEndpoint
        if len(ports) != 3:
            raise ValueError("Provide three loopback ports: embedding, reranking and generation.")
        for port in ports:
            LocalEndpoint(port)
        settings = {"ports": list(ports)}
    else:
        settings = {}
    artifacts = {"settings": settings}
    stored_book = snapshot.artifacts.get("book")
    if stored_book and stored_book.get("table_layout", 0) != TABLE_LAYOUT:
        try:
            book = refresh_tables(Book.load(stored_book), project.book_path(snapshot.documents[0]), password=book_password)
        except PasswordRequired:
            if groq or book_password:
                raise
        else:
            artifacts["book"] = book.wire()
    if former == settings and "book" not in artifacts:
        return snapshot.revision
    reset = []
    for id, row in snapshot.outcomes.items():
        outcome = Outcome.load(row)
        if not outcome.history:
            reset.append(id)
    return project.revise(snapshot.revision, "Changed analysis configuration", artifacts=artifacts, reset=reset)


def save_outline(project, expected, **change):
    data = ProjectData.load(project.snapshot(expected, include_outcomes=False))
    tree = adjust_shared_edges(data.outline, **{key: change.get(key) for key in ("node_id", "parent_id", "start", "end")})
    outline = edit_nodes(data.book, tree, **change)
    return project.revise(expected, "Reviewer edited the book map",
                          artifacts={"outline": [node.wire() for node in outline]})


def correct_question(project, expected, occurrence_id, *, stem, labels, case, options, reviewer, reason):
    if not reviewer.strip() or not reason.strip() or not stem.strip():
        raise ValueError("A reviewer, correction reason and question stem are required.")
    data = ProjectData.load(project.snapshot(expected))
    source = next((item for item in data.bank.occurrences if item.id == occurrence_id), None)
    if source is None:
        raise ValueError("Choose an existing question occurrence.")
    if labels and any(not labels_in(label) for label in labels):
        raise ValueError("Use recognized exam labels, for example FINAL 69 or QUIZ.")
    normalized_options = tuple(Option(label, clean_multiline(text)) for label, text in options)
    if len(normalized_options) < 2 or any(not option.text for option in normalized_options):
        raise ValueError("Enter at least two non-empty labeled choices.")
    _, issues = token_compounds(normalized_options)
    if IMAGE.search(" ".join((stem, case, *(option.raw for option in normalized_options)))):
        issues = (*issues, Reason.IMAGE_DEPENDENT)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    original = source.original or {"raw_stem": source.raw_stem, "case_text": source.case_text,
                                   "options": [asdict(option) for option in source.options], "labels": list(source.labels)}
    updated = replace(source, labels=tuple(labels), raw_stem=clean_multiline(stem),
                      case_text=clean_multiline(case), options=normalized_options, issues=issues, original=original,
                      repairs=(*source.repairs, f"Correction by {reviewer.strip()} at {timestamp}: {reason.strip()}"))
    bank = replace(data.bank, occurrences=tuple(updated if item.id == occurrence_id else item for item in data.bank.occurrences))
    previous = {question.id: question.solver_input() for question in data.questions}
    questions = bank.questions
    reset = [question.id for question in questions if previous.get(question.id) != question.solver_input()]
    reconfirm = {}
    for question in questions:
        if question.id in reset:
            old = next((item for item in data.questions if any(source.id == occurrence_id for source in item.occurrences)), None)
            history = Outcome.load(data.snapshot.outcomes.get(old.id)).history if old else ()
            if history and any(item.id == occurrence_id for item in question.occurrences):
                reconfirm[question.id] = Outcome(Status.REVIEW, (Reason.RECONFIRM,), history=history).wire()
    return project.revise(expected, "Reviewer corrected a question occurrence", artifacts={"bank": bank.wire()},
                          items=[(question.id, question.representative.ordinal) for question in questions],
                          reset=reset, replace=reconfirm)


def amend_decision(project, expected, question_id, *, reviewer, reason, mode, selected=None, span_ids=(), chapter=None):
    if not reviewer.strip() or not reason.strip():
        raise ValueError("Enter the reviewer name and a reason.")
    data = ProjectData.load(project.snapshot(expected))
    question = next((item for item in data.questions if item.id == question_id), None)
    if not question:
        raise ValueError("Choose a current question.")
    old = Outcome.load(data.snapshot.outcomes.get(question_id))
    evidence = Evidence(data.book)
    refs = evidence.closure(span_ids)
    if mode == "classification":
        if chapter and chapter not in {node.id for node in data.outline}:
            raise ValueError("Choose a chapter from the current book map.")
        new = replace(old, chapter_override=chapter)
    elif mode in {"manual", "verified"}:
        if selected is None or not 0 <= selected < len(question.options):
            raise ValueError("Choose one of the question's options.")
        if mode == "verified":
            if not refs:
                raise ValueError("Select verifiable textbook lines and confirm they adequately establish the answer.")
            proof = Proof("review-" + digest([question_id, selected, refs, reason])[:20], refs,
                          explanation=reason.strip())
            new = replace(old, status=Status.DIRECT, reasons=(), selected=selected, proof=proof,
                          partial=refs, confidence="high", confidence_reasons=("Reviewer verified the cited source",),
                          manual_spans=(), judgments=())
        else:
            new = replace(old, status=Status.OVERRIDE, reasons=(Reason.MANUAL,), selected=selected, proof=None,
                          partial=refs, manual_spans=refs, confidence="unassessed", confidence_reasons=(), judgments=())
    elif mode == "requeue":
        new = Outcome()
    else:
        raise ValueError("Choose a review action.")
    old_digest = digest(old.wire())
    event = {"reviewer": reviewer.strip(), "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "reason": reason.strip(), "previousStatus": old.status, "newStatus": new.status,
             "oldDecisionDigest": old_digest, "newDecisionDigest": digest(new.wire()), "spanIds": list(refs)}
    new = replace(new, history=(*old.history, event))
    if mode == "requeue":
        # A recheck preserves the audit trail while opening a fresh job lease.
        return project.revise(expected, "Reviewer requested a new analysis", requeue={question_id: new.wire()})
    if mode == "classification" and new.status == Status.PENDING:
        return project.revise(expected, "Reviewer edited editorial classification", requeue={question_id: new.wire()})
    return project.revise(expected, "Reviewer approved a decision change", replace={question_id: new.wire()})


def provider_for(settings, book_hash, stop):
    if settings.get("demo"):
        from .fixture_provider import FixtureProvider
        from .fixture_search import FixtureEncoder, FixtureReranker
        return nullcontext((FixtureEncoder(), FixtureReranker(), FixtureProvider(book_hash)))
    if settings.get("manifest"):
        from .local_models import ModelPack, engines
        if settings.get("groq"):
            from .groq_provider import GroqVerifier
            verifier = GroqVerifier()
        else:
            verifier = None
        pack = ModelPack.load(settings["manifest"], verify=True)
        if pack.identity != settings["pack_identity"]:
            raise ValueError("The selected offline pack changed. Verify and select the new manifest again.")
        return engines(pack, stop=stop, verifier=verifier)
    if settings.get("ports"):
        from .local_models import LocalEmbedder, LocalEndpoint, LocalReranker, LocalVerifier
        embed, rerank, generate = settings["ports"]
        fingerprint = digest(settings)
        return nullcontext((LocalEmbedder(LocalEndpoint(embed), fingerprint + "/embed"),
                            LocalReranker(LocalEndpoint(rerank), fingerprint + "/rerank"),
                            LocalVerifier(LocalEndpoint(generate), fingerprint + "/generate")))
    from .analysis import ModelUnavailable
    raise ModelUnavailable("Select a verified offline model pack to start analysis.")


def engine_metadata(book, settings):
    model = "No configured model"
    embedding = "No configured embeddings"
    if settings.get("demo"):
        model, embedding = "Synthetic demonstration/1", "Synthetic concept encoder/1"
    elif settings.get("pack_identity"):
        model = embedding = settings["pack_identity"]
        if settings.get("groq"):
            from .groq_provider import GroqVerifier
            model = GroqVerifier.identity
    elif settings.get("ports"):
        model = embedding = "User-configured local loopback provider"
    return {"extractor": book.extractor, "ocr": book.ocr, "embedding": embedding, "model": model,
            "prompt": PROMPT_HASH, "policy": POLICY}
