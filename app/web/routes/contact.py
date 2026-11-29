# What it is for: the Point of contact page, which also shows the learner-aware contact when a person came from a learner or a programme.
# What uses it: the route table in app/main.py.
# What would break without it: no one could see who to contact about their account or a learner.

from urllib.parse import quote

from fastapi import Request

from app import queries
from app.dates import long_date, short_date
from app.web.formatting import uk_time, updated_values
from app.web.gate import read_consistent_learning, run_customer_request
from app.web.links import SECTION_CRUMBS, email_action, person_href, programme_params
from app.web.render import contact_override, contact_values, render_page, signed_in_values
from app.web.routes.people import people_context, people_crumbs, read_person_programme_context
from app.web.routes.programmes import programme_checkpoint


def contact_page(request: Request):
    from_people = request.query_params.get("from") == "people"
    person_id = queries.uuid_text_or_none(request.query_params.get("person")) if from_people else None

    def read(conn):
        page = queries.read_contact_page(conn, person_id)
        lineage = read_person_programme_context(conn, request, page["person"], "programme_from")
        return page, lineage

    requested_programme = queries.uuid_text_or_none(request.query_params.get("programme")) if person_id else None
    caller, user, ((page, (programme, source, origin)), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read) if requested_programme else (read(conn), None))
    active_nav, crumbs = "overview", [SECTION_CRUMBS["overview"]]
    question_context = None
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
                           **programme_params(source, origin, request.query_params.get("course_entry")),
                           "roster_view": "roles" if request.query_params.get("roster_view") == "roles" else None}
                active_nav = origin["section"] if origin else source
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
