from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import tempfile
from xml.sax.saxutils import escape
from zipfile import ZipFile

from . import __version__
from .domain import Status, file_hash
from .outline import chapter_at
from .proof import Evidence, Outcome, VERIFIED, display_outcome, order_unique, polarity_description, sort_key
from .resources import validator
from .workflow import ProjectData, engine_metadata

REPORT_NAMES = {"txt": "Report.txt", "pdf": "Report.pdf", "docx": "Report.docx"}
DEFAULT_FORMATS = ("txt", "pdf", "docx", "json")
APPENDIX = (
    (Status.UNSUPPORTED, "Unsupported questions"),
    (Status.REVIEW, "Questions requiring review"),
    (Status.PENDING, "Pending analysis"),
    (Status.OVERRIDE, "Manual decisions"),
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
ITEM_ID = re.compile(r"(?m)^Item (q-[0-9a-f]+)\s*$")


def span_tag(span):
    return f"ref_{span.id.replace('-', '_')}"


def exhibit(span):
    return f"PDF p{span.position.page}, line {span.position.line_rank}"


def record_span(span, evidence):
    return {"id": span.id, "bookSha256": evidence.book.sha256, **span.position.wire(),
            "bbox": list(span.bbox), "excerpt": span.text, "source": span.source, "quality": span.quality,
            "dependsOnSpanIds": list(evidence.requires.get(span.id, ()))}


def option_text(options, index):
    return f"{options[index].label}. {options[index].text}"


def _occurrence(o):
    previous = o.original
    repairs = list(o.repairs)
    if previous:
        repairs.append(f"Current question wording: {o.raw_stem}")
        repairs.append(f"Current case wording: {o.case_text}")
        repairs.append("Current choices: " + " | ".join(f"{opt.label}. {opt.raw}" for opt in o.options))
        repairs.append("Current exam labels: " + " | ".join(o.labels))
    return {"id": o.id, "file": o.file, "originalNumber": o.original_number,
            "sourceLabels": previous["labels"] if previous else list(o.labels),
            "rawStem": previous["raw_stem"] if previous else o.raw_stem,
            "caseText": previous["case_text"] if previous else o.case_text,
            "rawOptions": [f"{opt['label']}. {opt['raw']}" for opt in previous["options"]] if previous else
                          [f"{opt.label}. {opt.raw}" for opt in o.options],
            "importOrdinal": o.ordinal, "firstInputPage": o.first_page, "lastInputPage": o.last_page,
            "firstInputLine": o.first_line, "lastInputLine": o.last_line, "repairs": repairs}


@dataclass(frozen=True)
class Entry:
    question: object
    verdict: Outcome
    point: object
    chapter: tuple


@dataclass(frozen=True)
class Block:
    text: str
    kind: str = "body"
    links: tuple[tuple[str, str], ...] = ()
    bookmark: str | None = None


@dataclass(frozen=True)
class Report:
    revision: int
    blocks: tuple[Block, ...]
    platform: dict
    sidecar: dict
    item_ids: tuple[str, ...]
    partial: bool


def snapshot_report(snapshot):
    data = ProjectData.load(snapshot)
    evidence = Evidence(data.book)
    entries = []
    for question in data.questions:
        raw = Outcome.load(snapshot.outcomes.get(question.id))
        verdict, point, path = display_outcome(raw, evidence, data.outline)
        if verdict.selected is not None and not 0 <= verdict.selected < len(question.options):
            raise ValueError("A saved choice is incompatible with the current question.")
        entries.append(Entry(question, verdict, point, path))
    supported = sorted((item for item in entries if item.verdict.status in VERIFIED),
                       key=lambda item: sort_key((item.point, item.question.representative.ordinal)))
    grouped = {status: [item for item in entries if item.verdict.status == status] for status, _ in APPENDIX}
    display = [*supported, *(item for status, _ in APPENDIX for item in grouped[status])]
    if len(display) != len(entries) or len({item.question.id for item in display}) != len(entries):
        raise ValueError("Canonical questions do not reconcile across status groups.")
    platform_index = {entry.question.id: i for i, entry in enumerate(supported, 1)}
    counts = {
        "occurrences": len(data.bank.occurrences), "canonical": len(entries),
        "duplicates": len(data.bank.occurrences) - len(entries), "supported": len(supported),
        "unsupported": len(grouped[Status.UNSUPPORTED]), "review": len(grouped[Status.REVIEW]),
        "pending": len(grouped[Status.PENDING]), "manualOverride": len(grouped[Status.OVERRIDE]),
        "unparsed": len(data.bank.fragments),
    }
    occurrences = [o.id for item in entries for o in item.question.occurrences]
    if len(occurrences) != counts["occurrences"] or len(set(occurrences)) != len(occurrences):
        raise ValueError("At least one input occurrence was dropped or duplicated.")
    book_name = snapshot.documents[0].name
    partial = bool(counts["pending"])
    blocks = [
        Block("Book-grounded MCQ report", "title"),
        Block(book_name),
        Block(f"Revision {snapshot.revision} | {'Partial snapshot' if partial else 'Completed analysis snapshot'}", "note"),
        Block(f"{counts['occurrences']:,} parsed occurrences | {counts['canonical']:,} canonical questions | "
              f"{counts['duplicates']:,} duplicate occurrences | {counts['unparsed']:,} unparsed fragments"),
        Block(f"{counts['supported']:,} supported | {counts['unsupported']:,} unsupported | {counts['review']:,} review | "
              f"{counts['pending']:,} pending | {counts['manualOverride']:,} manual"),
    ]
    required_spans = set()
    platform_rows = []
    sidecar_rows = []

    def add(entry):
        question, outcome, point, path = entry.question, entry.verdict, entry.point, entry.chapter
        representative = question.representative
        labels = " | ".join(question.labels)
        index = platform_index.get(question.id)
        selected = outcome.selected
        proof = outcome.proof
        grouped_refs = [*(proof.necessary if proof else ()), *(proof.additional if proof else ()), *outcome.partial]
        groups = evidence.closure(span_id for span_id in grouped_refs if span_id in evidence.spans and evidence.spans[span_id].eligible)
        required_spans.update(groups)
        for event in outcome.history:
            required_spans.update(evidence.closure(span_id for span_id in event["spanIds"]
                                                   if span_id in evidence.spans and evidence.spans[span_id].eligible))
        selected_position = "" if point is None else f" | PDF p{point.page}, line {point.line_rank}"
        blocks.append(Block(f"Item {question.id}", "item"))
        blocks.append(Block(f"{outcome.status.label} | {outcome.confidence}{selected_position}", "note"))
        if labels:
            blocks.append(Block(labels, "note"))
        if representative.case_text:
            blocks.append(Block(representative.case_text))
        blocks.append(Block(representative.stem or "Unresolved question stem"))
        judgments = {item.index: item for item in outcome.judgments}
        for i, option in enumerate(question.options):
            judgment = judgments.get(i)
            line = f"{option.label}. {option.text}" + (f" [{judgment.truth}]" if judgment else "")
            refs = tuple((exhibit(evidence.spans[span_id]), span_tag(evidence.spans[span_id]))
                         for span_id in judgment.spans if span_id in evidence.spans) if judgment else ()
            blocks.append(Block(line, "choice", refs))
        if selected is not None and (index or outcome.status == Status.OVERRIDE):
            text = "Manual answer " if outcome.status == Status.OVERRIDE else "Answer "
            blocks.append(Block(text + option_text(question.options, selected), "answer"))
        if outcome.status in VERIFIED and proof:
            blocks.append(Block(proof.explanation))
        polarity = polarity_description(question)
        if polarity:
            blocks.append(Block(polarity, "note"))
        if outcome.reasons:
            blocks.append(Block("Review codes " + ", ".join(outcome.reasons), "note"))
        if outcome.chapter_override:
            blocks.append(Block("Reviewer chapter placement " + " / ".join(node.title for node in path), "note"))
        if outcome.coverage.search_limits:
            blocks.append(Block(" ".join(outcome.coverage.search_limits), "note"))
        if groups:
            necessary = set(proof.necessary) if proof else set()
            refs = [(exhibit(evidence.spans[s]), span_tag(evidence.spans[s])) for s in groups if s in necessary]
            if refs:
                blocks.append(Block("Textbook proof", "note", tuple(refs)))
            other_refs = [(exhibit(evidence.spans[s]), span_tag(evidence.spans[s])) for s in groups if s not in necessary]
            if other_refs:
                blocks.append(Block("Additional or partial references", "note", tuple(other_refs)))
        for occurrence in question.occurrences:
            page = f" | PDF {occurrence.first_page} to {occurrence.last_page}" if occurrence.first_page else ""
            number = occurrence.original_number or "unnumbered"
            labels = " | " + " | ".join(occurrence.labels) if occurrence.labels else ""
            blocks.append(Block(f"Input {occurrence.file} | original {number} | lines {occurrence.first_line or '?'} to "
                                f"{occurrence.last_line or '?'}{page}{labels}", "note"))
            if occurrence.repairs:
                blocks.append(Block(" ".join(occurrence.repairs), "note"))
        if outcome.history:
            event = outcome.history[-1]
            blocks.append(Block(f"Review {event['reviewer']} | {event['timestamp']} | {event['reason']}", "note"))
        if index:
            if not proof or not point or selected is None:
                raise ValueError("An exported platform item is missing a verified selection or anchor.")
            combined = "\n\n".join(field for field in (representative.case_text, representative.stem) if field)
            tags = " | ".join(question.labels)
            reference = " ".join(exhibit(evidence.spans[s]) + "." for s in proof.necessary)
            platform_rows.append({
                "index": index, "questionNumber": str(index), "sectionTitle": " / ".join(node.title for node in path),
                "question": (f"[{tags}] " if tags else "") + combined, "options": [o.text for o in question.options],
                "correctAnswerIndex": selected, "correctAnswerText": question.options[selected].text,
                "explanation": f"{proof.explanation} {reference}",
            })
        secondary_paths = order_unique(tuple(node.title for node in chapter_at(data.outline, evidence.spans[s].position))
                                       for s in groups)
        sidecar_rows.append({
            "id": question.id, "representativeOccurrenceId": representative.id,
            "occurrenceList": [_occurrence(o) for o in question.occurrences], "kind": question.kind,
            "status": outcome.status, "reasons": list(outcome.reasons), "confidence": outcome.confidence,
            "confidenceReasons": list(outcome.confidence_reasons), "chapterIds": [node.id for node in path],
            "chapterPath": [node.title for node in path], "otherChapterPaths": [list(p) for p in secondary_paths
                if p and p != tuple(node.title for node in path)],
            "anchor": point.wire() if point else None, "importOrdinal": representative.ordinal,
            "proof": proof.wire() if proof else None, "partialSpanIds": list(outcome.partial),
            "optionJudgments": [judgment.wire() for judgment in outcome.judgments], "overrides": list(outcome.history),
            "selectedOptionIndex": selected, "platformIndex": index,
            "coverage": {"widened": outcome.coverage.widened, "incomplete": outcome.coverage.incomplete,
                         "searchLimits": list(outcome.coverage.search_limits), "queriesRun": outcome.coverage.queries_run},
        })

    earlier = None
    for entry in supported:
        heading = tuple(node.title for node in entry.chapter)
        if heading != earlier:
            blocks.append(Block(" / ".join(heading), "heading"))
            earlier = heading
        add(entry)
    for status, title in APPENDIX:
        if grouped[status]:
            blocks.append(Block(title, "heading"))
            for entry in grouped[status]:
                add(entry)
    if data.bank.fragments:
        blocks.append(Block("Unparsed source fragments", "heading"))
        for item in data.bank.fragments:
            blocks.append(Block(f"{item.file} | input page {item.page or '?'} | line {item.line or '?'} | {item.reason}"))
            if item.text:
                blocks.append(Block(item.text))
    if required_spans:
        blocks.append(Block("Textbook references", "heading"))
        for span_id in sorted(required_spans, key=lambda id: evidence.spans[id].position):
            span = evidence.spans[span_id]
            blocks.append(Block(f"{exhibit(span)} | {span.source}\n{span.text}", "reference", bookmark=span_tag(span)))
    platform = {
        "generatedBy": f"Book-grounded MCQ Desktop {__version__}", "syllabusBasis": book_name,
        "originalQuestionCount": counts["occurrences"], "questionCount": len(platform_rows),
        "hasSectionTitles": bool(platform_rows), "policy": {
            "priority": "Sort by the last required textbook line, then original input order.",
            "deduplication": "Preserve the earliest exact equivalent and all occurrence provenance in evidence.json.",
            "errors": "Additional outcomes, pending work, manual decisions and input fragments are in evidence.json.",
            "selection": "Include textbook-verified and classified questions with a selected option."
        }, "questions": platform_rows,
    }
    sidecar = {
        "schemaVersion": "1.0.0", "projectId": snapshot.project_id, "revision": snapshot.revision,
        "book": {"name": book_name, "sha256": data.book.sha256, "physicalPages": len(data.book.pages)},
        "engine": engine_metadata(data.book, data.settings), "counts": counts,
        "outline": [{"id": node.id, "parentId": node.parent_id, "title": node.title,
                     "actualHeading": node.actual_heading, "start": node.start.wire() if node.start else None,
                     "endExclusive": node.end.wire() if node.end else None, "source": node.source,
                     "confidence": node.confidence, "printedHint": node.printed_hint} for node in data.outline],
        "spans": [record_span(evidence.spans[s], evidence) for s in sorted(required_spans, key=lambda s: evidence.spans[s].position)],
        "questions": sidecar_rows,
        "unparsed": [{"file": fragment.file, "inputPage": fragment.page, "inputLine": fragment.line,
                      "text": fragment.text, "reason": fragment.reason} for fragment in data.bank.fragments],
    }
    validator("platform-export").validate(platform)
    validator("evidence-export").validate(sidecar)
    if [row["platformIndex"] for row in sidecar_rows if row["platformIndex"]] != list(range(1, len(platform_rows) + 1)):
        raise ValueError("Platform indices do not match the evidence snapshot.")
    for i, row in enumerate(platform_rows, 1):
        if row["index"] != i or row["questionNumber"] != str(i) or row["options"][row["correctAnswerIndex"]] != row["correctAnswerText"]:
            raise ValueError("A platform index or answer text does not match the emitted options.")
    return Report(snapshot.revision, tuple(blocks), platform, sidecar,
                  tuple(entry.question.id for entry in display), partial)


def clean(text):
    # Replace non-printable formatting controls without changing the source meaning.
    return CONTROL.sub("", text)


def txt_output(blocks, output):
    body = []
    for block in blocks:
        links = " ".join(f"[{text}; {mark}]" for text, mark in block.links)
        target = f"[{block.bookmark}] " if block.bookmark else ""
        body.append(clean(f"{target}{block.text}" + (f" {links}" if links else "")))
    output.write_text("\n\n".join(body) + "\n", encoding="utf-8")


def pdf_output(blocks, output):
    from reportlab import __file__ as reportlab_init
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    fonts = Path(reportlab_init).parent / "fonts"
    if "MCQBody" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("MCQBody", fonts / "Vera.ttf"))
        pdfmetrics.registerFont(TTFont("MCQBold", fonts / "VeraBd.ttf"))
    base = ParagraphStyle("base", fontName="MCQBody", fontSize=10, leading=14.3, spaceAfter=6,
                          textColor=colors.HexColor("#132537"), splitLongWords=1, allowWidows=1, allowOrphans=0)
    styles = {
        "title": ParagraphStyle("title", parent=base, fontName="MCQBold", fontSize=20, leading=25, spaceAfter=11),
        "heading": ParagraphStyle("heading", parent=base, fontName="MCQBold", fontSize=14, leading=19, spaceBefore=12,
                                  spaceAfter=6, keepWithNext=True, textColor=colors.HexColor("#0b636a")),
        "item": ParagraphStyle("item", parent=base, fontName="MCQBold", fontSize=9, leading=13,
                               spaceBefore=9, spaceAfter=4, keepWithNext=True),
        "choice": ParagraphStyle("choice", parent=base, leftIndent=13, spaceAfter=3),
        "note": ParagraphStyle("note", parent=base, fontSize=8.5, leading=12.3, spaceAfter=5),
        "answer": ParagraphStyle("answer", parent=base, fontName="MCQBold", spaceBefore=3),
        "reference": ParagraphStyle("reference", parent=base, spaceAfter=10),
    }
    flow = []
    for block in blocks:
        raw = escape(clean(block.text)).replace("\n", "<br/>")
        references = " ".join(f'<a href="#{mark}" color="#0b636a">{escape(label)}</a>' for label, mark in block.links)
        anchor = f'<a name="{block.bookmark}"/>' if block.bookmark else ""
        flow.append(Paragraph(anchor + raw + (f" {references}" if references else ""), styles.get(block.kind, base)))
    document = SimpleDocTemplate(str(output), pagesize=A4, leftMargin=48, rightMargin=48, topMargin=46, bottomMargin=42,
                                 title="Book-grounded MCQ report", author="Book-grounded MCQ Desktop")

    def footer(canvas, doc):
        canvas.setFillColor(colors.HexColor("#506275"))
        canvas.setFont("MCQBody", 8)
        canvas.drawRightString(A4[0] - 48, 24, f"Page {doc.page}")

    document.build(flow, onFirstPage=footer, onLaterPages=footer)


def docx_output(blocks, output):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
    document = Document()
    section = document.sections[0]
    section.top_margin = section.bottom_margin = Inches(.62)
    section.left_margin = section.right_margin = Inches(.68)
    normal = document.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(11)
    normal.paragraph_format.space_after = Pt(5)
    document.core_properties.title = "Book-grounded MCQ report"
    counter = 0
    for block in blocks:
        style = {"title": "Title", "heading": "Heading 1"}.get(block.kind)
        paragraph = document.add_paragraph(style=style)
        if block.kind == "choice":
            paragraph.paragraph_format.left_indent = Inches(.16)
        if block.kind == "item":
            paragraph.paragraph_format.space_before = Pt(8)
            paragraph.paragraph_format.keep_with_next = True
        if block.bookmark:
            counter += 1
            start = OxmlElement("w:bookmarkStart")
            start.set(qn("w:id"), str(counter))
            start.set(qn("w:name"), block.bookmark)
            paragraph._p.append(start)
        run = paragraph.add_run(clean(block.text))
        run.bold = block.kind in {"item", "answer"} or None
        if block.kind in {"item", "note"}:
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor.from_string("506275")
        for text, destination in block.links:
            paragraph.add_run(" ")
            link = OxmlElement("w:hyperlink")
            link.set(qn("w:anchor"), destination)
            container = OxmlElement("w:r")
            props = OxmlElement("w:rPr")
            color = OxmlElement("w:color")
            color.set(qn("w:val"), "0B636A")
            props.append(color)
            container.append(props)
            words = OxmlElement("w:t")
            words.text = clean(text)
            container.append(words)
            link.append(container)
            paragraph._p.append(link)
        if block.bookmark:
            end = OxmlElement("w:bookmarkEnd")
            end.set(qn("w:id"), str(counter))
            paragraph._p.append(end)
    document.save(output)


def compare_renderings(folder, report, formats):
    expected = list(report.item_ids)
    expected_links = sum(len(block.links) for block in report.blocks)
    for extension in formats:
        if extension == "json":
            for name, data in (("platform", report.platform), ("evidence", report.sidecar)):
                actual = json.loads((folder / f"{name}.json").read_text(encoding="utf-8"))
                validator(f"{name}-export").validate(actual)
                if actual != data:
                    raise ValueError(f"{name}.json differs from the report snapshot.")
            continue
        path = folder / REPORT_NAMES[extension]
        if extension == "txt":
            text = path.read_text(encoding="utf-8")
        elif extension == "docx":
            from docx import Document
            from lxml import etree
            document = Document(path)
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
            with ZipFile(path) as file:
                xml = etree.fromstring(file.read("word/document.xml"))
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            bookmarks = set(xml.xpath("//w:bookmarkStart/@w:name", namespaces=ns))
            anchors = xml.xpath("//w:hyperlink/@w:anchor", namespaces=ns)
            if len(anchors) != expected_links or not set(anchors).issubset(bookmarks):
                raise ValueError("DOCX reference hyperlinks do not resolve to report bookmarks.")
        else:
            from pypdf import PdfReader
            with path.open("rb") as file:
                pdf = PdfReader(file)
                text = "\n".join(page.extract_text() for page in pdf.pages)
                links = [link.get_object() for page in pdf.pages for link in page.get("/Annots", [])
                         if link.get_object().get("/Subtype") == "/Link"]
                target_pages = {page.indirect_reference.idnum for page in pdf.pages}
                if len(links) < expected_links or any(not link.get("/Dest") or
                    getattr(link["/Dest"][0], "idnum", None) not in target_pages for link in links):
                    raise ValueError("PDF references could not be resolved inside the report.")
        if ITEM_ID.findall(text) != expected:
            raise ValueError(f"{path.name} does not match the ordered report item IDs.")


def export_project(project, destination, *, formats=DEFAULT_FORMATS):
    formats = tuple(dict.fromkeys(formats))
    if not formats or any(item not in DEFAULT_FORMATS for item in formats):
        raise ValueError("Select TXT, PDF, DOCX or JSON (both exports).")
    destination = Path(destination).resolve()
    if destination.exists() or not destination.parent.is_dir():
        raise ValueError("Choose a new report folder inside an existing destination.")
    report = snapshot_report(project.snapshot())
    stage = Path(tempfile.mkdtemp(prefix=".mcq-export-", dir=destination.parent))
    outputs = {"txt": txt_output, "pdf": pdf_output, "docx": docx_output}
    try:
        for format in formats:
            if format == "json":
                for name, data in (("platform", report.platform), ("evidence", report.sidecar)):
                    (stage / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            else:
                outputs[format](report.blocks, stage / REPORT_NAMES[format])
        compare_renderings(stage, report, formats)
        manifest = {"revision": report.revision, "projectId": report.sidecar["projectId"], "partial": report.partial,
                    "publishedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "sha256": {path.name: file_hash(path) for path in sorted(stage.iterdir())}}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        stage.rename(destination)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return destination
