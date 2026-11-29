# What it is for: the Courses list and one course's page: its price, the orders that booked it, its programmes and its sample exercise.
# What uses it: the route table in app/main.py.
# What would break without it: no one could see the courses a customer has bought or open one.

import json

from fastapi import Request

from app import queries
from app.dates import MISSING, short_date
from app.paths import APP_DIR
from app.web.charts import course_usage
from app.web.errors import NotFound
from app.web.formatting import figure, number_text, order_look, overdue_values, plural, pounds_text, updated_values
from app.web.gate import read_consistent_learning, reject_control_ids, run_customer_request
from app.web.links import SECTION_CRUMBS, read_course_order_context
from app.web.render import contact_override, contact_values, render_page, signed_in_values
from app.web.routes.programmes import course_programme_row

# Example exercises are written separately from course records; a course without one shows none.
_COURSE_SAMPLE_EXERCISES = {
    sample["product_id"]: sample
    for sample in json.loads((APP_DIR / "content" / "course_sample_exercises.json").read_text(encoding="utf-8"))["samples"]
}


def product_row(product):
    return {"href": f"/products/{product['product_id']}", "target": f"product-{product['product_id']}",
            "title": product["name"],
            "format": product["format"] or "Format not specified",
            "sample": _COURSE_SAMPLE_EXERCISES.get(str(product["product_id"])),
            "reference": product["reference"], "amount": pounds_text(product["price_pence"])}


def product_detail_values(product, origin):
    return {**product_row(product), "orders": [
        {"href": origin["href"] if origin and origin["order"] == str(order["order_id"]) else f"/orders/{order['order_id']}",
         "title": order["reference"],
         "order_id": str(order["order_id"]),
         "document_href": f"/orders/{order['order_id']}/document.pdf",
         "document_label": "Receipt PDF" if order["status"] == "paid" else "Order PDF",
         "date_text": short_date(order["ordered_on"]),
         "quantity": plural(order["quantity"], "unit", "units"), **order_look(order["status"])}
        for order in product["orders"]
    ], "programmes": [course_programme_row(g, origin, f"course-programme-{g['programme_id']}")
                      for g in product["programmes"]]}


def product_figures(product):
    """The course page's four figures: its list price, the units booked on orders not cancelled, and how many
    orders and programmes use it."""
    units = sum(order["quantity"] or 0 for order in product["orders"] if order["status"] != "cancelled")
    return [
        figure("List price", pounds_text(product["price_pence"]), sign="£", note="Per learner"),
        figure("Booked units", number_text(units), note="Across orders not cancelled"),
        figure("Orders", number_text(len(product["orders"]))),
        figure("Programmes", number_text(len(product["programmes"]))),
    ]


def products_page(request: Request):
    caller, user, (page, stamp) = run_customer_request(
        request, lambda conn: (queries.read_products_page(conn), queries.read_sync_stamp(conn)))
    products = page["products"]
    units = sum(page["bookings"].get(product["product_id"]) or 0 for product in products)
    prices = sorted({product["price_pence"] for product in products})
    figures = [
        figure("Courses", number_text(len(products)), note="In your catalogue"),
        figure("Booked units", number_text(units), note="Across all orders not cancelled"),
        figure("Programmes", number_text(page["programmes"]), note="Run on these courses"),
        figure("List prices", pounds_text(prices[0]) if prices else MISSING, f"to £{pounds_text(prices[-1])}" if len(prices) > 1 else None,
               sign="£" if prices else None, note=None if len(prices) > 1 else "Per learner"),
    ]
    return render_page(request, "pages/products.html",
                       **signed_in_values(caller, user, page["customer"], "products", "Courses"),
                       sync_overdue=overdue_values(stamp), figures=figures,
                       products=[product_row(product) for product in products],
                       course_usage=course_usage(products, page["bookings"]))


def product_page(request: Request, product_id: str):
    reject_control_ids(product_id)
    wanted = queries.uuid_text_or_none(product_id)

    def read(conn):
        page = queries.read_product_page(conn, wanted)
        origin = read_course_order_context(conn, request, wanted, "from") if page["product"] else None
        contact = queries.read_point_of_contact(conn) if page["product"] else None
        return page, origin, contact

    caller, user, ((page, origin, contact), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    product = page["product"]
    if product is None:
        raise NotFound()
    product_view = product_detail_values(product, origin)
    active_nav = origin["section"] if origin else "products"
    if origin:
        crumbs = [SECTION_CRUMBS[active_nav], (origin["href"], origin["reference"])]
    else:
        crumbs = [(f"/products#{product_view['target']}", "Courses")]
    return render_page(request, "pages/product_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, product["name"]),
                       crumbs=crumbs, product=product_view, booking=origin,
                       sync_overdue=overdue_values(stamp), figures=product_figures(product),
                       course_contact=contact_values(contact_override() or contact),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]))
