# What it is for: the Orders list, one order's page with its lines and programmes, and the order PDF.
# What uses it: the route table in app/main.py; the overview module reuses order_row for the recent-orders card.
# What would break without it: no one could see, open or download an order.

import datetime
import re
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import Response

from app import db, order_documents, queries
from app.dates import short_date
from app.web.charts import course_months, course_tokens, orders_by_course
from app.web.errors import NotFound
from app.web.formatting import UK_TIME, number_text, order_look, overdue_values, plural, pounds_text, share
from app.web.gate import reject_control_ids, route_of, run_customer_request
from app.web.links import SECTION_CRUMBS, learning_href
from app.web.render import NO_STORE, contact_override, contact_values, render_page, signed_in_values
from app.web.routes.programmes import course_programme_row

def order_row(order):
    return {"href": f"/orders/{order['order_id']}",
            "target": f"order-{order['order_id']}",
            "title": order["reference"],
            "purchase_order": order.get("purchase_order"),
            "date_text": short_date(order["ordered_on"]),
            "amount": pounds_text(order["total_pence"]),
            "product_names": order.get("product_names", []),
            "purchase_lines": [
                {**line,
                 "quantity_label": plural(line["quantity"], "unit", "units"),
                 "unit_price": pounds_text(line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None,
                 "line_amount": pounds_text(line["quantity"] * line["unit_price_pence"])
                 if line.get("unit_price_pence") is not None else None}
                for line in order.get("purchase_lines", [])
            ],
            "show_recorded_prices": order["status"] == "paid",
            **order_look(order["status"]),
            }


def orders_values(orders, tokens=None):
    open_rows = [order_row(o) for o in orders if o["status"] in queries.OPEN_ORDER_STATUSES]
    closed_rows = [order_row(o) for o in orders if o["status"] not in queries.OPEN_ORDER_STATUSES]
    has_recorded_prices = any(
        order["show_recorded_prices"] and any(line["unit_price"] is not None for line in order["purchase_lines"])
        for order in closed_rows
    )
    has_course_formats = any(
        line.get("format")
        for order in open_rows + closed_rows
        for line in order["purchase_lines"]
    )
    paid_courses = {}
    for order in orders:
        if order["status"] != "paid":
            continue
        for line in order.get("purchase_lines", []):
            product_id = line.get("product_id")
            amount = (line.get("quantity") or 0) * (line.get("unit_price_pence") or 0)
            if product_id is None or amount <= 0:
                continue
            course = paid_courses.setdefault(str(product_id), {
                "id": str(product_id), "name": line.get("name") or "Unnamed course", "amount": 0, "sources": {},
            })
            course["amount"] += amount
            order_id = str(order["order_id"])
            source = course["sources"].setdefault(order_id, {
                "id": order_id, "reference": order["reference"], "purchase_order": order.get("purchase_order"),
                "date": short_date(order["ordered_on"]), "amount": 0, "line_ids": [],
            })
            source["amount"] += amount
            source["line_ids"].append(queries.uuid_text_or_none(str(line.get("line_id") or "")))
    ranked_courses = sorted(paid_courses.values(), key=lambda course: (-course["amount"], course["name"]))
    if len(ranked_courses) > 4:
        other_sources = {}
        for course in ranked_courses[3:]:
            for source in course["sources"].values():
                other = other_sources.setdefault(source["id"], {**source, "amount": 0})
                other["amount"] += source["amount"]
        order_positions = {str(order["order_id"]): index for index, order in enumerate(orders)}
        other_sources = dict(sorted(other_sources.items(), key=lambda item: order_positions[item[0]]))
        ranked_courses = ranked_courses[:3] + [{
            "id": "other",
            "name": "Other courses",
            "amount": sum(course["amount"] for course in ranked_courses[3:]),
            "sources": other_sources,
        }]
    paid_total = sum(course["amount"] for course in ranked_courses)
    recorded_paid_total = sum(order["total_pence"] for order in orders if order["status"] == "paid")
    tokens = tokens or {}
    paid_spend = [
        {"name": course["name"], "amount": pounds_text(course["amount"]),
         "token": tokens.get(course["id"], "course-other"),
         "share": round(100 * course["amount"] / paid_total, 2),
         "sources": [
             {"href": (learning_href(f"/orders/{source['id']}", {"paid_course": course["id"]}) + f"#line-{source['line_ids'][0]}"
                       if course["id"] != "other" and len(source["line_ids"]) == 1 and source["line_ids"][0]
                       else learning_href(f"/orders/{source['id']}", {"paid_course": course["id"]})),
              "target": f"paid-spend-{course['id']}-{source['id']}",
              "label": (source["purchase_order"] or "").strip() or source["reference"],
              "reference": source["reference"], "date": source["date"],
              "amount": pounds_text(source["amount"])}
             for source in course["sources"].values()
         ]}
        for course in ranked_courses
    ] if paid_total and paid_total == recorded_paid_total else []
    return {"sections": [{"title": "Open", "orders": open_rows},
                         {"title": "Closed", "orders": closed_rows, "has_recorded_prices": has_recorded_prices}],
            "has_course_formats": has_course_formats, "paid_spend": paid_spend,
            "paid_spend_total": pounds_text(paid_total) if paid_spend else None}


def order_detail_values(order, from_overview, programmes=()):
    """The order page's values; programmes (run on its courses) link through their course's line on this order."""
    look = order_look(order["status"])
    parent = {"order": order["order_id"], "from": "overview" if from_overview else None}
    line_of = {line["product_id"]: str(line["line_id"]) for line in reversed(order["lines"])}  # a course's first line
    origin = {"order": str(order["order_id"]), "section": "overview" if from_overview else "orders"}
    lines = [{"title": line["product_name"], "target": f"line-{line['line_id']}",
              "href": learning_href(f"/products/{line['product_id']}", {**parent, "line": line["line_id"]}),
              "reference": line["product_reference"],
              "quantity": number_text(line["quantity"]),
              "unit_price": pounds_text(line["unit_price_pence"]),
              "amount": pounds_text(line["line_pence"])} for line in order["lines"]]
    return {"title": order["reference"], "target": f"order-{order['order_id']}", **look, "purchase_order": order["purchase_order"],
            "document_href": f"/orders/{order['order_id']}/document.pdf",
            "document_label": "Receipt PDF" if order["status"] == "paid" else "Order PDF",
            "quantity": number_text(sum(line["quantity"] for line in order["lines"])),
            "courses": plural(len(line_of), "course", "courses"),
            "course_scope": "this course" if len(line_of) == 1 else "these courses",
            "amount": pounds_text(order["total_pence"]), "date_text": short_date(order["ordered_on"]),
            "lines": lines, "programmes": [
                course_programme_row(g, {**origin, "line": line_of[g["product_id"]]}, f"order-programme-{g['programme_id']}")
                for g in programmes if g["product_id"] in line_of]}


def order_figures(order):
    """Order total, Ordered, Status and Booked units (across how many courses): each stated here and nowhere below."""
    return [
        {"label": "Order total", "sign": "£", "value": order["amount"]},
        {"label": "Ordered", "value": order["date_text"]},
        {"label": "Status", "value": order["status"]},
        {"label": "Booked units", "value": order["quantity"], "note": "Across " + order["courses"]},
    ]


def orders_figures(orders):
    """Orders, Open, Total value and Paid, from the customer's own orders."""
    total = sum(o["total_pence"] for o in orders)
    paid = sum(o["total_pence"] for o in orders if o["status"] == "paid")
    open_count = sum(1 for o in orders if o["status"] in queries.OPEN_ORDER_STATUSES)
    dates = [o["ordered_on"] for o in orders if o["ordered_on"]]
    return [
        {"label": "Orders", "value": f"{len(orders):,}",
         "note": f"Latest {short_date(max(dates))}" if dates else "None placed yet"},
        {"label": "Open", "value": f"{open_count:,}", "unit": f"of {len(orders):,}",
         "meter": {"share": share(open_count, len(orders)), "label": f"{open_count:,} of {len(orders):,} orders open"}},
        {"label": "Total value", "sign": "£", "value": pounds_text(total)},
        {"label": "Paid", "sign": "£", "value": pounds_text(paid),
         "meter": {"share": share(paid, total), "series": "success",
                   "label": f"£{pounds_text(paid)} of £{pounds_text(total)} paid"}},
    ]


def orders_page(request: Request):
    caller, user, (page, stamp, products) = run_customer_request(
        request, lambda conn: (queries.read_orders_page(conn), queries.read_sync_stamp(conn), queries.read_products(conn)))
    values = orders_values(page["orders"], course_tokens(products))
    today = datetime.datetime.now(UK_TIME).date()
    requested_source = request.query_params.get("paid_source")
    paid_source = next(
        (source["target"] for course in values["paid_spend"] for source in course["sources"]
         if source["target"] == requested_source),
        None,
    )
    override = contact_override()
    contact = contact_values(override or page["contact"])
    return render_page(request, "orders.html", **signed_in_values(caller, user, page["customer"], "orders", "Orders"),
                       order_contact=contact, paid_source=paid_source, sync_overdue=overdue_values(stamp),
                       figures=orders_figures(page["orders"]),
                       order_activity=course_months(orders_by_course(page["orders"], products, today), today, products),
                       **values)


def order_page(request: Request, order_id: str):
    """One order. A malformed ID, a missing ID and another customer's ID all give the same not-found page."""
    from_overview = request.query_params.get("from") == "overview"
    reject_control_ids(order_id)
    wanted = queries.uuid_text_or_none(order_id)
    raw_course = request.query_params.get("paid_course")
    course = "other" if raw_course == "other" else queries.uuid_text_or_none(raw_course)

    def read(conn):
        page = queries.read_order_page(conn, wanted)
        page["stamp"] = queries.read_sync_stamp(conn)
        page["contact"] = queries.read_point_of_contact(conn) if page["order"] else None
        page["paid_source"] = None
        page["paid_line"] = None
        if not from_overview and course and page["order"] and page["order"]["status"] == "paid":
            target = f"paid-spend-{course}-{wanted}"
            values = orders_values(queries.read_orders(conn))
            source = next((source for group in values["paid_spend"] for source in group["sources"]
                           if source["target"] == target), None)
            if source:
                page["paid_source"] = target
                page["paid_line"] = urlsplit(source["href"]).fragment or None
        return page

    caller, user, page = run_customer_request(request, read)
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    order = order_detail_values(page["order"], from_overview, page["programmes"])
    section = "overview" if from_overview else "orders"
    crumbs = [SECTION_CRUMBS["overview"]] if from_overview else [(f"/orders#{order['target']}", "Orders")]
    paid_return_href = None
    if page["paid_source"]:
        target = page["paid_source"]
        paid_return_href = f"/orders?paid_source={target}#{target}"
        if not page["paid_line"]:
            crumbs = [(paid_return_href, "Paid spend")]
    return render_page(request, "order_detail.html",
                       **signed_in_values(caller, user, page["customer"], section, order["title"]),
                       crumbs=crumbs, order=order, paid_line=page["paid_line"], paid_return_href=paid_return_href,
                       sync_overdue=overdue_values(page["stamp"]), figures=order_figures(order),
                       order_contact=contact_values(contact_override() or page["contact"]))


def order_document(request: Request, order_id: str):
    """Download one order from the same customer-scoped read as its detail page."""
    reject_control_ids(order_id)
    wanted = queries.uuid_text_or_none(order_id)
    caller, user, page = run_customer_request(
        request, lambda conn: {**queries.read_order_page(conn, wanted), "contact": queries.read_point_of_contact(conn)})
    if page["order"] is None:
        db.write_audit("detail not found", "not-found page shown", route_of(request),
                       caller.tenant_id, caller.object_id, user.customer_id, order_id)
        raise NotFound()
    order = page["order"]
    content = order_documents.render_order_document(page["customer"], order, contact_override() or page["contact"])
    reference = re.sub(r"[^A-Za-z0-9_-]+", "-", order["reference"]).strip("-_")[:80] or str(wanted)
    prefix = "receipt" if order["status"] == "paid" else "order"
    return Response(content, media_type="application/pdf", headers={
        **NO_STORE,
        "Content-Disposition": f'attachment; filename="{prefix}-{reference}.pdf"',
    })
