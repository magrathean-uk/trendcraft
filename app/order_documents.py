# Builds a downloadable order document from the customer's scoped order data.
# The order PDF route supplies its already authorised customer and order.
# The document shows the same recorded lines and totals as the order page.
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def money(pence):
    whole, part = divmod(int(pence), 100)
    return f"£{whole:,}.{part:02d}"


def render_order_document(customer, order):
    """Return a complete PDF for one already-authorised order."""
    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=(210 * mm, 297 * mm),
        leftMargin=20 * mm, rightMargin=20 * mm,
        topMargin=20 * mm, bottomMargin=20 * mm,
        title=f"Order {order['reference']}",
    )
    styles = getSampleStyleSheet()
    title = ParagraphStyle("DocumentTitle", parent=styles["Title"], alignment=0, fontSize=22, leading=27)
    label = ParagraphStyle("DocumentLabel", parent=styles["Normal"], textColor=colors.HexColor("#526578"), leading=16)
    value = ParagraphStyle("DocumentValue", parent=styles["Normal"], leading=16)
    right = ParagraphStyle("DocumentAmount", parent=value, alignment=TA_RIGHT)
    small = ParagraphStyle("DocumentSmall", parent=styles["Normal"], fontSize=9, leading=13)
    header = ParagraphStyle("DocumentHeader", parent=small, fontName="Helvetica-Bold")
    header_right = ParagraphStyle("DocumentHeaderAmount", parent=header, alignment=TA_RIGHT)
    heading = "Receipt" if order["status"] == "paid" else "Order confirmation"

    def text(value, style=value):
        return Paragraph(escape(str(value)), style)

    date = order["ordered_on"].strftime("%d %B %Y") if order["ordered_on"] else "Not recorded"
    summary = [
        [text("Customer", label), text(customer["name"])],
        [text("Order reference", label), text(order["reference"])],
        [text("Ordered", label), text(date)],
        [text("Status", label), text(order["status"].capitalize())],
    ]
    if order["purchase_order"]:
        summary.append([text("Purchase order", label), text(order["purchase_order"])])

    fields = Table(summary, colWidths=[48 * mm, 122 * mm], hAlign="LEFT")
    fields.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    rows = [[text("Course", header), text("Quantity", header_right),
             text("Unit price", header_right), text("Amount", header_right)]]
    for line in order["lines"]:
        rows.append([
            text(line["product_name"], small),
            text(f'{line["quantity"]:,}', right),
            text(money(line["unit_price_pence"]), right),
            text(money(line["line_pence"]), right),
        ])
    rows.append([text("Order total", header), "", "", text(money(order["total_pence"]), right)])
    table = Table(rows, colWidths=[78 * mm, 25 * mm, 32 * mm, 35 * mm], repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.HexColor("#b7c7cf")),
        ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.HexColor("#b7c7cf")),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    document.build([
        text("Client Portal", label), Spacer(1, 5 * mm), text(heading, title),
        Spacer(1, 8 * mm), fields, Spacer(1, 12 * mm), table,
    ])
    return output.getvalue()
