from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from difflib import SequenceMatcher
import re
import unicodedata

from .book import Book, TOC_PAGE
from .domain import Position, digest

SECTION_PREFIX = re.compile(r"^(?:part\s*[ivxlcdm\d]+|chapter\s*[ivxlcdm\d]+|chapter appendix)\s*[:.\- ]+", re.I)
PART = re.compile(r"^part\s*[ivxlcdm\d]+\b", re.I)
CHAPTER = re.compile(r"^chapter\s*(?:\d+|[ivxlcdm]+\b|appendix\b)", re.I)
HEADING_WORDS = re.compile(r"\b(?:is|are|was|were|has|have|will|must|should|can|may|uses?|contains?|requires?)\b", re.I)
ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}


@dataclass(frozen=True)
class Node:
    id: str
    parent_id: str | None
    title: str
    actual_heading: str | None
    start: Position | None
    end: Position | None
    source: str
    confidence: str
    printed_hint: str | None = None
    reviewed: bool = False
    sequence: int = 0
    issue: str = ""

    def wire(self):
        return asdict(self)

    @classmethod
    def load(cls, row):
        return cls(row["id"], row["parent_id"], row["title"], row["actual_heading"],
                   Position.load(row["start"]), Position.load(row["end"]), row["source"], row["confidence"],
                   row["printed_hint"], row["reviewed"], row["sequence"], row["issue"])


def title_key(text):
    plain = SECTION_PREFIX.sub("", unicodedata.normalize("NFKC", text).strip().casefold())
    return " ".join(re.findall(r"[^\W_]+", plain.replace("&", " and "), re.UNICODE))


def print_number(hint):
    if not hint:
        return None
    label = re.split(r"\s*[-–]\s*", hint)[0].upper()
    if label.isdecimal():
        return int(label)
    if not label or any(char not in ROMAN for char in label):
        return None
    total, right = 0, 0
    for char in reversed(label):
        current = ROMAN[char]
        total += current if current >= right else -current
        right = current
    return total


def _toc_entries(book):
    result = []
    for page in book.pages:
        if not page.is_toc:
            continue
        rows = []
        for span in page.spans:
            mid = (span.bbox[1] + span.bbox[3]) / 2
            if rows and abs(rows[-1][0] - mid) <= .006:
                rows[-1][1].append(span)
            else:
                rows.append((mid, [span]))
        for _, row in rows:
            parts = sorted(row, key=lambda span: span.bbox[0])
            text = " ".join(span.text for span in parts)
            match = TOC_PAGE.search(text)
            if match:
                title = text[:match.start()].strip(" .·")
                hint = match.group().strip(" .·")
                if any(word.isalpha() for word in re.findall(r"\w+", title)) and title.lower() not in {"chapter", "page"}:
                    result.append((title, hint, parts[0].bbox[0]))
    return result


def _looks_like_heading(span):
    text = span.text.strip()
    if not span.eligible or span.region != "text" or not text or len(text.split()) > 14:
        return False
    if PART.match(text) or CHAPTER.match(text):
        return True
    if re.search(r"[.!?;]$", text) or HEADING_WORDS.search(text) or text.startswith(("•", "➢")):
        return False
    letters = [char for char in text if char.isalpha()]
    if not letters:
        return False
    center = (span.bbox[0] + span.bbox[2]) / 2
    return (text.isupper() and len(letters) >= 5 or .35 < center < .65 and span.bbox[0] > .22
            and span.bbox[3] - span.bbox[1] > .010 or len(text.split()) <= 5 and text.istitle())


def _is_body(span):
    return span.eligible and (span.region in {"table", "ocr", "note"} or
           len(span.text.split()) >= 5 and not _looks_like_heading(span) or bool(re.search(r"[.!?]$", span.text)))


def _intro_start(book, heading):
    page = book.pages[heading.position.page - 1]
    next_lines = [span for span in page.spans if span.position > heading.position]
    if any(span.region == "objective" for span in next_lines[:4]):
        return None
    for span in next_lines:
        if _is_body(span):
            return span.position
    return None


def _chapter_cover(book, key, printed_page, after):
    if printed_page is None:
        return None
    covers = []
    # Printed labels are local hints. Confirm the title on an objectives
    # page before moving the body boundary to the consecutive physical page.
    for page in book.pages[max(0, printed_page.number - 3):printed_page.number + 2]:
        if not any(span.region == "objective" for span in page.spans):
            continue
        cover = next((span for span in page.spans
                      if span.position >= after and span.eligible and title_key(span.text) == key), None)
        if cover is None or page.number >= len(book.pages):
            continue
        following = book.pages[page.number]
        if following.is_toc or any(span.region == "objective" for span in following.spans[:6]):
            continue
        this_printed, next_printed = print_number(page.printed), print_number(following.printed)
        if this_printed is None or next_printed != this_printed + 1:
            continue
        if abs(following.number - printed_page.number) > 2:
            continue
        body = next((span for span in following.spans if _is_body(span)), None)
        if body and any(_looks_like_heading(span) for span in following.spans[:8]):
            covers.append((cover, body.position))
    return covers[0] if len(covers) == 1 else None


def _topic_words(label):
    connectors = {"a", "an", "and", "at", "by", "compartment", "for", "from", "in", "of", "on", "region", "the", "to"}
    return {word.rstrip("s") for word in label.split() if len(word) > 2 and word not in connectors}


def _match(book, title, hint, after, *, part=False, chapter=False):
    key = title_key(title)
    printed = print_number(hint)
    matching_pages = [page for page in book.pages if printed is not None and not page.is_toc
                      and print_number(page.printed) == printed]
    printed_page = matching_pages[0] if len(matching_pages) == 1 else None
    options = []
    topic = _topic_words(key)
    for page in book.pages:
        if page.is_toc or page.number < after.page or not page.spans:
            continue
        if not part and printed_page and abs(page.number - printed_page.number) > (3 if chapter else 1):
            continue
        print_page = print_number(page.printed)
        for span in page.spans:
            if span.position < after or not span.eligible or span.region != "text":
                continue
            actual = title_key(span.text)
            if not actual:
                continue
            similarity = 1.0 if actual == key else SequenceMatcher(None, actual, key).ratio()
            heading_like = _looks_like_heading(span)
            shared_terms = topic & _topic_words(actual)
            top_heading = span.position.line_rank <= 3 and span.bbox[0] > .22
            printed_topic = (not part and not chapter and printed_page is page and heading_like
                             and span.position.line_rank <= 12
                             and (len(shared_terms) >= 2 or bool(shared_terms) and top_heading and len(topic) <= 2))
            if not printed_topic and (similarity < .76 or (similarity < .97 and not heading_like)):
                continue
            start = _intro_start(book, span)
            if start is None:
                continue
            hint_bonus = max(0.0, .14 - .038 * abs(print_page - printed)) if (print_page and printed) else 0.0
            heading_bonus = (.04 if heading_like else 0) + (.13 if printed_topic else 0)
            options.append((similarity + hint_bonus + heading_bonus, similarity, span, start))
    if options:
        options.sort(key=lambda row: (-row[0], row[2].position))
        score, similarity, heading, start = options[0]
        if len(options) > 1 and options[1][0] == score and options[1][2].position.page > heading.position.page + 2:
            return None, None, "Competing body headings require review.", "low"
        return heading, start, "", "high" if similarity >= .93 else "medium"
    if chapter:
        cover_match = _chapter_cover(book, key, printed_page, after)
        if cover_match:
            cover, start = cover_match
            return cover, start, "Objectives page followed by chapter exposition.", "medium"
    if part and printed_page and printed_page.number >= after.page:
        body = [span for span in printed_page.spans if _is_body(span)]
        if body:
            return None, body[0].position, "", "medium"
    return None, None, "No corroborated body start. Review the printed range.", "low"


def detect_outline(book: Book) -> tuple[Node, ...]:
    entries = _toc_entries(book)
    nodes = []
    if entries:
        parents = {}
        last_heading = Position(1, 1)
        last_structural_heading = last_heading
        for index, (title, hint, indentation) in enumerate(entries):
            if PART.match(title):
                depth = 0
            elif CHAPTER.match(title):
                depth = 1 if 0 in parents and PART.match(parents[0].title) else 0
            else:
                depth = 1 + max((level for level, node in parents.items() if PART.match(node.title) or CHAPTER.match(node.title)), default=-1)
                # Additional indentation under a named ToC subsection carries its depth.
                if index and indentation - entries[index - 1][2] > .025 and not (
                    PART.match(entries[index - 1][0]) or CHAPTER.match(entries[index - 1][0])
                ):
                    prior = nodes[-1]
                    depth = 1 + next(level for level, node in parents.items() if node.id == prior.id)
            parent = parents.get(depth - 1)
            is_part = bool(PART.match(title))
            is_chapter = bool(CHAPTER.match(title))
            structural = is_part or is_chapter
            after = last_structural_heading if structural else last_heading
            heading, start, issue, confidence = _match(book, title, hint, after, part=is_part, chapter=is_chapter)
            if structural:
                last_heading = heading.position if heading else start or after
                if start:
                    last_structural_heading = heading.position if heading else start
            elif heading:
                last_heading = heading.position
            node = Node("n-" + digest([book.sha256, "toc", index, title])[:20], parent.id if parent else None,
                        title, heading.text if heading else None, start, None, "toc", confidence, hint,
                        start is not None and confidence != "low", index, issue)
            nodes.append(node)
            parents = {level: value for level, value in parents.items() if level < depth}
            parents[depth] = node
    else:
        for index, (title, page_number, level) in enumerate(book.bookmarks):
            if not 1 <= page_number <= len(book.pages):
                continue
            heading, start, _, confidence = _match(book, title, book.pages[page_number - 1].printed, Position(page_number, 1))
            if start and start.page <= page_number + 2:
                parent = next((node.id for node in reversed(nodes) if node.sequence < level), None) if level else None
                nodes.append(Node("n-" + digest([book.sha256, "bookmark", index, title])[:20], parent,
                                  title, heading.text, start, None, "inferred", confidence,
                                  book.pages[page_number - 1].printed, False, level, "Bookmark proposal. Confirm range."))
        known = {node.start for node in nodes}
        for page in book.pages:
            accepted = 0
            for span in page.spans:
                if not _looks_like_heading(span):
                    continue
                start = _intro_start(book, span)
                if start is None or start in known or title_key(span.text) in {"index", "contents"}:
                    continue
                if accepted and not CHAPTER.match(span.text):
                    continue
                node = Node("n-" + digest([book.sha256, "heading", span.id])[:20], None, span.text.strip(),
                            span.text, start, None, "inferred", "medium", page.printed, False, len(nodes),
                            "Body heading proposal. Confirm range.")
                nodes.append(node)
                known.add(start)
                accepted += 1
        if not nodes:
            first = next((span for span in book.spans if _is_body(span)), None)
            if first:
                nodes.append(Node("n-" + digest([book.sha256, "whole"])[:20], None, "Book body", None, first.position,
                                  None, "inferred", "low", None, False, 0, "Confirm the scope of the book body."))
    # Unlabeled section titles can be corroborated by a resolved first child.
    for index in range(len(nodes) - 1, -1, -1):
        node = nodes[index]
        child_start = min((child.start for child in nodes if child.parent_id == node.id and child.start), default=None)
        if child_start and (node.start is None or child_start < node.start) and PART.match(node.title):
            nodes[index] = replace(node, start=child_start, confidence="medium", reviewed=True,
                                   issue="Part start follows its first corroborated child.")
    return fill_ranges(nodes, book.endpoint)


def fill_ranges(nodes, endpoint):
    result = {}
    children = {}
    for node in nodes:
        children.setdefault(node.parent_id, []).append(node)

    def visit(parent, parent_start, parent_end):
        siblings = sorted(children.get(parent, ()), key=lambda node: (node.start is None, node.start or endpoint, node.sequence))
        for i, node in enumerate(siblings):
            if node.start is None or parent_start and node.start < parent_start or node.start >= parent_end:
                result[node.id] = replace(node, end=None, reviewed=False,
                                          issue=node.issue or "Range falls outside its parent.")
                visit(node.id, parent_start, parent_end)
                continue
            later = next((sibling.start for sibling in siblings[i + 1:] if sibling.start is not None), parent_end)
            end = min(later, parent_end)
            if end <= node.start:
                result[node.id] = replace(node, end=None, reviewed=False, issue="Conflicting start anchors.")
                visit(node.id, parent_start, parent_end)
                continue
            result[node.id] = replace(node, end=end)
            visit(node.id, node.start, end)

    visit(None, None, endpoint)
    return tuple(result.get(node.id, node) for node in nodes)


def edit_nodes(book, nodes, *, node_id=None, title, parent_id=None, start=None, end=None, sequence=None):
    existing = {node.id: node for node in nodes}
    if not title.strip():
        raise ValueError("An outline title is required.")
    if node_id and node_id not in existing:
        raise ValueError("Unknown outline node.")
    former = existing.get(node_id)
    if parent_id and parent_id not in existing:
        raise ValueError("Choose an existing parent node.")
    ancestor = parent_id
    while ancestor:
        if ancestor == node_id:
            raise ValueError("An outline node cannot be its own ancestor.")
        ancestor = existing[ancestor].parent_id
    if (start is None) != (end is None):
        raise ValueError("Provide both range anchors or leave both unresolved.")
    if start:
        physical = {span.position for span in book.spans}
        if start not in physical or end not in physical | {book.endpoint} or end <= start:
            raise ValueError("Range anchors must be ordered physical reading lines in this book.")
        if parent_id:
            parent = existing[parent_id]
            if not parent.start or not parent.end or start < parent.start or end > parent.end:
                raise ValueError("Resolve the parent range first and keep the child within it.")
        for sibling in nodes:
            if sibling.id != node_id and sibling.parent_id == parent_id and sibling.start and sibling.end:
                if start < sibling.end and sibling.start < end:
                    raise ValueError("This range overlaps a sibling. Adjust that boundary first.")
        for child in nodes:
            if child.parent_id == node_id and child.start and child.end and (child.start < start or child.end > end):
                raise ValueError("Adjust child ranges before shrinking their parent.")
    replacement = Node(node_id or "n-" + digest([book.sha256, "human", len(nodes), title])[:20],
                       parent_id, title.strip(), former.actual_heading if former else None, start, end,
                       "human", "high" if start else "low", former.printed_hint if former else None, start is not None,
                       sequence if sequence is not None else (former.sequence if former else len(nodes)),
                       "" if start else "Reviewer left the range unresolved.")
    return tuple(replacement if node.id == node_id else node for node in nodes) if former else (*nodes, replacement)


def chapter_at(nodes, point):
    if point is None:
        return ()
    latest = {node.id: node for node in nodes}
    choices = []
    for node in nodes:
        if not node.start or not node.end or not node.reviewed or not node.start <= point < node.end:
            continue
        chain = [node]
        while chain[-1].parent_id and chain[-1].parent_id in latest:
            parent = latest[chain[-1].parent_id]
            if parent in chain or not parent.reviewed or not parent.start or not parent.end or not parent.start <= point < parent.end:
                break
            chain.append(parent)
        if chain[-1].parent_id is None:
            choices.append(tuple(reversed(chain)))
    maximum = max(map(len, choices), default=0)
    deepest = [chain for chain in choices if len(chain) == maximum]
    return deepest[0] if len(deepest) == 1 else ()


def adjust_shared_edges(nodes, *, node_id, parent_id, start, end):
    """Move touching sections as one edit while preserving their common parent bounds."""
    original = {node.id: node for node in nodes}
    node = original.get(node_id)
    if not node or parent_id != node.parent_id or not node.start or not node.end or not start or not end:
        return nodes
    result = dict(original)

    def adjust(id, field, former, current):
        target = result[id]
        if getattr(target, field) != former or former == current:
            return
        updated = replace(target, **{field: current})
        if not updated.start or not updated.end or updated.start >= updated.end:
            raise ValueError("A shared boundary would collapse another section.")
        result[id] = updated
        for child in original.values():
            if child.parent_id == id:
                adjust(child.id, field, former, current)

    if start != node.start:
        for sibling in original.values():
            if sibling.id != node.id and sibling.parent_id == parent_id:
                adjust(sibling.id, "end", node.start, start)
        for child in original.values():
            if child.parent_id == node.id:
                adjust(child.id, "start", node.start, start)
    if end != node.end:
        for sibling in original.values():
            if sibling.id != node.id and sibling.parent_id == parent_id:
                adjust(sibling.id, "start", node.end, end)
        for child in original.values():
            if child.parent_id == node.id:
                adjust(child.id, "end", node.end, end)
    for id, updated in result.items():
        if updated == original[id]:
            continue
        parent = result.get(updated.parent_id)
        if parent and parent.id != node.id and parent.start and parent.end and (
            updated.start < parent.start or updated.end > parent.end
        ):
            raise ValueError("A shared boundary would move a section outside its parent.")
        for child in result.values():
            if child.parent_id == id and child.start and child.end and (
                child.start < updated.start or child.end > updated.end
            ):
                raise ValueError("Adjust the descendant range before moving this boundary.")
        result[id] = replace(updated, source="human")
    return tuple(result[previous.id] for previous in nodes)
