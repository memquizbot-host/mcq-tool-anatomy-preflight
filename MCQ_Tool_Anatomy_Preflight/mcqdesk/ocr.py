from __future__ import annotations

from collections import defaultdict
import csv
from difflib import SequenceMatcher
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .domain import file_hash
from .pdf_layout import Box, GlyphLine, join_boxes, render_page


class OcrUnavailable(RuntimeError):
    pass


def spelling(text):
    return " ".join(text.casefold().split())


class Tesseract:
    """OCR invokes a fixed executable and arguments. Documents never become command text."""

    def __init__(self, executable=None, tessdata=None, timeout=25):
        self.executable = executable or shutil.which("tesseract")
        self.tessdata = Path(tessdata) if tessdata else None
        self.timeout = timeout

    @property
    def identity(self):
        if not self.executable:
            return "unavailable"
        try:
            executable = Path(self.executable).resolve()
            process = subprocess.run([str(executable), "--version"], check=True, capture_output=True,
                                     text=True, timeout=5)
            trained = self.tessdata or Path(os.environ.get("TESSDATA_PREFIX", "/usr/share/tesseract-ocr/5/tessdata"))
            english = trained / "eng.traineddata"
            return f"{process.stdout.splitlines()[0]}:{file_hash(executable)}:{file_hash(english) if english.is_file() else 'system-data'}"
        except (OSError, subprocess.SubprocessError, IndexError):
            return "unavailable"

    def pass_lines(self, page, box: Box, *, dpi: int, psm: int) -> list[tuple[GlyphLine, float]]:
        if not self.executable:
            raise OcrUnavailable("English OCR is unavailable. Install the offline OCR pack.")
        image = render_page(page, dpi / 72)
        width, height = image.size
        x0, y0, x1, y1 = (round(box[i] * (width if i % 2 == 0 else height)) for i in range(4))
        if x1 - x0 < 8 or y1 - y0 < 8:
            return []
        with tempfile.TemporaryDirectory(prefix="mcq-ocr-") as folder:
            source = Path(folder) / "crop.png"
            image.crop((x0, y0, x1, y1)).save(source, dpi=(dpi, dpi))
            command = [self.executable, str(source), "stdout", "-l", "eng", "--psm", str(psm)]
            if self.tessdata:
                command.extend(("--tessdata-dir", str(self.tessdata)))
            command.append("tsv")
            try:
                process = subprocess.run(command, check=True, capture_output=True, encoding="utf-8",
                                         errors="replace", timeout=self.timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError) as error:
                raise OcrUnavailable("English OCR could not read the crop. Check the OCR pack or retry.") from error
        groups = defaultdict(list)
        for row in csv.DictReader(StringIO(process.stdout), delimiter="\t", quoting=csv.QUOTE_NONE):
            if row.get("level") != "5" or not (row.get("text") or "").strip():
                continue
            try:
                confidence = float(row["conf"])
                left, top, w, h = (int(row[key]) for key in ("left", "top", "width", "height"))
            except (ValueError, TypeError, KeyError):
                continue
            bounds = ((x0 + left) / width, (y0 + top) / height, (x0 + left + w) / width, (y0 + top + h) / height)
            groups[(row["block_num"], row["par_num"], row["line_num"])].append((row["text"].strip(), confidence, bounds))
        return [(GlyphLine(" ".join(word for word, _, _ in words),
                           join_boxes(bounds for _, _, bounds in words), region="ocr"),
                 min(confidence for _, confidence, _ in words))
                for words in groups.values()]

    def region(self, page, box: Box, *, full=False) -> list[GlyphLine]:
        first = self.pass_lines(page, box, dpi=240, psm=3 if full else 6)
        second = self.pass_lines(page, box, dpi=310, psm=4 if full else 11)
        return reconcile(first, second)


def reconcile(first, second):
    """Require agreement for proof-eligible OCR and retain competing readings on failure."""
    primary, competing = (first, second) if first else (second, first)
    result = []
    used = set()
    for line, score in primary:
        near = [(index, other, confidence) for index, (other, confidence) in enumerate(competing)
                if index not in used and abs(line.y - other.y) < max(.010, line.height)
                and abs(line.x - other.x) < .065]
        match = max(near, key=lambda item: SequenceMatcher(None, spelling(line.text), spelling(item[1].text)).ratio(),
                    default=None)
        if match:
            index, other, confidence = match
            used.add(index)
            if spelling(line.text) == spelling(other.text) and max(confidence, score) >= 72:
                result.append(GlyphLine(line.text, line.bbox, region="ocr", quality="medium"))
            else:
                best, alternate = (line, other) if score >= confidence else (other, line)
                result.append(GlyphLine(best.text, best.bbox, region="ocr", quality="low", alternatives=(alternate.text,)))
        else:
            result.append(GlyphLine(line.text, line.bbox, region="ocr", quality="low"))
    result.extend(GlyphLine(line.text, line.bbox, region="ocr", quality="low")
                  for index, (line, _) in enumerate(competing) if index not in used)
    return result
