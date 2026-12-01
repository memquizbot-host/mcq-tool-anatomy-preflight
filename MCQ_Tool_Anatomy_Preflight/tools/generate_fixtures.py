"""Regenerate original synthetic PDFs with reportlab. No user source material."""
from pathlib import Path
from reportlab.pdfgen.canvas import Canvas
from reportlab.lib.utils import ImageReader
from PIL import Image, ImageDraw, ImageFont
import reportlab
root = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
def lines(canvas, rows, x=45, y=755):
    for row in rows:
        canvas.drawString(x, y, row)
        y -= 21
book = Canvas(str(root / "synthetic_book.pdf"), invariant=1)
lines(book, ["Index", "Part I: Invented Systems  i-iii", "Chapter 1: Markers  i-ii",
             "Registry rules  i", "Chapter 2: Procedures  ii-iii", "Schedules  ii-iii"])
book.showPage()
lines(book, ["Part I: Invented Systems", "Chapter 1: Markers", "Registry rules",
             "The authorized marker list contains exactly Amber and Violet.",
             "The copper latch disables the unit.", "For storage add 2 units to the baseline.",
             "The only accepted connector is Fern.", "See note (1)."])
lines(book, ["Marker commentary", "The register groups triangles by size.",
             "Larger triangles are chosen first."], 345, 655)
lines(book, ["Note (1): a sealed unit uses the moss label.",
             "Illustration 1: Decorative example."], 45, 530)
# Put the explanatory note and figure below the main columns.
book.setFillColorRGB(.95, .95, .95)
book.rect(44, 384, 240, 78, fill=1)
book.setFillColorRGB(0, 0, 0)
book.drawString(55, 420, "Decorative figure label: quartz trigger")
lines(book, ["Chapter 2: Procedures", "Schedules"], 45, 340)
for y in [295, 270, 245, 220]:
    book.line(45, y, 525, y) if y != 245 else (book.line(45, y, 115, y), book.line(215, y, 525, y))
for x in [45, 115, 215, 295, 525]:
    book.line(x, 220, x, 295)
for y, row in [(278, ["Schedule", "Group", "Trigger", "Schedule action"]),
               (253, ["S0", "Juniors", "Violet", "Lock unit"]),
               (228, ["S1", "", "Amber", "Initiate periodic"])]:
    for x, cell in zip([52, 122, 222, 302], row):
        book.drawString(x, y, cell)
book.showPage()
for y in [774, 749, 724]:
    book.line(45, y, 525, y)
for x in [45, 115, 215, 295, 525]:
    book.line(x, 724, x, 774)
book.drawString(302, 757, "unit inspection.")
for x, cell in zip([52, 122, 222, 302], ["S3", "Seniors", "Fern", "Archive record."]):
    book.drawString(x, 732, cell)
lines(book, ["A sealed unit must be logged in the register.",
             "Morning and Noon are excluded from valid time classes."], 45, 695)
font = ImageFont.truetype(str(Path(reportlab.__file__).parent / "fonts" / "Vera.ttf"), 28)
image = Image.new("RGB", (1000, 125), "white")
draw = ImageDraw.Draw(image)
draw.text((20, 20), "Photographed table: Code | Action", font=font, fill="black")
draw.text((20, 68), "R7 | Reset the counter", font=font, fill="black")
book.drawImage(ImageReader(image), 45, 475, width=500, height=62.5)
book.showPage()
lines(book, ["Chapter appendix: Further Examples", "The copper latch disables the unit."])
book.showPage()
book.save()
bank = Canvas(str(root / "split_bank.pdf"), invariant=1)
lines(bank, ["FINAL 69", "101. Which registry marker is"])
bank.showPage()
lines(bank, ["listed in the closed registry?", "A. Amber", "B. Silver",
             "102. What action does Schedule S1 require?", "A. Initiate periodic"])
bank.showPage()
lines(bank, ["unit inspection.", "B. Lock the unit.", "MID 67", "103. Which label does a sealed unit use?",
             "A. Moss", "B. Quartz", "ANSWER KEY", "101. A KEY_DO_NOT_TRANSMIT_25E4", "102. A"])
bank.showPage()
bank.save()
