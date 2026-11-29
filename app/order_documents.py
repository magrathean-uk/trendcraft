# Builds the downloadable order PDF from the customer's scoped order data, as a TrendCraft document.
# The order PDF route supplies its already authorised customer, order and account manager; the document shows the same
# recorded lines, totals and contact as the order page, in the bundled Noto Sans (app/fonts) and the tokens.css colours.
import re
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import Color, HexColor
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import BaseDocTemplate, Frame, PageTemplate, Paragraph, Spacer, Table, TableStyle

from app.dates import short_date

APP = Path(__file__).resolve().parent
SUPPLIER = "TrendCraft"
# The document each order status stands for; its heading and the PDF's title. An invoiced order prints as that, not
# as an invoice: the invoice number, due date and VAT live in the invoicing system and the portal records none of them.
DOCUMENT_TYPES = {
    "confirmed": "Order confirmation",
    "delivered": "Delivery note",
    "invoiced": "Invoiced order",
    "paid": "Receipt",
    "cancelled": "Cancelled order",
}


def register_fonts():
    """Noto Sans covers every Latin, Greek and Cyrillic letter; Helvetica only if the files are missing."""
    try:
        pdfmetrics.registerFont(TTFont("TrendCraftSans", APP / "fonts" / "NotoSans-Regular.ttf"))
        pdfmetrics.registerFont(TTFont("TrendCraftSans-SemiBold", APP / "fonts" / "NotoSans-SemiBold.ttf"))
    except Exception:
        return "Helvetica", "Helvetica-Bold"
    return "TrendCraftSans", "TrendCraftSans-SemiBold"


def light_token(name, css):
    """The light-theme value of a tokens.css colour, as printed on white paper (any transparency flattened)."""
    value = re.search(rf"^\s*--{re.escape(name)}:\s*(.+?);", css, re.M).group(1)
    pair = re.fullmatch(r"light-dark\((.+)\)", value)
    if pair:
        value = re.match(r"(rgba?\([^)]*\)|[^,]+)", pair.group(1)).group(1).strip()
    if value.startswith("var("):
        return light_token(value[6:-1], css)
    if value.startswith("#"):
        return HexColor(value)
    red, green, blue, *alpha = (float(part) for part in re.findall(r"[\d.]+", value))
    alpha = alpha[0] if alpha else 1.0
    return Color(*(1 - alpha * (1 - part / 255) for part in (red, green, blue)))


REGULAR, SEMIBOLD = register_fonts()
TOKENS = (APP / "static" / "css" / "tokens.css").read_text()
INK, SECONDARY, RULE = (light_token(name, TOKENS) for name in ("text", "text-2", "rule"))

# One type scale and a 4pt grid: every leading and gap below is a multiple of four points.
WORDMARK = ParagraphStyle("Wordmark", fontName=SEMIBOLD, fontSize=14, leading=20, textColor=INK)
TITLE = ParagraphStyle("Title", fontName=SEMIBOLD, fontSize=22, leading=28, textColor=INK)
BODY = ParagraphStyle("Body", fontName=REGULAR, fontSize=10, leading=16, textColor=INK)
BODY_STRONG = ParagraphStyle("BodyStrong", parent=BODY, fontName=SEMIBOLD)
BODY_RIGHT = ParagraphStyle("BodyRight", parent=BODY, alignment=TA_RIGHT)
LABEL = ParagraphStyle("Label", fontName=REGULAR, fontSize=8, leading=12, textColor=SECONDARY)
LABEL_RIGHT = ParagraphStyle("LabelRight", parent=LABEL, alignment=TA_RIGHT)
CONTACT_NAME = ParagraphStyle("ContactName", parent=LABEL_RIGHT, fontName=SEMIBOLD, textColor=INK)
FACT_LABEL = ParagraphStyle("FactLabel", parent=BODY, textColor=SECONDARY)
TOTAL = ParagraphStyle("Total", fontName=SEMIBOLD, fontSize=12, leading=16, textColor=INK, alignment=TA_RIGHT)

PAGE = (210 * mm, 297 * mm)
MARGIN = 20 * mm
WIDTH = PAGE[0] - 2 * MARGIN
# Course, quantity, unit price, amount. The facts beside the customer start where the quantity column does.
COLUMNS = [88 * mm, 22 * mm, 30 * mm, 30 * mm]


def money(pence):
    whole, part = divmod(int(pence), 100)
    return f"£{whole:,}.{part:02d}"


def document_date(value):
    """'4 Aug 2026', as every portal page writes it (app/dates.py), with ordinary spaces for the PDF's text."""
    return short_date(value).replace("\u00a0", " ") if value else "Not recorded"


def document_type(status):
    return DOCUMENT_TYPES.get(status, "Order")


def text(value, style=BODY):
    return Paragraph(escape(str(value)), style)


def numbered_canvas(footer):
    """A canvas that writes the footer on every page once the page count is known."""
    class FooterCanvas(Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.pages = []

        def showPage(self):
            self.pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for number, state in enumerate(self.pages, start=1):
                self.__dict__.update(state)
                self.setFont(REGULAR, 8)
                self.setFillColor(SECONDARY)
                self.drawString(MARGIN, MARGIN - 8 * mm, footer)
                self.drawRightString(PAGE[0] - MARGIN, MARGIN - 8 * mm, f"Page {number} of {len(self.pages)}")
                super().showPage()
            super().save()
    return FooterCanvas


def supplier(contact):
    """The TrendCraft name, with the account manager the order page names opposite it, when one is recorded."""
    lines = []
    if contact and contact["full_name"]:
        name = contact["full_name"] + (f', {contact["job_title"]}' if contact["job_title"] else "")
        lines = [text(name, CONTACT_NAME)]
        lines += [text(value, LABEL_RIGHT) for value in (contact["email"], contact["phone"]) if value]
    return [text(SUPPLIER, WORDMARK), lines]


def head(customer, order, kind, contact=None):
    facts = [("Order reference", order["reference"]), ("Ordered", document_date(order["ordered_on"]))]
    if order["purchase_order"]:
        facts.append(("Purchase order", order["purchase_order"]))
    fact_rows = [[text(label, FACT_LABEL), text(value, BODY_RIGHT)] for label, value in facts]
    customer_rows = [[text("Customer", FACT_LABEL)], [text(customer["name"], BODY_STRONG)]]
    if customer.get("city"):
        customer_rows.append([text(customer["city"])])
    flush = [("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
             ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
             ("VALIGN", (0, 0), (-1, -1), "TOP"), ("FONT", (0, 0), (-1, -1), REGULAR, BODY.fontSize)]
    customer_block = Table(customer_rows, colWidths=[COLUMNS[0] - 8 * mm], style=flush, hAlign="LEFT")
    fact_block = Table(fact_rows, colWidths=[32 * mm, WIDTH - COLUMNS[0] - 32 * mm], style=flush, hAlign="LEFT")
    blocks = Table([[customer_block, fact_block]], colWidths=[COLUMNS[0], WIDTH - COLUMNS[0]], hAlign="LEFT", style=[
        *flush, ("LINEABOVE", (0, 0), (-1, 0), 0.75, RULE), ("TOPPADDING", (0, 0), (-1, -1), 12),
    ])
    top = Table([supplier(contact)], colWidths=[COLUMNS[0], WIDTH - COLUMNS[0]], hAlign="LEFT", style=flush)
    return [top, Spacer(1, 32), text(kind, TITLE), Spacer(1, 24), blocks]


def line_items(order):
    rows = [[text("Course", LABEL), text("Quantity", LABEL_RIGHT),
             text("Unit price", LABEL_RIGHT), text("Amount", LABEL_RIGHT)]]
    for line in order["lines"]:
        course = [text(line["product_name"])]
        if line.get("product_reference"):
            course.append(text(line["product_reference"], LABEL))
        rows.append([course, text(f'{line["quantity"]:,}', BODY_RIGHT),
                     text(money(line["unit_price_pence"]), BODY_RIGHT), text(money(line["line_pence"]), BODY_RIGHT)])
    rows.append(["", "", text("Total", TOTAL), text(money(order["total_pence"]), TOTAL)])
    table = Table(rows, colWidths=COLUMNS, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("FONT", (0, 0), (-1, -1), REGULAR, BODY.fontSize),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (0, -1), 8 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, 0), 0),
        ("LINEBELOW", (0, 0), (-1, -3), 0.5, RULE),
        ("LINEABOVE", (2, -1), (-1, -1), 1, INK),
        ("TOPPADDING", (0, -1), (-1, -1), 12),
        ("NOSPLIT", (0, -2), (-1, -1)),
    ]))
    return table


def render_order_document(customer, order, contact=None):
    """Return a complete PDF for one already-authorised order; contact is the customer's account manager, or None."""
    kind = document_type(order["status"])
    output = BytesIO()
    # The frame has no padding of its own, so the text, the rules and the footer share the 20mm margins.
    frame = Frame(MARGIN, MARGIN, WIDTH, PAGE[1] - 2 * MARGIN, 0, 0, 0, 0)
    document = BaseDocTemplate(
        output, pagesize=PAGE, pageTemplates=[PageTemplate(frames=[frame])],
        title=f"{kind} {order['reference']}", author=SUPPLIER, creator=SUPPLIER,
        subject=f"Order {order['reference']} for {customer['name']}", lang="en-GB",
        initialFontName=REGULAR, initialFontSize=BODY.fontSize,
    )
    document.build([*head(customer, order, kind, contact), Spacer(1, 32), line_items(order)],
                   canvasmaker=numbered_canvas(f"{SUPPLIER}  ·  {kind} {order['reference']}"))
    return output.getvalue()
