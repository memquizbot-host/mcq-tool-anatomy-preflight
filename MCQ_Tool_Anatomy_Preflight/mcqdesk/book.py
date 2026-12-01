from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from itertools import pairwise
from pathlib import Path
import re
from statistics import median

import pypdfium2 as pdfium

from .domain import Position, digest, file_hash
from .ocr import OcrUnavailable
from .pdf_layout import (
    PDFIUM_VERSION, Box, GlyphLine, baseline_rows, contains, native_lines, open_pdf, order_lines, page_objects, render_page,
)

EXTRACTOR = f"pdfium-{PDFIUM_VERSION}/layout-1"
TABLE_LAYOUT = 1
FIGURE = re.compile(r"^(?:fig(?:ure)?\.?\s*\d|illustration\s*\d|decorative figure\b)", re.I)
OBJECTIVE = re.compile(r"^(?:I\.?L\.?O\.?S\.?|(?:learning )?objectives|by the end of this chapter)\b", re.I)
PRACTICE = re.compile(r"^(?:review questions|practice questions|self[- ]assessment|answer key|test yourself)\s*[:.]?$", re.I)
NOTE = re.compile(r"^(?:note\s*\((\d+)\)|n\s*\.\s*b\s*\.)", re.I)
PAGE_LABEL = re.compile(r"(?:\d{1,4}|[ivxlcdm]{1,8})", re.I)
TOC_PAGE = re.compile(r"\s+(?:[.·]{2,}\s*)?(?:\d{1,4}|[ivxlcdm]{1,8})(?:\s*[-–]\s*(?:\d{1,4}|[ivxlcdm]{1,8}))?$", re.I)
TOC_TITLE = re.compile(r"^(?:table of contents|contents|index)$", re.I)


@dataclass(frozen=True)
class Span:
    id: str
    position: Position
    bbox: Box
    text: str
    region: str = "text"
    quality: str = "high"
    depends: tuple[str, ...] = ()
    alternatives: tuple[str, ...] = ()
    native_start: int | None = None
    native_end: int | None = None

    @property
    def eligible(self):
        return self.region in {"text", "table", "note", "ocr"} and self.quality in {"high", "medium"}

    @property
    def source(self):
        return self.region if self.region in {"ocr", "table", "note"} else "text"

    @classmethod
    def load(cls, row):
        return cls(row["id"], Position.load(row["position"]), tuple(row["bbox"]), row["text"],
                   row["region"], row["quality"], tuple(row["depends"]), tuple(row["alternatives"]),
                   row["native_start"], row["native_end"])


@dataclass(frozen=True)
class Page:
    number: int
    width: float
    height: float
    rotation: int
    crop: Box
    printed: str | None
    spans: tuple[Span, ...]
    issues: tuple[str, ...] = ()
    is_toc: bool = False

    @classmethod
    def load(cls, row):
        return cls(row["number"], row["width"], row["height"], row["rotation"], tuple(row["crop"]),
                   row["printed"], tuple(Span.load(span) for span in row["spans"]), tuple(row["issues"]), row["is_toc"])


@dataclass(frozen=True)
class TableCell:
    text: str
    spans: tuple[str, ...]
    headers: tuple[str, ...]
    inherited: bool = False


@dataclass(frozen=True)
class TableRow:
    cells: tuple[TableCell, ...]
    row_key: str
    key_spans: tuple[str, ...]
    context_spans: tuple[str, ...] = ()


@dataclass(frozen=True)
class Book:
    sha256: str
    pages: tuple[Page, ...]
    tables: tuple[TableRow, ...]
    warnings: tuple[str, ...]
    bookmarks: tuple[tuple[str, int, int], ...]
    extractor: str
    ocr: str
    table_layout: int = 0

    @property
    def spans(self):
        return tuple(span for page in self.pages for span in page.spans)

    @property
    def span_map(self):
        return {span.id: span for span in self.spans}

    @property
    def endpoint(self):
        return Position(len(self.pages), 1 + len(self.pages[-1].spans))

    def wire(self):
        return asdict(self)

    @classmethod
    def load(cls, row):
        tables = tuple(TableRow(tuple(TableCell(cell["text"], tuple(cell["spans"]), tuple(cell["headers"]), cell["inherited"])
                                      for cell in table["cells"]), table["row_key"], tuple(table["key_spans"]),
                                tuple(table.get("context_spans", ())))
                       for table in row["tables"])
        return cls(row["sha256"], tuple(Page.load(page) for page in row["pages"]), tables, tuple(row["warnings"]),
                   tuple(tuple(bookmark) for bookmark in row["bookmarks"]), row["extractor"], row["ocr"],
                   row.get("table_layout", 0))


@dataclass(frozen=True)
class Grid:
    xs: tuple[float, ...]
    ys: tuple[float, ...]
    segmented: bool = False
    titles: tuple[tuple[float, float], ...] = ()

    @property
    def bbox(self):
        return self.xs[0], self.ys[0], self.xs[-1], self.ys[-1]


def grids_from_paths(paths):
    groups = defaultdict(list)
    horizontal = [box for box in paths if box[3] - box[1] <= .005 and box[2] - box[0] > .09]
    for left, top, right, bottom in paths:
        if right - left < .006 and bottom - top > .040:
            groups[(round(top, 3), round(bottom, 3))].append((left + right) / 2)
    grids = []
    for (top, bottom), positions in sorted(groups.items()):
        xs = tuple(sorted(set(round(value, 4) for value in positions)))
        if len(xs) < 3:
            continue
        ys = sorted({round((box[1] + box[3]) / 2, 4) for box in horizontal
                     if top - .005 < (box[1] + box[3]) / 2 < bottom + .005
                     and box[0] >= xs[0] - .01 and box[2] <= xs[-1] + .01})
        if len(ys) >= 3:
            grids.append(Grid(xs, tuple(ys)))
    return grids


def segmented_grids(paths):
    """Join per-row PDF rule rectangles that share the same column boundaries."""
    segments = defaultdict(set)
    horizontal = sorted(box for box in paths if box[3] - box[1] < .005 and box[2] - box[0] > .015)
    for left, top, right, bottom in paths:
        if right - left < .006 and bottom - top > .015:
            segments[round(top, 3), round(bottom, 3)].add(round((left + right) / 2, 4))
    def covers(y, xs):
        edge = xs[0]
        for left, top, right, bottom in horizontal:
            if left > edge + .0025:
                break
            if abs((top + bottom) / 2 - y) < .0025:
                edge = max(edge, right)
                if edge >= xs[-1] - .0025:
                    return True
        return False

    bands = []
    for (top, bottom), positions in sorted(segments.items()):
        xs = tuple(sorted(positions))
        if len(xs) < 2 or xs[-1] - xs[0] < .15:
            continue
        if covers(top, xs) and covers(bottom, xs):
            bands.append((xs, top, bottom))
    grids = []
    for xs, top, bottom in bands:
        if len(xs) < 3:
            continue
        previous = grids[-1] if grids else None
        if previous and previous.xs == xs and abs(previous.ys[-1] - top) < .0025:
            grids[-1] = replace(previous, ys=(*previous.ys, bottom))
            continue
        titles = []
        edge = top
        # A title is physically enclosed by the same outer rules and directly touches the grid.
        for sides, start, end in reversed(bands):
            if sides == (xs[0], xs[-1]) and abs(end - edge) < .0025 and (end - start) < .06:
                titles.insert(0, (start, end))
                edge = start
                if len(titles) == 2:
                    break
        grids.append(Grid(xs, (top, bottom), segmented=True, titles=tuple(titles)))
    return grids


def table_grids(paths):
    continuous = grids_from_paths(paths)
    segmented = [grid for grid in segmented_grids(paths) if not any(
        min(grid.xs[-1], old.xs[-1]) - max(grid.xs[0], old.xs[0]) > .01
        and min(grid.ys[-1], old.ys[-1]) - max(grid.ys[0], old.ys[0]) > .01
        for old in continuous)]
    return sorted((*continuous, *segmented), key=lambda grid: grid.ys[0])


def is_toc(lines, continued=False):
    joined = [" ".join(line.text for line in row) for row in baseline_rows(lines)]
    plausible = [row for row in joined if TOC_PAGE.search(row) and re.search(r"[A-Za-z]{3,}", row)]
    categorical = sum(bool(re.match(r"^(?:part|chapter)\b", row, re.I)) for row in plausible)
    title = any(TOC_TITLE.fullmatch(line.text.strip()) for line in lines[:10])
    return len(plausible) >= 3 and (title and categorical >= 2 or continued and categorical >= 3)


def printed_label(lines):
    eligible = [line for line in lines if PAGE_LABEL.fullmatch(line.text.strip())
                and (line.y >= .88 or line.y <= .07)]
    return eligible[-1].text if eligible else None


def eligible_raster(lines, *, full_page, near_figure):
    if near_figure:
        return False
    if full_page:
        return bool(lines)
    if any(re.search(r"\btable\b|\|", line.text, re.I) for line in lines):
        return len(lines) >= 2
    # A detached image of a paragraph needs coherent prose rather than standalone labels.
    return sum(len(line.text.split()) >= 7 and not FIGURE.search(line.text) for line in lines) >= 2


def _read_page(page, ocr, previous_toc, allow_toc):
    native = native_lines(page)
    paths, images = page_objects(page)
    grids = grids_from_paths(paths)
    toc = allow_toc and is_toc(native, previous_toc)
    label = printed_label(native)
    raster_lines = []
    issues = []
    figures = [line for line in native if FIGURE.match(line.text)]
    # Overlapping tiles of a full scanned page are best OCR'd by one page pass.
    onscreen = [box for box in images if (box[2] - box[0]) * (box[3] - box[1]) >= .006]
    regions = [(0, 0, 1, 1)] if not native and onscreen else list(dict.fromkeys(onscreen))
    for box in regions:
        inside = [line for line in native if contains(box, line.bbox)]
        if len(inside) >= 4:
            continue
        near_figure = any(box[0] - .04 < figure.x < box[2] and (
            contains(box, figure.bbox) or min(abs(figure.y - box[1]), abs(figure.y - box[3])) < .026
        ) for figure in figures)
        if near_figure:
            continue
        if ocr is None:
            issues.append("OCR_DISABLED")
            continue
        try:
            full = box == (0, 0, 1, 1)
            recognized = ocr.region(page, box, full=full)
        except OcrUnavailable:
            issues.append("OCR_UNAVAILABLE")
            continue
        eligible = eligible_raster(recognized, full_page=full, near_figure=near_figure)
        for new in recognized:
            twin = next((line for line in inside if abs(line.y - new.y) < .012 and abs(line.x - new.x) < .03), None)
            if twin and twin.text.casefold() == new.text.casefold():
                continue
            if twin and new.quality in {"high", "medium"}:
                native = [replace(line, quality="low", alternatives=(new.text,)) if line is twin else line for line in native]
                issues.append("OCR_DISAGREEMENT")
                continue
            raster_lines.append(new if eligible else replace(new, region="figure"))
        if eligible and any(line.quality == "low" for line in recognized):
            issues.append("OCR_DISAGREEMENT")
        if full and not recognized:
            issues.append("OCR_UNREADABLE")
    if not native and not raster_lines:
        issues.append("EMPTY_OR_UNREADABLE")
    native = sorted(native + raster_lines, key=lambda line: (line.y, line.x))
    if not toc and allow_toc:
        toc = is_toc(native, previous_toc)
        label = label or printed_label(native)
    in_objectives = False
    in_practice = False
    prior_figure = None
    classified = []
    for line in native:
        region = line.region
        if OBJECTIVE.match(line.text):
            in_objectives = True
        elif in_objectives and line.text == line.text.upper() and len(line.text.split()) >= 3 and line.height >= .017:
            in_objectives = False
        if PRACTICE.fullmatch(line.text):
            in_practice = True
        if toc:
            region = "toc"
        elif label == line.text and (line.y >= .88 or line.y <= .07):
            region = "footer"
        elif in_objectives:
            region = "objective"
        elif in_practice:
            region = "practice"
        elif FIGURE.match(line.text):
            region = "figure"
            prior_figure = line.y
        elif region == "figure" or any(contains(box, line.bbox) and any(
            box[0] - .05 < figure.x < box[2] and abs(figure.y - box[1]) < .07 for figure in figures
        ) for box in paths if box[2] - box[0] > .10 and box[3] - box[1] > .04):
            region = "figure"
        elif NOTE.match(line.text):
            region = "note"
        elif any(contains(grid.bbox, line.bbox, 0) for grid in grids):
            region = "table"
        elif prior_figure and region == "ocr" and line.y - prior_figure < .045:
            region = "figure"
        classified.append(replace(line, region=region))
    return order_lines(classified), paths, label, tuple(dict.fromkeys(issues)), toc


def _grid_rows(page, grid):
    cells = []
    table_text = [span for span in page.spans if span.eligible and (grid.segmented or span.region == "table")]
    for y0, y1 in pairwise(grid.ys):
        row = []
        for x0, x1 in pairwise(grid.xs):
            spans = tuple(span for span in table_text if contains((x0, y0, x1, y1), span.bbox, 0))
            row.append((" ".join(span.text for span in spans), tuple(span.id for span in spans)))
        if any(cell[0] for cell in row):
            cells.append(row)
    return cells


def _merged_grid_cell(rows, previous, split_points):
    """Propagate a vertical merged cell only where the shared border is absent."""
    for column, merged in enumerate(split_points):
        if merged and not rows[column][0] and previous[column][0]:
            rows[column] = previous[column]


def link_tables(pages, grids, paths):
    result = []
    previous_grid = None
    for page, current_grids, page_paths in zip(pages, grids, paths):
        for grid in current_grids:
            rows = _grid_rows(page, grid)
            if not rows:
                continue
            prior = previous_grid
            empty_key_fragment = not rows[0][0][0] and any(cell[0] for cell in rows[0][1:])
            geometry_agrees = prior and len(prior["grid"].xs) == len(grid.xs) and all(
                abs(a - b) < .012 for a, b in zip(prior["grid"].xs, grid.xs)
            )
            page_continuity = (geometry_agrees and prior["page"] + 1 == page.number and prior["grid"].ys[-1] > .68
                          and grid.ys[0] < .20 and not any(
                              span.region == "text" and span.bbox[3] < grid.ys[0] for span in page.spans
                          ))
            section_continuity = (geometry_agrees and grid.titles and prior["page"] == page.number
                                  and abs(grid.titles[0][0] - prior["grid"].ys[-1]) < .0025)
            explicit_header = len(rows) > 1 and (rows[0][0][0].casefold() in {
                "schedule", "code", "id", "name", "feature", "category", "group", "criteria", "item", "type"
            } or (rows[0][0][0].casefold() == "muscle" and {"origin", "insertion"} <= {
                text.casefold() for text, _ in rows[0][1:]}))
            section = tuple(span.id for span in page.spans if span.eligible and any(
                contains((grid.xs[0], top, grid.xs[-1], bottom), span.bbox, 0) for top, bottom in grid.titles))
            if (page_continuity or section_continuity) and not explicit_header:
                headers = prior["headers"]
                section = section or prior["section"]
                if page_continuity and empty_key_fragment and prior["index"] is not None:
                    former = result[prior["index"]]
                    fragment = rows.pop(0)
                    merged_cells = tuple(
                        TableCell(" ".join(filter(None, (cell.text, new[0]))), cell.spans + new[1], cell.headers, cell.inherited)
                        for cell, new in zip(former.cells, fragment)
                    )
                    result[prior["index"]] = replace(former, cells=merged_cells)
            elif explicit_header:
                headers = rows.pop(0)
            else:
                # Uncorroborated grids are retained as original anchored text without fabricated headers.
                continue
            previous_values = None
            last_index = None
            body_offset = len(grid.ys) - len(rows) - 1
            for row_index, row in enumerate(rows):
                current = list(row)
                if previous_values:
                    boundary = grid.ys[min(body_offset + row_index, len(grid.ys) - 2)]
                    split_points = []
                    for x0, x1 in pairwise(grid.xs):
                        center = (x0 + x1) / 2
                        has_border = any(p[0] < center < p[2] and abs((p[1] + p[3]) / 2 - boundary) < .0035
                                         and p[3] - p[1] < .006 for p in page_paths)
                        split_points.append(not has_border)
                    _merged_grid_cell(current, previous_values, split_points)
                if not current[0][0]:
                    previous_values = current
                    continue
                last_index = len(result)
                result.append(TableRow(tuple(
                    TableCell(value, ids, headers[col][1], not row[col][0] and bool(value))
                    for col, (value, ids) in enumerate(current)
                ), current[0][0], current[0][1], section))
                previous_values = current
            previous_grid = {"grid": grid, "headers": headers, "index": last_index, "page": page.number,
                             "section": section}
    return tuple(result)


def refresh_tables(book, path, *, password=None):
    """Upgrade stored rule geometry without changing existing span IDs or line ranks."""
    if book.table_layout == TABLE_LAYOUT:
        return book
    with open_pdf(path, password=password, maximum_pages=400) as document:
        all_paths = []
        for page in book.pages:
            if not any(span.eligible for span in page.spans):
                all_paths.append([])
                continue
            with closing(document[page.number - 1]) as original:
                all_paths.append(page_objects(original)[0])
    grids = [table_grids(paths) for paths in all_paths]
    return replace(book, tables=link_tables(book.pages, grids, all_paths), table_layout=TABLE_LAYOUT)


def extract_book(path: Path, *, expected_hash=None, password=None, ocr=None, on_page=None, selected_pages=None):
    book_hash = file_hash(path)
    if expected_hash and book_hash != expected_hash:
        raise ValueError("The book changed since registration. Select the original PDF.")
    ocr_identity = ocr.identity if ocr else "disabled"
    pages, grids, all_paths = [], [], []
    bookmarks = []
    warning = []
    with open_pdf(path, password=password, maximum_pages=400) as document:
        try:
            for bookmark in document.get_toc():
                if bookmark.page_index is not None:
                    bookmarks.append((bookmark.title, bookmark.page_index + 1, bookmark.level))
        except (ValueError, pdfium.PdfiumError):
            warning.append("Unreadable PDF bookmarks.")
        total = len(document)
        for index in range(total):
            number = index + 1
            if selected_pages is not None and number not in selected_pages:
                pages.append(Page(number, 0, 0, 0, (0, 0, 0, 0), None, (), ("NOT_EXTRACTED",)))
                grids.append([])
                all_paths.append([])
                continue
            page = None
            try:
                page = document[index]
                lines, paths, printed, issues, toc = _read_page(page, ocr, bool(pages and pages[-1].is_toc), index < 36)
                width, height = page.get_size()
                spans = []
                for rank, line in enumerate(lines, 1):
                    span_id = "s-" + digest([book_hash, EXTRACTOR, ocr_identity, number, rank, line.bbox, line.text])[:24]
                    spans.append(Span(span_id, Position(number, rank), line.bbox, line.text, line.region, line.quality,
                                      alternatives=line.alternatives, native_start=line.native_start, native_end=line.native_end))
                note_refs = {}
                for span in spans:
                    for match in re.finditer(r"\bsee note\s*\((\d+)\)", span.text, re.I):
                        note_refs.setdefault(match.group(1), []).append(span.id)
                spans = [replace(span, depends=tuple(note_refs.get(match.group(1), ())))
                         if span.region == "note" and (match := NOTE.match(span.text)) and
                         len(note_refs.get(match.group(1), ())) == 1 else span for span in spans]
                pages.append(Page(number, width, height, page.get_rotation(), page.get_bbox(), printed, tuple(spans), issues, toc))
                grids.append(table_grids(paths))
                all_paths.append(paths)
            except (pdfium.PdfiumError, ValueError):
                warning.append(f"Physical page {number} could not be completely extracted.")
                pages.append(Page(number, 0, 0, 0, (0, 0, 0, 0), None, (), ("UNREADABLE_PAGE",)))
                grids.append([])
                all_paths.append([])
            finally:
                if page is not None:
                    page.close()
            if on_page:
                on_page(number, total)
    frequent = Counter(
        (span.text.casefold(), round(span.bbox[0], 1), span.bbox[1] > .85)
        for page in pages for span in page.spans
        if span.region == "text" and (span.bbox[1] < .041 or span.bbox[1] > .91)
    )
    pages = [replace(page, spans=tuple(
        replace(span, region="footer") if span.region == "text"
        and (span.bbox[1] < .041 or span.bbox[1] > .91)
        and frequent[(span.text.casefold(), round(span.bbox[0], 1), span.bbox[1] > .85)] >= 3 else span
        for span in page.spans)) for page in pages]
    labels = [(page.number, int(page.printed)) for page in pages if page.printed and page.printed.isdecimal()]
    for (physical, printed), (following, later) in pairwise(labels):
        if following == physical + 1 and later != printed + 1:
            warning.append(f"Printed pagination changes between physical pages {physical} and {following}.")
    for a, b in pairwise(pages):
        texts = tuple(span.text for span in a.spans if span.eligible)
        if len(texts) >= 5 and texts == tuple(span.text for span in b.spans if span.eligible):
            warning.append(f"Physical pages {a.number} and {b.number} appear duplicated.")
    return Book(book_hash, tuple(pages), link_tables(pages, grids, all_paths), tuple(warning), tuple(bookmarks),
                EXTRACTOR, ocr_identity, TABLE_LAYOUT)


def book_image(path: Path, physical_page, *, scale=1.3, password=None):
    with open_pdf(path, password=password) as document:
        if not 1 <= physical_page <= len(document):
            raise ValueError("Choose a physical page within the PDF.")
        page = document[physical_page - 1]
        try:
            return render_page(page, scale)
        finally:
            page.close()
