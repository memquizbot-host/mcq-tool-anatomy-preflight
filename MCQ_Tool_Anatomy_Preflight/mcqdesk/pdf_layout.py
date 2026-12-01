from __future__ import annotations

from contextlib import contextmanager
from ctypes import byref, c_int
from dataclasses import dataclass
from pathlib import Path
import re
from statistics import median
from threading import RLock
import unicodedata

import pypdfium2 as pdfium

Box = tuple[float, float, float, float]
PDF_LOCK = RLock()
PDFIUM_VERSION = str(pdfium.PYPDFIUM_INFO)


@dataclass(frozen=True)
class GlyphLine:
    text: str
    bbox: Box
    native_start: int | None = None
    native_end: int | None = None
    region: str = "text"
    quality: str = "high"
    alternatives: tuple[str, ...] = ()

    @property
    def x(self):
        return self.bbox[0]

    @property
    def y(self):
        return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def height(self):
        return self.bbox[3] - self.bbox[1]


class PasswordRequired(ValueError):
    pass


@contextmanager
def open_pdf(source: Path | bytes, *, password=None, maximum_pages=None):
    with PDF_LOCK:
        try:
            document = pdfium.PdfDocument(source, password=password)
        except pdfium.PdfiumError as error:
            if getattr(error, "err_code", None) in {pdfium.raw.FPDF_ERR_PASSWORD, pdfium.raw.FPDF_ERR_SECURITY} or (
                "password" in str(error).lower()
            ):
                raise PasswordRequired("Enter the PDF password or choose an unlocked copy.") from error
            raise ValueError("This PDF could not be opened. Choose a readable PDF copy.") from error
        try:
            if not len(document):
                raise ValueError("The PDF contains no physical pages.")
            if maximum_pages and len(document) > maximum_pages:
                raise ValueError(f"This PDF has {len(document)} physical pages. The limit is {maximum_pages}.")
            yield document
        finally:
            document.close()


def position_on_page(page, x: float, y: float) -> tuple[float, float]:
    """Use the same native transform as PDFium rendering, including crop and rotation."""
    horizontal = c_int()
    vertical = c_int()
    size = 100_000
    ok = pdfium.raw.FPDF_PageToDevice(page, 0, 0, size, size, 0, x, y, byref(horizontal), byref(vertical))
    if not ok:
        raise ValueError("PDF coordinates could not be normalized.")
    return horizontal.value / size, vertical.value / size


def normal_box(page, bounds) -> Box:
    left, bottom, right, top = bounds
    a, b = position_on_page(page, left, bottom), position_on_page(page, right, top)
    x0, x1 = sorted((a[0], b[0]))
    y0, y1 = sorted((a[1], b[1]))
    return tuple(round(min(1.0, max(0.0, value)), 5) for value in (x0, y0, x1, y1))


def join_boxes(boxes) -> Box:
    boxes = tuple(boxes)
    return (min(box[0] for box in boxes), min(box[1] for box in boxes),
            max(box[2] for box in boxes), max(box[3] for box in boxes))


def contains(box: Box, line: Box, padding=0.005) -> bool:
    cx, cy = (line[0] + line[2]) / 2, (line[1] + line[3]) / 2
    return box[0] - padding <= cx <= box[2] + padding and box[1] - padding <= cy <= box[3] + padding


def render_page(page, scale=1.6):
    bitmap = page.render(scale=scale)
    try:
        return bitmap.to_pil().convert("RGB")
    finally:
        bitmap.close()


def native_lines(page) -> list[GlyphLine]:
    found = []
    textpage = page.get_textpage()
    horizontal, vertical = page.get_size()
    chars, boxes, offsets = [], [], []
    # A line break or a geometrically disconnected run starts a new region.
    # Device coordinates are used for anchors and native coordinates for text assembly.
    previous = None
    unit = max(horizontal, vertical)

    def flush():
        nonlocal previous
        text = unicodedata.normalize("NFC", "".join(chars)).strip()
        if text and boxes:
            quality = "low" if "\ufffd" in text else "high"
            found.append(GlyphLine(text, join_boxes(boxes), offsets[0], offsets[-1] + 1, quality=quality))
        chars.clear()
        boxes.clear()
        offsets.clear()
        previous = None

    try:
        for index in range(textpage.count_chars()):
            scalar = pdfium.raw.FPDFText_GetUnicode(textpage, index)
            char = chr(scalar) if 0 < scalar <= 0x10ffff else "\ufffd"
            if char in "\r\n\f":
                flush()
                continue
            if char.isspace():
                if chars:
                    chars.append(" ")
                continue
            if unicodedata.category(char) in {"Cc", "Cs", "Cf"}:
                continue
            try:
                left, bottom, right, top = textpage.get_charbox(index)
            except pdfium.PdfiumError:
                continue
            if right <= left or top <= bottom:
                continue
            if previous:
                last_left, last_bottom, last_right, last_top = previous
                height = max(top - bottom, last_top - last_bottom, 1)
                gap = left - last_right
                if abs(bottom - last_bottom) > max(4, height * .55) or left < last_left - 4 or gap > max(unit * .017, height * 2.05):
                    flush()
                elif gap > max(2, height * .46) and chars and chars[-1] != " ":
                    chars.append(" ")
            box = normal_box(page, (left, bottom, right, top))
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            chars.append(char)
            boxes.append(box)
            offsets.append(index)
            previous = (left, bottom, right, top)
        flush()
    finally:
        textpage.close()
    # Some PDF text encodes shadows or repeated drawing operations at the same position.
    unique = {}
    for item in found:
        key = (item.text, *(round(coordinate, 3) for coordinate in item.bbox))
        unique.setdefault(key, item)
    return list(unique.values())


def baseline_rows(lines: list[GlyphLine]) -> list[list[GlyphLine]]:
    rows: list[list[GlyphLine]] = []
    for line in sorted(lines, key=lambda item: (item.y, item.x)):
        if rows and abs(line.y - median(item.y for item in rows[-1])) <= max(.003, line.height * .55):
            rows[-1].append(line)
        else:
            rows.append([line])
    return [sorted(row, key=lambda item: item.x) for row in rows]


def order_lines(lines: list[GlyphLine]) -> list[GlyphLine]:
    """Divide the page into bands, then read full columns before crossing the gutter."""
    result = []
    band = []

    def flush():
        if not band:
            return
        for split in (.50, .47, .54, .43, .58):
            left = [line for line in band if line.bbox[2] < split + .012]
            right = [line for line in band if line.x > split + .015]
            if len(left) < 2 or len(right) < 2 or len(left) + len(right) != len(band):
                continue
            overlap = min(max(line.y for line in left), max(line.y for line in right)) - max(
                min(line.y for line in left), min(line.y for line in right)
            )
            if overlap > .009:
                for column in (left, right):
                    result.extend(line for row in baseline_rows(column) for line in row)
                band.clear()
                return
        result.extend(line for row in baseline_rows(band) for line in row)
        band.clear()

    for row in baseline_rows(lines):
        if any(line.region in {"table", "note", "figure", "toc", "footer", "objective"}
               or (line.x < .18 and line.bbox[2] > .52)
               or re.match(r"^(?:Part\s+[IVXLCDM]+|Chapter\s*\d+)[ :.-]", line.text, re.I) for line in row):
            flush()
            result.extend(row)
        else:
            band.extend(row)
    flush()
    return result


def page_objects(page) -> tuple[list[Box], list[Box]]:
    paths, images = [], []
    for obj in page.get_objects(filter=(pdfium.raw.FPDF_PAGEOBJ_PATH, pdfium.raw.FPDF_PAGEOBJ_IMAGE), max_depth=4):
        try:
            box = normal_box(page, obj.get_bounds())
        except (pdfium.PdfiumError, ValueError):
            continue
        (images if obj.type == pdfium.raw.FPDF_PAGEOBJ_IMAGE else paths).append(box)
    return paths, images
