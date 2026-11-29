# What it is for: the People list, one person's page with their learning history and one learner's status in a programme, and the directory photo.
# What uses it: the route table in app/main.py; the contact module reuses its context readers.
# What would break without it: no one could find a person, see what they have completed or open their photo.

import datetime
from collections import Counter

from fastapi import Request
from fastapi.responses import Response

from app import db, profile_photo, queries
from app.dates import MISSING, short_date
from app.web.errors import NotFound
from app.web.formatting import (
    COMPLETION_LABELS,
    ENROLMENT_TONES,
    date_range,
    figure,
    number_text,
    overdue_values,
    plural,
    rounded_average,
    share,
    updated_values,
)
from app.web.gate import read_consistent_learning, reject_control_ids, run_customer_request, signed_in_caller
from app.web.links import (
    SECTION_CRUMBS,
    course_order_params,
    email_action,
    learner_target,
    learning_href,
    person_href,
    person_target,
    programme_href,
    programme_params,
    read_course_order_context,
)
from app.web.render import PHOTO_MISS_HEADERS, contact_override, contact_values, render_page, signed_in_values
from app.web.routes.programmes import (
    enrolment_values,
    programme_checkpoint,
    programme_source,
    recorded_role,
    role_sections,
)

PEOPLE_VIEWS = {"all": "All people", "contacts": "Contacts", "learners": "Learners"}
PEOPLE_ROLE_GROUPS_FROM = 20  # All people splits its learners by role when there are more than this many


def people_context(request):
    query = request.query_params.get("q", "").strip()
    view = request.query_params.get("view")
    role = request.query_params.get("role", "").strip()
    return {"q": "" if queries.has_control_characters(query) else query,
            "view": view if view in ("contacts", "learners") else "",
            "role": role if view == "learners" and not queries.has_control_characters(role) else ""}


def people_crumbs(context):
    if not context["view"]:
        return [(learning_href("/people", context), "People")]
    return [(learning_href("/people", {"q": context["q"]}), "People"),
            (learning_href("/people", context), PEOPLE_VIEWS[context["view"]])]


def learner_programme(person, programme_id):
    wanted = queries.uuid_text_or_none(programme_id)
    if not wanted or not person:
        return None
    return next((row for row in person.get("enrolments", ()) if str(row["programme_id"]) == wanted), None)


def person_rows(people, context, history=None):
    """The register rows that match the search and role. history (learners only) maps a person to how many
    programmes they are or were on and their most recent enrolment; contacts have none and show a dash."""
    search_terms = context["q"].casefold().split()
    rows = []
    for person in people:
        searchable = f"{person['full_name']} {person['job_title'] or ''}".casefold()
        same_role = not context["role"] or (person["job_title"] or "").strip().casefold() == context["role"].casefold()
        if same_role and all(term in searchable for term in search_terms):
            record = history.get(person["person_id"]) if history is not None else None
            rows.append({"href": person_href(person["person_id"], context), "name": person["full_name"],
                         "portrait": f"/people/{person['person_id']}/photo" if person["has_photo"] else None,
                         "job_title": person["job_title"], "target": person_target(person["person_id"]),
                         "learner": history is not None, **(record or {"programmes": 0, "latest": None})})
    return rows


def learner_history(programmes, rosters):
    """Per learner: how many programmes they are or were enrolled on, and their most recent enrolment (the
    programme that starts last, as the person page lists it first) as a status word, or its completion date. Built
    from the programmes' own rosters, read once for the page, never one read per person."""
    starts = {row["programme_id"]: (row["starts_on"], row["reference"]) for row in programmes}
    enrolments = {}
    for programme in rosters:
        for row in programme["roster"]:
            enrolments.setdefault(row["person_id"], []).append((starts.get(programme["programme_id"]), row))
    history = {}
    for person_id, rows in enrolments.items():
        rows.sort(key=lambda item: item[0][1] if item[0] else "")
        rows.sort(key=lambda item: item[0][0] if item[0] else datetime.date.min, reverse=True)
        latest = rows[0][1]
        history[person_id] = {
            "programmes": len(rows),
            "latest": {"status": COMPLETION_LABELS.get(latest["status"], latest["status"]),
                       "tone": ENROLMENT_TONES.get(latest["status"], "neutral"),
                       "date": short_date(latest["completed_on"]) if latest["status"] == "completed" and latest["completed_on"] else None}}
    return history


def learner_review(roster, person_id, programme_id, source, origin, role_view=False, course_entry=None):
    """The current learner's neighbours in the programme's in-progress roster."""
    learners = [row for row in roster if row["status"] == "in progress"]
    role = None
    if role_view:
        selected = next((row for row in learners if str(row["person_id"]) == str(person_id)), None)
        if selected is None:
            return None
        role = recorded_role(selected["job_title"])
        learners = [row for row in learners if recorded_role(row["job_title"]) == role]
    index = next((i for i, row in enumerate(learners) if str(row["person_id"]) == str(person_id)), None)
    if index is None:
        return None
    context = {"programme": programme_id, **programme_params(source, origin, course_entry),
               "roster_view": "roles" if role_view else None}

    def entry(row):
        return {"name": row["full_name"], "href": person_href(row["person_id"], context)}

    return {
        "position": index + 1,
        "total": len(learners),
        "role": role,
        "previous": entry(learners[index - 1]) if index else None,
        "next": entry(learners[index + 1]) if index + 1 < len(learners) else None,
    }


def person_detail_values(person, origin_programme_id, origin_href):
    email = (person["email"] or "").strip()
    enrolments = []
    for row in person.get("enrolments", []):
        programme_id = row["programme_id"]
        selected = programme_id == origin_programme_id
        href = origin_href if selected else programme_href(programme_id)
        enrolments.append({"name": row["name"], "href": href, "selected": selected,
                           "checkpoint": programme_checkpoint(row) if selected else None,
                           "programme_attendance": row.get("programme_attendance_pct"),
                           "dates_text": date_range(row["starts_on"], row["ends_on"]), **enrolment_values(row)})
    return {"name": person["full_name"], "role": person["job_title"], "reference": person["reference"],
            "kind": person["kind"].capitalize(), "email": email, "email_href": email_action(email),
            "from_roster": origin_programme_id is not None,
            "enrolments": sorted(enrolments, key=lambda enrolment: not enrolment["selected"])}


def person_figures(person):
    """A learner's Enrolments, Completed (n of n), Average attendance and Average score, from the enrolments the page
    lists. An organisation contact is not in training, so their page has none: its head stands alone."""
    enrolments = person["enrolments"]
    if person["kind"] != "Learner":
        return []
    total = len(enrolments)
    completed = sum(1 for enrolment in enrolments if enrolment["status"] == "Completed")
    in_progress = sum(1 for enrolment in enrolments if enrolment["status"] == "In progress")
    attendance = rounded_average(enrolment["attendance"] for enrolment in enrolments)
    scores = [enrolment["score"] for enrolment in enrolments if enrolment["score"] is not None]
    score = rounded_average(scores)
    return [
        figure("Enrolments", number_text(total), "programme" if total == 1 else "programmes",
               note=f"{in_progress:,} in progress" if total else "Not enrolled yet"),
        figure("Completed", number_text(completed), f"of {total:,}",
               meter={"share": share(completed, total), "series": "success",
                      "label": f"{completed:,} of {total:,} programmes completed"}),
        figure("Average attendance", MISSING if attendance is None else f"{attendance}%",
               note="Not recorded" if attendance is None else None,
               meter=None if attendance is None else {"share": attendance, "series": "series-attendance",
                                                      "label": f"{attendance}% average attendance"}),
        figure("Average score", MISSING if score is None else f"{score}%",
               note="Not recorded" if score is None else plural(len(scores), "recorded score", "recorded scores")),
    ]


def people_page(request: Request):
    def read(conn):
        page = queries.read_people_page(conn)
        programmes = queries.read_programme_reports(conn)
        rosters = [programme for programme in (queries.read_programme(conn, row["programme_id"]) for row in programmes)
                   if programme]
        return page, learner_history(programmes, rosters), queries.read_sync_stamp(conn)

    caller, user, (page, history, stamp) = run_customer_request(request, read)
    context = people_context(request)
    learner_roles = {(person["job_title"] or "").strip().casefold() for person in page["learners"]
                     if (person["job_title"] or "").strip()}
    people_figures = [
        figure("People", number_text(len(page["contacts"]) + len(page["learners"])), note="Organisation totals"),
        figure("Contacts", number_text(len(page["contacts"])), note="People you work with"),
        figure("Learners", number_text(len(page["learners"])), note="Enrolled in training"),
        figure("Roles", number_text(len(learner_roles)), note="Recorded learner roles"),
    ]
    view = context["view"] or "all"
    query = context["q"]
    search_context = {**context, "role": ""}
    sections = [
        {"title": "Organisation contacts", "key": "contacts", "people": person_rows(page["contacts"], search_context)},
        {"title": "Learners", "key": "learners", "people": person_rows(page["learners"], search_context, history)},
    ]
    counts = {section["key"]: len(section["people"]) for section in sections}
    counts["all"] = sum(counts.values())
    searched_learners = sections[1]["people"]
    role_people = person_rows(page["learners"], context, history) if context["role"] else []
    if context["role"]:
        sections[1]["people"] = role_people
    views = [
        {"key": key, "label": label, "count": number_text(counts[key]),
         "href": learning_href("/people", {"q": query, "view": key if key != "all" else None})}
        for key, label in PEOPLE_VIEWS.items()
    ]
    if view != "all":
        sections = [section for section in sections if section["key"] == view]
    elif len(page["learners"]) > PEOPLE_ROLE_GROUPS_FROM and sections[1]["people"]:
        # A long register gets landmarks: the learners split by role; a role with no match is left out.
        sections = [sections[0], *role_sections(sections[1]["people"])]
    # Learners by role counts the learners the search found, and each role keeps the search when it filters.
    role_counts = Counter(recorded_role(person["job_title"]) for person in searched_learners)
    most = max(role_counts.values(), default=0)
    learners_by_role = [
        {"name": name, "count": count, "share": share(count, most), "current": name.casefold() == context["role"].casefold(),
         "href": learning_href("/people", {"q": query, "view": "learners", "role": name}) if name != "No role recorded" else None}
        for name, count in sorted(role_counts.items(), key=lambda item: (-item[1], item[0].casefold()))
    ]
    return render_page(request, "pages/people.html", **signed_in_values(caller, user, page["customer"], "people", "People"),
                       sync_overdue=overdue_values(stamp), figures=people_figures,
                       query=query, view=view, views=views, sections=sections,
                       role=context["role"], role_count=plural(len(role_people), "learner", "learners"),
                       learners_by_role=learners_by_role,
                       clear_href=learning_href("/people", {"view": context["view"]}),
                       has_records=bool(page["contacts"] or page["learners"]) if view == "all" else bool(page[view]))


def read_person_programme_context(conn, request, person, source_key):
    programme = learner_programme(person, request.query_params.get("programme"))
    source = programme_source(request.query_params.get(source_key))
    origin = None
    if programme and source in ("products", "orders"):
        origin = read_course_order_context(conn, request, programme["product_id"], "order_from")
    if source == "orders" and not origin:
        source = "reports"
    return programme, source, origin


def person_page(request: Request, person_id: str):
    reject_control_ids(person_id)
    wanted = queries.uuid_text_or_none(person_id)
    requested_programme = queries.uuid_text_or_none(request.query_params.get("programme"))
    role_view = request.query_params.get("roster_view") == "roles"
    course_entry = request.query_params.get("course_entry")

    def read(conn):
        page = queries.read_person_page(conn, wanted)
        lineage = read_person_programme_context(conn, request, page["person"], "from")
        selected, source, origin = lineage
        review = None
        if selected and selected["status"] == "in progress":
            programme_page = queries.read_programme(conn, selected["programme_id"])
            if programme_page:
                review = learner_review(programme_page["roster"], wanted, selected["programme_id"], source, origin, role_view, course_entry)
        return page, lineage, review

    def read_with_stamp(conn):
        return read_consistent_learning(conn, read) if requested_programme else (read(conn), None)

    caller, user, ((page, (programme, source, origin), review), stamp) = run_customer_request(request, read_with_stamp)
    person = page["person"]
    if person is None:
        raise NotFound()
    programme_id, programme_return = None, None
    if programme:
        programme_id = programme["programme_id"]
        programme_context = programme_params(source, origin, course_entry)
        return_params = {**programme_context, "view": "roles" if role_view else None,
                         "selected": wanted if role_view else None}
        programme_return = f"{learning_href(f'/programmes/{programme_id}', return_params)}#{learner_target(wanted)}"
        active_nav = origin["section"] if origin else source
        crumbs = [SECTION_CRUMBS[active_nav], (programme_return, programme["name"])]
        provider_context = {"programme": programme_id, "programme_from": source if source != "reports" else None,
                            "roster_view": "roles" if role_view else None,
                            **course_order_params(origin, "order_from"),
                            "course_entry": programme_context["course_entry"]}
    else:
        provider_context = people_context(request)
        crumbs, active_nav = people_crumbs(provider_context), "people"
        # Back returns to this person's row in the People register, which takes focus there.
        crumbs[-1] = (f"{crumbs[-1][0]}#{person_target(wanted)}", crumbs[-1][1])
    provider_href = None
    provider = contact_values(contact_override() or page["contact"])
    if provider:
        provider_href = learning_href("/contact", {"from": "people", "person": wanted, **provider_context})
    person_values = person_detail_values(person, programme_id, programme_return)
    return render_page(request, "pages/person_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, person["full_name"]),
                       employer=page["customer"]["name"], person=person_values, figures=person_figures(person_values),
                       sync_overdue=overdue_values(stamp),
                       crumbs=crumbs, provider_href=provider_href, provider=provider, review=review,
                       programme_return=programme_return,
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]) if programme and stamp else None,
                       learner_status_href=person_href(wanted, {"programme": programme_id, **programme_context,
                                                                "roster_view": "roles" if role_view else None})
                       if programme and programme["status"] == "in progress" else None)


PORTRAIT_HEADERS = {"Cache-Control": "private, max-age=300", "Vary": "Cookie", "X-Content-Type-Options": "nosniff"}


def person_photo(request: Request, person_id: str):
    """Serve a customer-scoped directory portrait with the same miss for unknown and inaccessible people."""
    caller = signed_in_caller(request)
    person_uuid = queries.uuid_text_or_none(person_id)
    if person_uuid is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    with db.customer_request(caller.tenant_id, caller.object_id) as (conn, user):
        row = conn.execute(
            "SELECT directory_photo, directory_photo_type FROM people WHERE person_id = %s", [person_uuid]
        ).fetchone() if user.customer_id is not None else None
    found = profile_photo.checked_photo(bytes(row["directory_photo"]), row["directory_photo_type"]) if row and row["directory_photo"] else None
    if found is None:
        return Response(status_code=404, headers=PHOTO_MISS_HEADERS)
    return Response(found.body, media_type=found.content_type, headers=PORTRAIT_HEADERS)
