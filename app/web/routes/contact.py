# What it is for: the Point of contact page, which also shows the learner-aware contact when a person came from a learner or a programme.
# What uses it: the route table in app/main.py.
# What would break without it: no one could see who to contact about their account or a learner.

from urllib.parse import quote

from fastapi import Request

from app import queries
from app.dates import long_date, short_date
from app.web.charts import course_tokens
from app.web.formatting import uk_time, updated_values
from app.web.gate import read_consistent_learning, run_customer_request
from app.web.links import (SECTION_CRUMBS, course_order_params, email_action, learning_href, person_href,
                           programme_params, read_course_order_context)
from app.web.render import contact_override, contact_values, render_page, signed_in_values
from app.web.routes.orders import orders_values, paid_spend_source
from app.web.routes.people import people_context, people_crumbs, read_person_programme_context
from app.web.routes.programmes import programme_checkpoint


def contact_page(request: Request):
    source = request.query_params.get("from")
    from_people = source == "people"
    person_id = queries.uuid_text_or_none(request.query_params.get("person")) if from_people else None
    order_id = queries.uuid_text_or_none(request.query_params.get("order")) if source == "order" else None
    course_id = queries.uuid_text_or_none(request.query_params.get("course")) if source == "course" else None
    requested_paid_source = request.query_params.get("paid_source") if source == "orders" else None

    def read(conn):
        page = queries.read_contact_page(conn, person_id)
        lineage = read_person_programme_context(conn, request, page["person"], "programme_from")
        order = queries.read_order_page(conn, order_id)["order"] if order_id else None
        course = queries.read_product_page(conn, course_id)["product"] if course_id else None
        origin = read_course_order_context(conn, request, course_id, "order_from") if course else None
        paid_source = None
        if requested_paid_source:
            values = orders_values(queries.read_orders(conn), course_tokens(queries.read_products(conn)))
            paid_source = paid_spend_source(values["paid_spend"], requested_paid_source)
        return page, lineage, order, course, origin, paid_source

    requested_programme = queries.uuid_text_or_none(request.query_params.get("programme")) if person_id else None
    caller, user, (values, stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read) if requested_programme else (read(conn), None))
    page, (programme, programme_source, programme_origin), order, course, course_origin, paid_source = values
    active_nav, crumbs = "overview", [SECTION_CRUMBS["overview"]]
    question_context = None
    if source == "overview":
        crumbs = [("/#overview-point-of-contact", "Overview")]
    elif source == "orders":
        href = learning_href("/orders", {"paid_source": paid_source["target"] if paid_source else None})
        active_nav, crumbs = "orders", [(href + "#order-help-contact", "Orders")]
    elif source == "order" and order:
        overview = request.query_params.get("order_from") == "overview"
        active_nav = "overview" if overview else "orders"
        paid_raw = request.query_params.get("paid_course")
        paid_course = "other" if paid_raw == "other" else queries.uuid_text_or_none(paid_raw)
        href = learning_href(f"/orders/{order_id}", {"from": "overview" if overview else None, "paid_course": paid_course})
        crumbs = [SECTION_CRUMBS[active_nav], (href + "#order-contact", order["reference"])]
    elif source == "course" and course:
        active_nav = course_origin["section"] if course_origin else "products"
        href = learning_href(f"/products/{course_id}", course_order_params(course_origin, "from"))
        crumbs = [SECTION_CRUMBS[active_nav], (href + "#course-contact", course["name"])]
    if from_people:
        context = people_context(request)
        active_nav, crumbs = "people", people_crumbs(context)
        person = page["person"]
        if person:
            if programme and person["kind"] == "learner":
                question_context = {"programme": programme["name"], "learner": person["full_name"],
                                    **programme_checkpoint(programme),
                                    "completed_on": short_date(programme["completed_on"]) if programme["completed_on"] else None,
                                    "completed_on_long": long_date(programme["completed_on"]) if programme["completed_on"] else None,
                                    "completed_on_iso": programme["completed_on"].isoformat() if programme["completed_on"] else None}
                context = {"programme": programme["programme_id"],
                           **programme_params(programme_source, programme_origin, request.query_params.get("course_entry")),
                           "roster_view": "roles" if request.query_params.get("roster_view") == "roles" else None}
                active_nav = programme_origin["section"] if programme_origin else programme_source
                crumbs = [SECTION_CRUMBS[active_nav]]
            crumbs.append((f"{person_href(person_id, context)}#provider-contact", person["full_name"]))
    contact = contact_values(contact_override() or page["contact"])
    contact_email_href = email_action((contact["email"] or "").strip()) if contact else ""
    draft_body = None
    draft_href = None
    if contact_email_href and question_context:
        reference = question_context["reference"]
        if not queries.has_control_characters(reference):
            contact_email_href += "?subject=" + quote("Question about " + reference, safe="")
            draft_lines = [
                "Hello,",
                "",
                "Could you check this learner's completion record?",
                "",
                f"Programme: {' '.join(question_context['programme'].split())}",
                f"Programme reference: {' '.join(reference.split())}",
                f"Learner: {' '.join(question_context['learner'].split())}",
                f"Recorded status: {question_context['status']}",
                f"Recorded completion date: {question_context['completed_on_long'] or 'Not recorded'}",
            ]
            if stamp and stamp["synced_at"]:
                local = uk_time(stamp["synced_at"])
                synced = f"{long_date(local)} {local:%H:%M %Z}"
                draft_lines.append(f"Records last updated: {synced}")
            draft_body = "\n".join(draft_lines + ["", "Thank you"])
            draft_href = contact_email_href + "&body=" + quote(draft_body.replace("\n", "\r\n"), safe="")
    return render_page(request, "pages/contact.html",
                       **signed_in_values(caller, user, page["customer"], active_nav,
                                          contact["name"] if contact else "Point of contact"),
                       crumbs=crumbs, contact=contact, contact_email_href=contact_email_href,
                       question_context=question_context, draft_body=draft_body, draft_href=draft_href,
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]) if question_context and stamp else None)
