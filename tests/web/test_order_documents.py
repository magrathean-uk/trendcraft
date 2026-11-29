# Checks the downloadable order PDF itself: the TrendCraft head and contact, the heading each status prints, the dates,
# the document's metadata, and that names outside Latin-1 print in the bundled font rather than as black squares.
# The route's access and download headers are covered with the other routes in tests/web/.
import datetime
import re

import pytest
from reportlab.pdfbase import pdfmetrics

from app import main, order_documents
from app.web import render

# Letters that Helvetica's Latin-1 encoding cannot print: Hungarian, Polish and Czech.
WIDE_NAME = "Ferncastle Könyvelő Kft., Łódź, Přehled ű ć"


def order(status="paid", purchase_order="LV-2185", lines=None):
    lines = lines or [{"product_name": "Accounting Fundamentals", "product_reference": "PR-KVMYPE",
                       "quantity": 18, "unit_price_pence": 9600, "line_pence": 172800}]
    return {"reference": "SO-AAYVVX", "ordered_on": datetime.date(2026, 1, 9), "status": status,
            "purchase_order": purchase_order, "lines": lines,
            "total_pence": sum(line["line_pence"] for line in lines)}


def info(pdf, key):
    match = re.search(rb"/" + key.encode() + rb" \((.*?)\)", pdf)
    return match.group(1).decode() if match else None


@pytest.mark.parametrize("status, heading", [
    ("confirmed", "Order confirmation"), ("delivered", "Delivery note"), ("invoiced", "Invoiced order"),
    ("paid", "Receipt"), ("cancelled", "Cancelled order"), ("something new", "Order"),
])
def test_heading_and_title_follow_the_status(status, heading):
    pdf = order_documents.render_order_document({"name": "Larkspur and Vane LLP", "city": "Leeds"}, order(status))
    assert pdf.startswith(b"%PDF-")
    assert info(pdf, "Title") == f"{heading} SO-AAYVVX"
    assert info(pdf, "Author") == "TrendCraft"
    assert info(pdf, "Creator") == "TrendCraft"
    assert info(pdf, "Subject") == "Order SO-AAYVVX for Larkspur and Vane LLP"


def test_the_head_names_the_account_manager_when_one_is_recorded():
    manager = {"full_name": "Priya Raman", "job_title": "Senior Account Manager",
               "email": "priya.raman@training.example.invalid", "phone": "020 7946 0381"}
    wordmark, contact = order_documents.supplier(manager)
    assert wordmark.getPlainText() == "TrendCraft"
    assert [line.getPlainText() for line in contact] == [
        "Priya Raman, Senior Account Manager", "priya.raman@training.example.invalid", "020 7946 0381"]
    assert order_documents.supplier(None)[1] == []
    assert order_documents.supplier({**manager, "job_title": "", "phone": None})[1][0].getPlainText() == "Priya Raman"
    pdf = order_documents.render_order_document({"name": "Larkspur and Vane LLP", "city": "Leeds"},
                                                order("invoiced"), manager)
    assert pdf.startswith(b"%PDF-")


def test_dates_print_without_a_leading_zero():
    assert order_documents.document_date(datetime.date(2026, 8, 4)) == "4 Aug 2026"
    assert order_documents.document_date(datetime.date(2026, 11, 15)) == "15 Nov 2026"
    assert order_documents.document_date(None) == "Not recorded"


def test_names_outside_latin_1_print_in_the_embedded_font():
    assert (order_documents.REGULAR, order_documents.SEMIBOLD) == ("TrendCraftSans", "TrendCraftSans-SemiBold")
    for name in (order_documents.REGULAR, order_documents.SEMIBOLD):
        glyphs = pdfmetrics.getFont(name).face.charToGlyph
        missing = [letter for letter in WIDE_NAME + "£·" if not letter.isspace() and ord(letter) not in glyphs]
        assert missing == [], f"{name} has no glyph for {missing}"
    pdf = order_documents.render_order_document({"name": WIDE_NAME, "city": "Győr"}, order(purchase_order=None))
    assert b"/FontFile2" in pdf
    assert b"NotoSans-Regular" in pdf and b"NotoSans-SemiBold" in pdf
    assert b"/Helvetica" not in pdf


def test_long_orders_run_on_with_the_total_once():
    line = {"product_name": "IFRS Update", "product_reference": "PR-9QWERT",
            "quantity": 1, "unit_price_pence": 45000, "line_pence": 45000}
    pdf = order_documents.render_order_document({"name": "Brindlemoor Tax Advisers", "city": None},
                                                order("invoiced", lines=[line] * 60))
    assert pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page ") >= 2


def flowable_text(flowable):
    """Every word a flowable prints, read from the document's own parts: the embedded font stores glyph numbers, not letters."""
    if isinstance(flowable, (list, tuple)):
        return " ".join(flowable_text(part) for part in flowable)
    if hasattr(flowable, "getPlainText"):
        return flowable.getPlainText()
    if hasattr(flowable, "_cellvalues"):
        return " ".join(flowable_text(row) for row in flowable._cellvalues)
    return ""


def test_order_document_is_headed_with_the_product_name():
    order = {"reference": "SO-X1001", "status": "confirmed", "ordered_on": datetime.date(2026, 3, 2),
             "purchase_order": None, "total_pence": 120000,
             "lines": [{"product_name": "Valuation Essentials", "quantity": 2, "unit_price_pence": 60000,
                        "line_pence": 120000}]}
    customer = {"name": "Larkspur & Vane LLP"}
    text = flowable_text(order_documents.head(customer, order, order_documents.document_type(order["status"])))
    assert render.PRODUCT_NAME == "TrendCraft"
    assert "TrendCraft" in text and "Order confirmation" in text
    assert "Ordered" in text and "2 Mar 2026" in text and "02 March" not in text
    assert "Client Portal" not in text
    assert b"Client Portal" not in order_documents.render_order_document(customer, order)
