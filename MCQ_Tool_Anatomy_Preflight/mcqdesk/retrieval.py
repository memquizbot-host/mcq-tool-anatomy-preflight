from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Protocol

import numpy as np

from .domain import Reason, digest, encode
from .proof import Coverage, Evidence, order_unique

RETRIEVAL = "dense-2"
WORDS = re.compile(r"[^\W_]+", re.UNICODE)
STOP = {"what", "the", "which", "of", "and", "or", "a", "an", "is", "are", "does", "to", "in", "for",
        "this", "that", "by", "following", "above", "below", "was", "from", "as", "should", "with", "it"}


class ContextLimit(RuntimeError):
    pass


class Encoder(Protocol):
    identity: str
    def embed(self, texts: list[str], *, query: bool) -> np.ndarray: ...


class Reranker(Protocol):
    identity: str
    def rank(self, query: str, documents: list[str]) -> list[float]: ...


def words(text):
    return {word.casefold() for word in WORDS.findall(text)} - STOP


@dataclass(frozen=True)
class Window:
    text: str
    spans: tuple[str, ...]
    page: int
    kind: str


@dataclass(frozen=True)
class Selection:
    span_ids: tuple[str, ...]
    context: tuple[dict, ...]
    coverage: Coverage
    material_ocr: bool = False

    def wire(self):
        return asdict(self)

    @classmethod
    def load(cls, data):
        coverage = data["coverage"]
        return cls(tuple(data["span_ids"]), tuple(data["context"]),
                   Coverage(coverage["widened"], coverage["incomplete"], coverage["queries_run"],
                            tuple(coverage["search_limits"])), bool(data["material_ocr"]))


def windows_for(evidence: Evidence):
    book = evidence.book
    windows = []
    seen = set()

    def append(ids, page, kind, context=None):
        try:
            ids = evidence.closure(ids)
        except ValueError:
            return
        if not ids:
            return
        text = context or " ".join(evidence.texts(ids))
        key = (ids, text)
        if key not in seen:
            seen.add(key)
            windows.append(Window(text, ids, page, kind))

    for page in book.pages:
        spans = [span for span in page.spans if span.eligible]
        if not spans:
            continue
        for index, span in enumerate(spans):
            if span.region in {"text", "note", "ocr"}:
                append((span.id,), page.number, span.region)
            if index >= 1 and span.position.line_rank - spans[index - 1].position.line_rank <= 2:
                append((spans[index - 1].id, span.id), page.number, "adjacent")
        # Coarse page routing windows preserve pointers to every original line used.
        for index in range(0, len(spans), 8):
            append((span.id for span in spans[index:index + 12]), page.number, "page")
        if page.number > 1:
            preceding = [span for span in book.pages[page.number - 2].spans if span.eligible]
            if preceding and not preceding[-1].text.endswith((".", "?", "!", ";")):
                append((preceding[-1].id, spans[0].id), page.number, "carry")
        for index, span in enumerate(spans[:-1]):
            if span.region == "ocr" and "table" in span.text.casefold() and "|" in span.text:
                for row in spans[index + 1:index + 4]:
                    if row.region != "ocr" or "|" not in row.text:
                        break
                    header = span.text.split(":")[-1].split("|")
                    cells = row.text.split("|")
                    if len(cells) == len(header):
                        append((span.id, row.id), page.number, "table",
                               " | ".join(f"{key.strip()}: {cell.strip()}" for key, cell in zip(header, cells)))
    for row in book.tables:
        for cell in row.cells:
            if not cell.spans or cell.spans == row.key_spans:
                continue
            header = " ".join(evidence.texts(cell.headers))
            row_header = "Schedule key" if re.fullmatch(r"S\d+", row.row_key) else "Row key"
            append((*row.key_spans, *cell.headers, *cell.spans),
                   evidence.spans[cell.spans[-1]].position.page, "table-cell",
                   f"{row_header}: {row.row_key} | {header}: {cell.text}")
    return tuple(windows)


def table_contexts(evidence):
    by_span = defaultdict(list)
    for row in evidence.book.tables:
        body = order_unique(span_id for cell in row.cells if not cell.inherited for span_id in cell.spans)
        try:
            ids = evidence.closure((*row.context_spans, *(ref for cell in row.cells for ref in (*cell.headers, *cell.spans))))
        except ValueError:
            continue
        text = list(evidence.texts(row.context_spans))
        for cell in row.cells:
            header = " ".join(evidence.texts(cell.headers))
            text.append(f"{header}: {cell.text}" if header else cell.text)
        context = Window(" | ".join(text), ids, evidence.spans[row.key_spans[0]].position.page, "table")
        for span_id in body:
            by_span[span_id].append(context)
    return by_span


def query_variants(question, *, wide):
    item = question.representative
    stem = item.stem
    context = item.case_text
    options = [option.text for index, option in enumerate(question.options) if not question.compounds[index]]
    seeds = [f"{stem} {context}".strip()]
    if question.kind == "true_false":
        seeds.extend((f"Text that supports this statement: {stem}", f"Text that contradicts this statement: {stem}"))
    else:
        for option in options:
            seeds.append(f"{stem} {option}")
            if wide:
                seeds.extend((option, f"Evidence about {option}, including exclusion, limitation or contradiction. {context}"))
    if wide:
        seeds.append("Textbook explanation, rule, scope and exceptions for: " + stem)
    return order_unique(seed for seed in seeds if seed.strip())


def normalized(matrix):
    matrix = np.asarray(matrix, dtype=np.float32)
    if matrix.ndim != 2 or not np.isfinite(matrix).all() or len(matrix) == 0 or matrix.shape[1] == 0:
        raise ValueError("The local embedding provider returned an invalid matrix.")
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(lengths, np.float32(1e-10))


def index_key(book, encoder):
    return digest([book.sha256, book.extractor, book.ocr, book.table_layout, RETRIEVAL, encoder.identity])


class DenseIndex:
    def __init__(self, evidence, encoder, *, reranker=None, lexical=True, index_folder=None, on_batch=None):
        self.evidence = evidence
        self.windows = windows_for(evidence)
        self.table_contexts = table_contexts(evidence)
        self.encoder = encoder
        self.reranker = reranker
        self.lexical = lexical
        self.terms = [words(window.text) for window in self.windows] if lexical else []
        self.key = index_key(evidence.book, encoder)
        self.identity = digest([self.key, reranker.identity if reranker else "dense-only", lexical])
        self.reused = False
        self.by_page = defaultdict(list)
        for index, window in enumerate(self.windows):
            self.by_page[window.page].append(index)
        if not self.windows:
            self.matrix = None
            return
        cache = Path(index_folder) / f"{self.key}.npy" if index_folder else None
        if cache and cache.is_file():
            try:
                matrix = np.load(cache, allow_pickle=False, mmap_mode="r")
                if matrix.ndim == 2 and matrix.shape[0] == len(self.windows) and matrix.dtype == np.float32 and np.isfinite(matrix).all():
                    self.matrix, self.reused = matrix, True
                    return
            except (OSError, ValueError):
                pass
        batches = []
        for index in range(0, len(self.windows), 16):
            windows = self.windows[index:index + 16]
            batches.append(normalized(encoder.embed([window.text[:2400] for window in windows], query=False)))
            if on_batch:
                on_batch(min(index + 16, len(self.windows)), len(self.windows))
        self.matrix = np.concatenate(batches)
        if self.matrix.shape[0] != len(self.windows):
            raise ValueError("The embedding provider did not return one vector per text.")
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with NamedTemporaryFile(dir=cache.parent, delete=False) as output:
                    temporary = Path(output.name)
                    np.save(output, self.matrix, allow_pickle=False)
                    output.flush()
                    os.fsync(output.fileno())
                temporary.replace(cache)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)

    def choose(self, question, *, wide=False, prior=(), budget=13_500):
        queries = query_variants(question, wide=wide)
        if not self.windows:
            return Selection((), (), Coverage(wide, True, 0, ("No readable eligible textbook windows.",)))
        matrix = normalized(self.encoder.embed(list(queries), query=True))
        if matrix.shape[0] != len(queries) or matrix.shape[1] != self.matrix.shape[1]:
            raise ValueError("Query and book embeddings are incompatible.")
        dense = matrix @ self.matrix.T
        limit = min(len(self.windows), 4 if wide else 2)
        ranks = [sorted(np.argpartition(-row, limit - 1)[:limit], key=lambda index: (-row[index], index)) for row in dense]
        seeds = []
        scores = dense.max(axis=0)
        for depth in range(limit):
            seeds.extend(int(row[depth]) for row in ranks)
        lexical_rank = []
        if self.lexical:
            query_terms = [words(variant) for variant in queries]
            lexical_scores = [max((len(terms & wanted) / max(len(wanted), 1) for wanted in query_terms), default=0)
                              for terms in self.terms]
            lexical_rank = sorted(range(len(lexical_scores)), key=lambda index: (-lexical_scores[index], index))
            lexical_rank = [i for i in lexical_rank[:(9 if wide else 4)] if lexical_scores[i] > 0]
        candidates = list(order_unique((*seeds, *lexical_rank)))
        if wide:
            coarse = [max(indices, key=lambda i: scores[i]) for indices in self.by_page.values()]
            candidates = list(order_unique((*candidates, *sorted(coarse, key=lambda i: -scores[i])[:14])))
        if self.reranker and candidates:
            rerank_scores = self.reranker.rank(queries[0], [self.windows[i].text for i in candidates])
            if len(rerank_scores) != len(candidates) or not np.isfinite(rerank_scores).all():
                raise ValueError("The local reranker did not return valid scores.")
            paired = sorted(zip(candidates, rerank_scores), key=lambda item: (-item[1], -scores[item[0]], item[0]))
            # Retain one dense winner per claim even when the stem-level reranker favors another topic.
            best_per_claim = order_unique(seeds[:len(queries)])
            ranked = [index for index, _ in paired]
            candidates = list(order_unique((*ranked[:4], *best_per_claim, *ranked[4:])))
        ids = set()
        context = {}
        size = len(encode(question.solver_input())) + 300

        def include(span_ids, window=None):
            nonlocal size
            rows = order_unique(row for span_id in span_ids for row in self.table_contexts.get(span_id, ()))
            windows = (window, *rows) if window else rows
            new_windows = [entry for entry in dict.fromkeys(windows) if entry not in context]
            extras = (set(span_ids) | {ref for entry in new_windows for ref in entry.spans}) - ids
            cost = sum(len(self.evidence.spans[span_id].text) + 135 for span_id in extras)
            cost += sum(len(entry.text) + 45 * len(entry.spans) for entry in new_windows)
            if size + cost > budget:
                return False
            ids.update(extras)
            context.update((entry, None) for entry in new_windows)
            size += cost
            return True

        if not include(self.evidence.closure(prior)):
            raise ContextLimit("The question and cited spans exceed the configured local context.")
        for index in candidates:
            window = self.windows[index]
            extras = tuple(span_id for span_id in window.spans if span_id not in ids)
            if not include(window.spans, window if window.kind == "table" else None):
                continue
            if wide:
                for span_id in extras:
                    original = self.evidence.spans[span_id]
                    page = self.evidence.book.pages[original.position.page - 1]
                    neighbors = [span.id for span in page.spans[max(0, original.position.line_rank - 2):original.position.line_rank + 1]
                                 if span.eligible and span.id not in ids]
                    try:
                        include(self.evidence.closure(neighbors))
                    except ValueError:
                        continue
        material = self._ocr_risk(question, ids)
        limits = ["Dense retrieval searched the book index; verification used selected passages."]
        problematic = {"UNREADABLE_PAGE", "EMPTY_OR_UNREADABLE", "OCR_UNREADABLE", "OCR_UNAVAILABLE", "NOT_EXTRACTED"}
        incomplete = not ids or any(problematic.intersection(page.issues) for page in self.evidence.book.pages)
        if incomplete:
            limits.append("Some physical regions could not be searched.")
        missing = sum(not any(set(self.windows[i].spans) <= ids for i in row) for row in ranks)
        if missing:
            limits.append(f"{missing} query routes did not fit the proof context.")
        return Selection(self.evidence.closure(ids), tuple({"text": row.text, "spanIds": list(row.spans)} for row in context),
                         Coverage(wide, incomplete or bool(missing), len(queries), tuple(limits)), material)

    def _ocr_risk(self, question, ids):
        relevant = {
            (self.evidence.spans[id].position.page, self.evidence.spans[id].position.line_rank) for id in ids
        }
        targets = words(question.representative.stem + " " + " ".join(option.text for option in question.options))
        for span in self.evidence.book.spans:
            if span.quality != "low" or span.region not in {"text", "ocr", "table"}:
                continue
            terms = words(" ".join((span.text, *span.alternatives)))
            near = any(page == span.position.page and abs(rank - span.position.line_rank) <= 2 for page, rank in relevant)
            if len(targets & terms) >= (1 if near and span.alternatives else 2):
                return True
        return False
