# What it is for: builds the links between records and carries the return context (which page and which order a person came from) so a Back link lands where they started.
# What uses it: the programme, people, order, course, report and contact modules in app/web/routes.
# What would break without it: links between records would lose where the person came from, and each route would build its own query strings.

from urllib.parse import quote, urlencode

from app import queries
from app.web.formatting import number_text, pounds_text


def read_course_order_context(conn, request, product_id, source_key):
    order_id = queries.uuid_text_or_none(request.query_params.get("order"))
    if not product_id or not order_id:
        return None
    line_id = queries.uuid_text_or_none(request.query_params.get("line"))
    order = queries.read_course_order_line(conn, product_id, order_id, line_id)
    if order is None:
        return None
    overview = request.query_params.get(source_key) == "overview"
    paid_raw = request.query_params.get("paid_course")
    paid_course = "other" if paid_raw == "other" else queries.uuid_text_or_none(paid_raw)
    receipt = learning_href(f"/orders/{order_id}", {"from": "overview" if overview else None, "paid_course": paid_course})
    return {
        "href": f"{receipt}#line-{order['line_id']}", "reference": order["reference"],
        "section": "overview" if overview else "orders", "order": order_id,
        "line": line_id if line_id == str(order["line_id"]) else None, "paid_course": paid_course,
        "quantity": number_text(order["quantity"]), "unit_price": pounds_text(order["unit_price_pence"]),
        "amount": pounds_text(order["line_pence"]),
    }


def course_order_params(context, source_key):
    if context is None:
        return {}
    return {"order": context["order"], source_key: "overview" if context["section"] == "overview" else None,
            "line": context["line"], "paid_course": context.get("paid_course")}


def learning_href(path, context):
    query = urlencode({key: value for key, value in context.items() if value})
    return f"{path}?{query}" if query else path


def person_href(person_id, context):
    return learning_href(f"/people/{person_id}", context)


def person_target(person_id):
    """The id of a person's row in the People register, so Back from the person returns to it."""
    return f"person-{person_id}"


def email_action(email):
    local, _, domain = email.partition("@")
    if local and domain and "@" not in domain and not queries.has_control_characters(email) and not any(
            char.isspace() for char in email):
        return "mailto:" + quote(email, safe="@.+")
    return ""


SECTION_CRUMBS = {
    "overview": ("/", "Overview"), "orders": ("/orders", "Orders"),
    "products": ("/products", "Courses"), "reports": ("/reports", "Reports"),
}


def programme_params(source, origin=None, course_entry=None):
    return {"from": source if source in ("overview", "products", "orders") else None,
            **course_order_params(origin, "order_from"),
            "course_entry": "primary" if source == "products" and course_entry == "primary" else None}


def programme_href(programme_id, source="reports", origin=None, course_entry=None):
    return learning_href(f"/programmes/{programme_id}", programme_params(source, origin, course_entry))


def programme_roles_href(programme_id, source, origin=None, role=None, course_entry=None):
    query = {**programme_params(source, origin, course_entry), "view": "roles", "role": role}
    anchor = f"role-{role}" if role else "roles"
    return f"{learning_href(f'/programmes/{programme_id}', query)}#{anchor}"


def learner_target(person_id):
    return f"learner-{person_id}"
