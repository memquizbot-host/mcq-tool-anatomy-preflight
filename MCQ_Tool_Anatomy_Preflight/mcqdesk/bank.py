from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

import pypdfium2 as pdfium

from .domain import Reason, Source, digest
from .ocr import OcrUnavailable
from .pdf_layout import native_lines, open_pdf, order_lines, page_objects

PARSER = "bank-1"
QUESTION_LIMIT = 3500
START = re.compile(r"^\s*(?:(?:question|q)\s*)?(?:\((\d{1,5})\)|(\d{1,5})\s*[.)\-:])\s+(.+)", re.I)
LETTER = r"(?:\(([A-Ha-h])\)|([A-Ha-h])\s*[.)]|([A-Ha-h])\s+-)"
CHOICE = re.compile(rf"^\s*{LETTER}\s+(.+)")
INLINE = re.compile(rf"(?<!\S){LETTER}\s+(?=\S)")
BULLET = re.compile(r"^\s*[•●▪◦\-–]\s+(.+)")
NUMBER_CHOICE = re.compile(r"^\s*(?:\((\d{1,2})\)|(\d{1,2})[.)])\s+(.+)")
EXAM = re.compile(
    r"(?:FINAL|MID(?:TERM)?|QUIZ)(?:\s*(?:[-:]\s*)?(?:\d{1,4}|[IVX]{1,6}))?"
    r"(?:\s*\(\s*(?:[12](?:ST|ND)|FIRST|SECOND)(?:\s+ROUND)?\s*\))?"
    r"|(?:UNIVERSITY\s+BANK)", re.I
)
HEADING_KEY = re.compile(r"^\s*(?:[-=*#]+\s*)?(?:(?:official\s+)?(?:answer\s+key|answers(?:\s+and\s+explanations)?|"
                         r"correct\s+answers|explanations|solutions|model answers)|marking scheme)\s*[:.\-*# ]*$", re.I)
KEY_LINE = re.compile(r"^\s*(?:(?:correct\s+)?(?:answer|ans\.?|explanation|rationale|solution|key)\s*[:=–-]|"
                      r"(?:the\s+)?correct\s+answer\s+is\b)", re.I)
INLINE_KEY = re.compile(r"\s+(?:\[|\()?\s*(?:(?:correct\s+)?(?:answer|ans\.?|explanation|rationale|solution)\s*[:=]|"
                        r"(?:the\s+)?correct\s+answer\s+is\b).*$", re.I)
KEY_SHORT = re.compile(r"^\s*(?:Q\s*)?\d{1,5}[.) :]\s*[A-H](?:[.\s]*$|\s*[-:=]\s+|\s+[A-Z][A-Z0-9_]{4,}\b)")
MARKS = re.compile(r"[✓✔☑✅✗✘]|\[(?:correct|incorrect|answer)\]|\((?:correct|incorrect)\)", re.I)
TRUE_FALSE = re.compile(r"^\s*(?:\(\s*)?(?:true\s*(?:or|/|,)\s*false|t\s*/\s*f)\s*\)?[.?:]?\s*$", re.I)
IMAGE = re.compile(r"\b(?:see|shown in|refer to|use|based on|identif\w+|in)\s+(?:(?:the|this|following|above|below|an?)\s+)?"
                   r"(?:illustration|figure|diagram|photograph|photo|image|picture|radiograph|x-ray)\b"
                   r"|\b(?:image|figure|diagram)\s+(?:shown|above|below)\b|\[(?:figure|image|diagram)[^\]]*\]", re.I)
CASE = re.compile(r"^\s*(?:case(?:\s+study)?\s*(?:\d+|[A-Z])?\s*[:.–-]|case\s+(?:study\s+)?\d+\s*$|"
                  r"(?:for|use the following case for)\s+questions?\s+(\d+)\s*[-–]\s*(\d+)\b)", re.I)


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


@dataclass(frozen=True)
class InputLine:
    text: str
    page: int | None
    line: int
    issue: str = ""


@dataclass(frozen=True)
class Option:
    label: str
    raw: str

    @property
    def text(self):
        return normalize(self.raw)


@dataclass(frozen=True)
class Occurrence:
    id: str
    file: str
    original_number: str | None
    labels: tuple[str, ...]
    raw_stem: str
    case_text: str
    options: tuple[Option, ...]
    ordinal: int
    first_page: int | None
    last_page: int | None
    first_line: int | None
    last_line: int | None
    repairs: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()
    original: dict | None = None

    @property
    def stem(self):
        return normalize(self.raw_stem)

    @property
    def kind(self):
        texts = {opt.text.casefold() for opt in self.options}
        return "true_false" if len(self.options) == 2 and texts == {"true", "false"} else (
            "single_best" if len(self.options) >= 2 else "unknown")

    @classmethod
    def load(cls, row):
        return cls(row["id"], row["file"], row["original_number"], tuple(row["labels"]), row["raw_stem"],
                   row["case_text"], tuple(Option(**item) for item in row["options"]), row["ordinal"],
                   row["first_page"], row["last_page"], row["first_line"], row["last_line"],
                   tuple(row["repairs"]), tuple(row["issues"]), row.get("original"))


@dataclass(frozen=True)
class Compound:
    op: str
    indices: tuple[int, ...]
    only: bool = False


@dataclass(frozen=True)
class Question:
    id: str
    occurrences: tuple[Occurrence, ...]
    compounds: tuple[Compound | None, ...]
    issues: tuple[str, ...]

    @property
    def representative(self):
        return self.occurrences[0]

    @property
    def options(self):
        return self.representative.options

    @property
    def labels(self):
        return tuple(dict.fromkeys(label for source in self.occurrences for label in source.labels))

    @property
    def kind(self):
        return self.representative.kind

    def solver_input(self):
        item = self.representative
        return {
            "questionId": self.id,
            "stem": item.stem,
            "case": normalize(item.case_text),
            "kind": item.kind,
            "options": [option.text for option in self.options],
            "compoundOptions": [
                {"index": index, "operator": item.op, "references": list(item.indices), "only": item.only}
                for index, item in enumerate(self.compounds) if item is not None
            ],
        }


@dataclass(frozen=True)
class Fragment:
    file: str
    page: int | None
    line: int | None
    text: str
    reason: str


@dataclass(frozen=True)
class Bank:
    occurrences: tuple[Occurrence, ...]
    fragments: tuple[Fragment, ...]

    @property
    def questions(self):
        return deduplicate(self.occurrences)

    def wire(self):
        return asdict(self)

    @classmethod
    def load(cls, row):
        return cls(tuple(Occurrence.load(item) for item in row["occurrences"]),
                   tuple(Fragment(**fragment) for fragment in row["fragments"]))


def labels_in(text):
    core = text.strip().strip("[]").strip()
    if core.startswith("(") and core.endswith(")") and EXAM.fullmatch(core[1:-1].strip()):
        core = core[1:-1].strip()
    segments = [piece.strip() for piece in re.split(r"\s*(?:\||/|,|;)\s*", core)]
    if all(segment and EXAM.fullmatch(segment) for segment in segments):
        return tuple(segments)
    return ()


def leading_tags(text):
    labels = []
    while match := re.match(r"^\s*\[([^\]]+)\]\s*", text):
        recognized = labels_in(match.group(1))
        if not recognized:
            break
        labels.extend(recognized)
        text = text[match.end():]
    if not labels:
        match = re.match(r"^\s*\(((?:[^()]|\([^()]*\))+)\)\s*", text)
        if match and (recognized := labels_in(match.group(1))):
            labels.extend(recognized)
            text = text[match.end():]
    return tuple(dict.fromkeys(labels)), text


def clean_answer_markup(text):
    cleaned = INLINE_KEY.sub("", text)
    cleaned = MARKS.sub("", cleaned)
    cleaned = re.sub(r"(?<!\*)\*\*([^*]+)\*\*(?!\*)", r"\1", cleaned)
    cleaned = re.sub(r"^\s*\*\s*(?=[A-Ha-h][.)]\s)|\s+\*\s*$", "", cleaned)
    return cleaned.strip(), cleaned.strip() != text.strip()


def clean_multiline(text):
    safe = []
    for line in text.splitlines():
        if HEADING_KEY.fullmatch(line) or KEY_LINE.match(line) or KEY_SHORT.match(line):
            break
        safe.append(clean_answer_markup(line)[0])
    return "\n".join(safe).strip()


def _options_in(text, *, allow_first_inline=False):
    matches = list(INLINE.finditer(text))
    if not matches:
        return text, []
    start = matches[0]
    label = next(value for value in start.groups() if value is not None).upper()
    if start.start() > 0 and (not allow_first_inline or label != "A" or len(matches) < 2):
        return text, []
    accepted = [start]
    previous = label
    for match in matches[1:]:
        label = next(value for value in match.groups() if value is not None).upper()
        if ord(label) == ord(previous) + 1:
            accepted.append(match)
            previous = label
    parts = []
    for index, match in enumerate(accepted):
        label = next(value for value in match.groups() if value is not None).upper()
        end = accepted[index + 1].start() if index + 1 < len(accepted) else len(text)
        parts.append((label, text[match.end():end].strip()))
    return text[:start.start()].strip(), parts


def _txt_lines(data):
    codec = "utf-8-sig"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        codec = "utf-16"
    try:
        decoded = data.decode(codec)
    except UnicodeDecodeError:
        decoded = data.decode(codec, errors="replace")
    return [InputLine(line, None, number, "ENCODING_ERROR" if "\ufffd" in line or "\0" in line else "")
            for number, line in enumerate(decoded.splitlines(), 1)]


def _pdf_lines(data, password, ocr):
    pages = []
    with open_pdf(data, password=password) as document:
        for index in range(len(document)):
            page = None
            found = []
            try:
                page = document[index]
                lines = native_lines(page)
                _, images = page_objects(page)
                pictures = [box for box in images if (box[2] - box[0]) * (box[3] - box[1]) > .014]
                if not lines and ocr:
                    try:
                        lines = ocr.region(page, (0, 0, 1, 1), full=True)
                    except OcrUnavailable:
                        lines = []
                if not lines:
                    found.append((InputLine("", index + 1, 1, "UNREADABLE_QUESTION_PAGE"), None))
                else:
                    # Text-only parse. Non-page images are flagged at their document position.
                    if pictures and not any((b[2] - b[0]) * (b[3] - b[1]) > .72 for b in pictures):
                        from .pdf_layout import GlyphLine
                        lines.extend(GlyphLine("", box, region="figure") for box in pictures)
                    for number, line in enumerate(order_lines(lines), 1):
                        issue = "QUESTION_IMAGE" if line.region == "figure" else "OCR_AMBIGUOUS" if line.quality == "low" else ""
                        found.append((InputLine(line.text, index + 1, number, issue), line))
            except (ValueError, pdfium.PdfiumError):
                found.append((InputLine("", index + 1, 1, "UNREADABLE_QUESTION_PAGE"), None))
            finally:
                if page is not None:
                    page.close()
            pages.append(found)
    repeated = Counter()
    for page in pages:
        repeated.update({line.text for _, line in page if line and line.region != "figure"
                         and (line.y < .06 or line.y > .92) and not START.match(line.text)
                         and not labels_in(line.text) and not HEADING_KEY.match(line.text)})
    return [item for page in pages for item, line in page
            if not line or item.issue or not ((line.y < .06 or line.y > .92)
            and (repeated[line.text] >= 3 or bool(re.fullmatch(r"(?:page\s+)?\d+(?:\s+of\s+\d+)?", line.text, re.I))))]


def token_compounds(options):
    labels = {option.label.upper(): index for index, option in enumerate(options)}
    # Numeric positional references remain usable in lettered options.
    by_position = {str(index + 1): index for index in range(len(options))}
    ref_map = {**by_position, **labels}
    nodes = []
    issues = []
    for index, option in enumerate(options):
        value = option.text.strip(" .")
        if re.fullmatch(r"(?:all|none)\s+of\s+(?:the\s+)?above", value, re.I):
            nodes.append(Compound(value.split()[0].casefold(), tuple(range(index))))
            if index < 2:
                issues.append(Reason.COMPOUND_INVALID)
            continue
        only = bool(re.search(r"\s+only$", value, re.I))
        value = re.sub(r"^(?:both|either|only)\s+|\s+only$", "", value, flags=re.I)
        value = value.replace("(", "").replace(")", "")
        if re.fullmatch(r"[A-H1-9](?:\s*(?:,\s*(?:(?:and|or)\s+)?|\+|\band\b|\bor\b|&)\s*[A-H1-9])+", value, re.I):
            pieces = re.findall(r"(?<![\w])[A-H1-9](?![\w])", value.upper())
            refs = tuple(ref_map.get(piece, -1) for piece in pieces)
            op = "or" if re.search(r"\bor\b", value, re.I) else "and"
            if (index in refs or -1 in refs or len(set(refs)) != len(refs) or
                op == "or" and re.search(r"\band\b|\+|&", value, re.I)):
                issues.append(Reason.COMPOUND_INVALID)
            nodes.append(Compound(op, refs, only))
            continue
        if re.match(r"^(?:both|either)\s+[A-H1-9]\s*\b", option.text, re.I):
            issues.append(Reason.COMPOUND_INVALID)
        nodes.append(None)
    def visit(index, seen):
        if index < 0 or index >= len(nodes) or index in seen:
            return False
        node = nodes[index]
        return node is None or all(visit(ref, seen | {index}) for ref in node.indices)
    if len(labels) != len(options) or not all(visit(i, set()) for i in range(len(nodes))):
        issues.append(Reason.COMPOUND_INVALID)
    return tuple(nodes), tuple(dict.fromkeys(issues))


def _fingerprint(item, compounds, invalid):
    if invalid:
        return digest([item.id, "invalid"])
    def option_key(index):
        metadata = compounds[index]
        if not metadata:
            return ["literal", item.options[index].text]
        return [metadata.op, metadata.only, sorted(digest(option_key(ref)) for ref in metadata.indices)]
    choices = sorted(digest(option_key(index)) for index in range(len(item.options)))
    return digest([item.kind, item.stem, normalize(item.case_text), choices])


def deduplicate(occurrences):
    grouped = {}
    for item in sorted(occurrences, key=lambda source: source.ordinal):
        compounds, errors = token_compounds(item.options)
        key = _fingerprint(item, compounds, bool(errors or item.kind == "unknown"))
        group = grouped.get(key)
        if group:
            group[0].append(item)
            group[2].extend(issue for issue in item.issues if issue not in group[2])
        else:
            grouped[key] = ([item], compounds, list(dict.fromkeys((*item.issues, *errors))))
    return tuple(Question("q-" + key[:26], tuple(group), compounds, tuple(issues))
                 for key, (group, compounds, issues) in grouped.items())


def _from_lines(lines, name, source_hash, source_index, ordinal):
    occurrences, fragments = [], []
    labels, case_lines, active, case_stop = (), [], None, None
    case_mode, key_mode, inline_key = False, False, False

    def save():
        nonlocal active, ordinal, inline_key
        if active is None:
            return
        number, tags, context, first, last, stem, options, repairs, issues = active
        raw_stem = "\n".join(stem)
        raw_options = tuple(Option(label, "\n".join(parts)) for label, parts in options)
        if first.page != last.page:
            repairs.append("Joined across physical PDF pages")
        if IMAGE.search(" ".join((context, raw_stem, *(option.raw for option in raw_options)))):
            issues.append(Reason.IMAGE_DEPENDENT)
        if not raw_stem or len(raw_options) < 2 or any(not option.text for option in raw_options):
            issues.append(Reason.PARSE_AMBIGUOUS)
        ordinal += 1
        oid = "o-" + digest([source_hash, name, source_index, ordinal, first.page, first.line])[:24]
        occurrences.append(Occurrence(oid, name, number, tags, raw_stem, context, raw_options, ordinal,
                                      first.page, last.page, first.line, last.line,
                                      tuple(dict.fromkeys(repairs)), tuple(dict.fromkeys(issues))))
        active = None
        inline_key = False

    for location in lines:
        if key_mode:
            continue
        original = location.text.strip()
        if HEADING_KEY.fullmatch(original):
            save()
            key_mode = True
            continue
        if KEY_LINE.match(original) or KEY_SHORT.match(original):
            if active:
                inline_key = True
                active[7].append("Removed input answer or explanation")
            continue
        if location.issue:
            if location.issue == "QUESTION_IMAGE" and active:
                active[8].append(Reason.IMAGE_DEPENDENT)
                continue
            if location.issue in {"ENCODING_ERROR", "UNREADABLE_QUESTION_PAGE", "OCR_AMBIGUOUS"}:
                fragments.append(Fragment(name, location.page, location.line, "", location.issue))
                if active:
                    active[8].append(Reason.PARSE_AMBIGUOUS)
                continue
            fragments.append(Fragment(name, location.page, location.line, "", location.issue))
            continue
        if not original:
            continue
        source_labels = labels_in(original)
        if source_labels:
            save()
            labels = source_labels
            case_lines, case_mode, case_stop = [], False, None
            inline_key = False
            continue
        tags, text = leading_tags(original)
        text, annotation = clean_answer_markup(text)
        if not text:
            continue
        if case := CASE.match(text):
            if inline_key:
                continue
            save()
            case_lines = [text]
            case_stop = int(case.group(2)) if case.group(2) else None
            case_mode = True
            continue
        start = START.match(text)
        numeric = NUMBER_CHOICE.match(text)
        numeric_option = False
        if active and numeric and not inline_key:
            options = active[6]
            next_number = numeric.group(1) or numeric.group(2)
            previous = options[-1][0] if options else ""
            numeric_option = bool(previous.isdecimal() and int(next_number) == int(previous) + 1) or (
                not options and next_number == "1" and not re.search(r"\?|^(?:which|what|when|how|why)\b", numeric.group(3), re.I)
                and ("?" in " ".join(active[5]) or ":" in " ".join(active[5]))
            )
        if start and not numeric_option:
            if inline_key and not re.search(r"\?|^(?:which|what|when|how|why|true|false|a patient)\b", start.group(3), re.I):
                continue
            save()
            number = start.group(1) or start.group(2)
            content = start.group(3)
            inner_tags, content = leading_tags(content)
            if case_stop is not None and int(number) > case_stop:
                case_lines, case_stop = [], None
            case_mode = False
            prefix, pieces = _options_in(content, allow_first_inline=True)
            active = [number, tuple(dict.fromkeys((*labels, *tags, *inner_tags))), "\n".join(case_lines),
                      location, location, [prefix], [(label, [value]) for label, value in pieces], [], []]
            if annotation:
                active[7].append("Removed input answer markup")
            continue
        if inline_key:
            continue
        if case_mode:
            case_lines.append(text)
            continue
        if active is None:
            if "?" in text or TRUE_FALSE.fullmatch(text):
                prefix, pieces = _options_in(text, allow_first_inline=True)
                active = [None, tuple(dict.fromkeys((*labels, *tags))), "\n".join(case_lines),
                          location, location, [prefix], [(label, [value]) for label, value in pieces], [], []]
            else:
                fragments.append(Fragment(name, location.page, location.line, text, "UNPARSED_BANK_TEXT"))
            continue
        if not _options_in(text)[1] and not numeric_option and len(active[6]) >= 2 and (
            re.match(r"^(?:which|what|where|when|how|why|who)\b", text, re.I) and "?" in text
        ):
            save()
            prefix, pieces = _options_in(text, allow_first_inline=True)
            active = [None, tuple(dict.fromkeys((*labels, *tags))), "\n".join(case_lines),
                      location, location, [prefix], [(label, [value]) for label, value in pieces], [], []]
            if annotation:
                active[7].append("Removed input answer markup")
            continue
        active[4] = location
        if annotation:
            active[7].append("Removed input answer markup")
        options = active[6]
        if TRUE_FALSE.fullmatch(text):
            if not options:
                options.extend((("A", ["True"]), ("B", ["False"])))
                active[7].append("Expanded implicit True / False choices")
            else:
                active[8].append(Reason.PARSE_AMBIGUOUS)
            continue
        _, pieces = _options_in(text)
        bullet = BULLET.match(text)
        if numeric_option:
            pieces = [(numeric.group(1) or numeric.group(2), numeric.group(3))]
        elif not pieces and bullet:
            pieces = [(chr(65 + len(options)), bullet.group(1))]
        if pieces:
            options.extend((label, [value]) for label, value in pieces)
        elif options:
            options[-1][1].append(text)
            active[7].append(f"Joined wrapped option {options[-1][0]}")
        else:
            active[5].append(text)
            active[7].append("Joined wrapped stem")
    save()
    if case_mode:
        fragments.append(Fragment(name, None, None, "\n".join(case_lines), "UNBOUND_CASE"))
    return occurrences, fragments


def _from_json(data, name, source_hash, source_index, ordinal):
    try:
        payload = json.loads(data)
    except (UnicodeError, ValueError):
        return [], [Fragment(name, None, None, "", "INVALID_JSON_BANK")]
    rows = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return [], [Fragment(name, None, None, "", "INVALID_JSON_BANK")]
    occurrences, fragments = [], []
    for number, item in enumerate(rows, 1):
        if not isinstance(item, dict) or not isinstance(item.get("question"), str) or not isinstance(item.get("options"), list):
            fragments.append(Fragment(name, None, number, "", "INVALID_JSON_ITEM"))
            continue
        labels, stem = leading_tags(item["question"])
        extra = item.get("sourceLabels")
        if isinstance(extra, list):
            labels = tuple(dict.fromkeys((*labels, *(label for label in extra if isinstance(label, str) and labels_in(label)))))
        stem = clean_multiline(stem)
        options = tuple(Option(chr(65 + i), clean_multiline(value)) for i, value in enumerate(item["options"])
                        if isinstance(value, str))
        issues = []
        if any(IMAGE.search(value) for value in (stem, *(option.text for option in options))):
            issues.append(Reason.IMAGE_DEPENDENT)
        if not stem.strip() or len(options) < 2 or len(options) != len(item["options"]) or any(not option.text for option in options):
            issues.append(Reason.PARSE_AMBIGUOUS)
        original = item.get("questionNumber")
        original = str(original) if isinstance(original, (str, int)) and re.fullmatch(r"\d{1,8}", str(original)) else None
        ordinal += 1
        oid = "o-" + digest([source_hash, name, source_index, number])[:24]
        occurrences.append(Occurrence(oid, name, original, labels, stem, "", options, ordinal, None, None,
                                      number, number, ("Projected question-only JSON fields",), tuple(issues)))
    return occurrences, fragments


def parse_bank_file(path: Path, *, source_index=0, ordinal=0, password=None, ocr=None):
    if path.suffix.lower() not in {".pdf", ".txt", ".json"}:
        raise ValueError(f"{path.name}: Choose a PDF, TXT, or compatible question-only JSON bank.")
    data = path.read_bytes()
    source = Source(sha256(data).hexdigest(), path.name, len(data), "bank", "")
    if path.suffix.lower() == ".json":
        result = _from_json(data, path.name, source.sha256, source_index, ordinal)
    else:
        if path.suffix.lower() == ".pdf":
            try:
                lines = _pdf_lines(data, password, ocr)
            except ValueError as error:
                from .pdf_layout import PasswordRequired
                if isinstance(error, PasswordRequired):
                    raise PasswordRequired(f"{path.name}: Enter the question PDF password.") from error
                lines = [InputLine("", None, 1, "UNREADABLE_QUESTION_FILE")]
        else:
            lines = _txt_lines(data)
        result = _from_lines(lines, path.name, source.sha256, source_index, ordinal)
    occurrences, fragments = result
    if not occurrences and not fragments:
        fragments.append(Fragment(path.name, None, None, "", "NO_PARSEABLE_QUESTIONS"))
    return source, Bank(tuple(occurrences), tuple(fragments))


def parse_banks(paths, *, passwords=None, ocr=None):
    sources, occurrences, fragments = [], [], []
    passwords = passwords or {}
    for index, path in enumerate(paths):
        path = Path(path)
        source, bank = parse_bank_file(path, source_index=index, ordinal=len(occurrences),
                                       password=passwords.get(str(path)), ocr=ocr)
        sources.append(source)
        occurrences.extend(bank.occurrences)
        fragments.extend(bank.fragments)
        if len(occurrences) > QUESTION_LIMIT:
            raise ValueError(f"The bank contains over {QUESTION_LIMIT:,} parsed occurrences. Split it into smaller projects.")
    return tuple(sources), Bank(tuple(occurrences), tuple(fragments))
