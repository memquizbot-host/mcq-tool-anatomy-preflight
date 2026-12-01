from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen.canvas import Canvas

from mcqdesk.book import Book, book_image, extract_book
from mcqdesk.domain import Position
from mcqdesk.ocr import Tesseract, reconcile
from mcqdesk.outline import chapter_at, detect_outline, edit_nodes
from mcqdesk.pdf_layout import GlyphLine, PasswordRequired

FIXTURES = Path(__file__).parent / "fixtures"
ANATOMY = Path(__file__).parent / "local_inputs" / "Anatomy_clean (1).pdf"


class BookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.book = extract_book(FIXTURES / "synthetic_book.pdf", ocr=Tesseract())
        cls.tree = detect_outline(cls.book)

    def test_geometry_column_flow_and_notes_T04(self):
        self.assertEqual(len(self.book.pages), 4)
        self.assertEqual(Book.load(self.book.wire()), self.book)
        spans = self.book.pages[1].spans
        lines = {line.text: line for line in spans}
        left = lines["See note (1)."]
        right = lines["Marker commentary"]
        note = lines["Note (1): a sealed unit uses the moss label."]
        self.assertLess(left.position, right.position)
        self.assertGreater(right.bbox[0], left.bbox[0])
        self.assertEqual(note.depends, (left.id,))
        label = next(line for line in spans if "quartz trigger" in line.text)
        self.assertFalse(label.eligible)
        self.assertTrue(self.book.pages[0].is_toc)
        self.assertFalse(any(line.eligible for line in self.book.pages[0].spans))

    def test_table_carry_and_merged_group_T03(self):
        table = {row.row_key: row for row in self.book.tables}
        group, action = table["S1"].cells[1], table["S1"].cells[3]
        self.assertEqual(group.text, "Juniors")
        self.assertTrue(group.inherited)
        self.assertEqual(action.text, "Initiate periodic unit inspection.")
        lookup = self.book.span_map
        self.assertEqual([lookup[s].position.page for s in action.spans], [2, 3])
        self.assertEqual([lookup[s].text for s in action.headers], ["Schedule action"])
        self.assertEqual(table["S3"].cells[3].headers, action.headers)

    def test_raster_and_material_ocr_disagreement_T04_T14(self):
        self.assertNotEqual(self.book.ocr, "unavailable", "Install Tesseract English for Stage 2 acceptance.")
        ocr = [line for line in self.book.pages[2].spans if line.region == "ocr"]
        self.assertTrue(any(line.eligible and "Reset the counter" in line.text for line in ocr))
        first = GlyphLine("Read 0.8", (.1, .2, .3, .23))
        disputed = GlyphLine("Read 8", first.bbox)
        self.assertEqual(reconcile([(first, 90)], [(disputed, 91)])[0].quality, "low")
        self.assertEqual(reconcile([(first, 52)], [(first, 92)])[0].quality, "medium")

    def test_edit_and_confirm_outline_T13_T17(self):
        with TemporaryDirectory() as directory:
            input_path = Path(directory) / "untitled.pdf"
            pdf = Canvas(str(input_path))
            for title, page_label in [("Chapter Alpha", "1"), ("Chapter Beta", "iv")]:
                pdf.drawString(150, 730, title)
                pdf.drawString(55, 700, "This paragraph explains the chapter rule.")
                pdf.drawString(280, 30, page_label)
                pdf.showPage()
            pdf.save()
            book = extract_book(input_path)
        proposed = detect_outline(book)
        self.assertEqual([node.source for node in proposed], ["inferred", "inferred"])
        beta = proposed[-1]
        self.assertEqual(beta.start.page, 2)
        self.assertEqual(book.pages[1].printed, "iv")
        self.assertEqual(chapter_at(proposed, beta.start), ())
        edited = edit_nodes(book, proposed, node_id=beta.id, title="Verified Beta",
                            start=beta.start, end=beta.end, sequence=0)
        self.assertEqual(chapter_at(edited, beta.start)[-1].title, "Verified Beta")
        self.assertEqual(edited[-1].start.page, 2)

    def test_rotated_cropped_viewer_anchor_and_password_T16(self):
        with TemporaryDirectory() as directory:
            original = PdfReader(FIXTURES / "synthetic_book.pdf")
            page = original.pages[3]
            page.cropbox.lower_left = (25, 500)
            page.rotate(90)
            writer = PdfWriter()
            writer.add_page(page)
            writer.encrypt("sample password")
            output = Path(directory) / "anc.pdf"
            writer.write(output)
            with self.assertRaises(PasswordRequired):
                extract_book(output)
            book = extract_book(output, password="sample password")
            self.assertEqual(book.pages[0].rotation, 90)
            span = next(span for span in book.spans if "copper latch" in span.text)
            image = book_image(output, 1, password="sample password")
            bounds = tuple(round(c * image.size[i % 2]) for i, c in enumerate(span.bbox))
            self.assertTrue(all(0 <= v <= 1 for v in span.bbox))
            self.assertLess(min(image.crop(bounds).convert("L").get_flattened_data()), 180)

    @unittest.skipUnless(ANATOMY.is_file(), "Optional privately supplied Anatomy regression PDF")
    def test_anatomy_printed_index_and_first_exposition_T01(self):
        book = extract_book(ANATOMY, selected_pages=range(6, 11))
        self.assertEqual(len(book.pages), 175)
        self.assertEqual([page.number for page in book.pages if page.is_toc], [6, 7])
        outline = detect_outline(book)
        skeletal = next(node for node in outline if "Skeletal system" in node.title)
        self.assertEqual(skeletal.start, Position(10, 2))
        self.assertTrue(any(node.title.startswith("Chapter 7: Multiple Pregnancy") for node in outline))
        self.assertTrue(any(node.parent_id and "thigh" in node.title and
                            not node.title.startswith("Chapter") for node in outline))
        self.assertTrue(any(span.eligible and "Articular cartilages" in span.text for span in book.pages[9].spans))
        self.assertFalse(any(span.eligible and "Define types" in span.text for span in book.pages[8].spans))
