# What it is for: a programme (a run of a course for one customer): its state, dates, learner counts, role coverage and handover dates, and the programme page.
# What uses it: the overview, orders, products, people, reports and contact modules reuse its helpers; app/main.py serves /programmes/{programme_id}.
# What would break without it: the programme page and every programme row on Overview, Reports, orders and courses would be missing.

import datetime
import hashlib
from collections import Counter
from urllib.parse import quote

from fastapi import Request

from app import queries
from app.dates import MISSING, long_date, short_date
from app.web.charts import attendance_by_role
from app.web.errors import NotFound
from app.web.formatting import (
    COMPLETION_LABELS,
    ENROLMENT_TONES,
    UK_TIME,
    date_range,
    figure,
    number_text,
    overdue_values,
    rounded_average,
    share,
    updated_values,
)
from app.web.gate import read_consistent_learning, reject_control_ids, run_customer_request
from app.web.links import (
    SECTION_CRUMBS,
    course_order_params,
    learner_target,
    learning_href,
    person_href,
    programme_href,
    programme_params,
    programme_roles_href,
    read_course_order_context,
)
from app.web.render import render_page, signed_in_values


def course_programme_row(g, origin, target, source="products"):
    """A row of the Programmes register on a course or an order: the programme, its state and its learners."""
    return {**programme_summary(g, datetime.datetime.now(UK_TIME).date(), source, origin), "target": target,
            "enrolled": number_text(g["enrolled"]), "completed": number_text(g["completed"]), "has_enrolments": bool(g["enrolled"]),
            "in_progress": g["in_progress"], "withdrawn": g["withdrawn"]}


def programme_source(value):
    return value if value in ("overview", "products", "orders") else "reports"


def role_sections(rows):
    """Learners split by role, roles in alphabetical order, for a long register (an empty role is left out)."""
    groups = {}
    for row in rows:
        groups.setdefault(recorded_role(row["job_title"]), []).append(row)
    return [{"title": name, "key": f"role-{role_key(name)}", "people": groups[name], "role_group": True}
            for name in sorted(groups, key=lambda name: (name == "No role recorded", name.casefold()))]


def recorded_role(job_title):
    return (job_title or "").strip() or "No role recorded"


def role_key(name):
    return hashlib.sha256(name.encode()).hexdigest()[:16]


def enrolment_values(row):
    status = row["status"]
    return {"status": COMPLETION_LABELS[status], "tone": ENROLMENT_TONES[status],
            "attendance": row["attendance_pct"], "score": row["score"],
            "completed_on": short_date(row["completed_on"]) if row["completed_on"] is not None else None,
            "completed_on_iso": row["completed_on"].isoformat() if row["completed_on"] is not None else None}


def programme_checkpoint(row):
    """The selected enrolment's recorded reference, dates and learner status."""
    starts, ends = row["starts_on"], row["ends_on"]
    status = row["status"]
    if starts and ends:
        dates = date_range(starts, ends)
    elif starts:
        dates = "From " + short_date(starts)
    elif ends:
        dates = "Until " + short_date(ends)
    else:
        dates = "Not scheduled"
    return {"reference": row["reference"], "dates": dates, "status": COMPLETION_LABELS[status],
            "tone": ENROLMENT_TONES[status]}


def programme_crumbs(programme, source, origin, course_entry=None):
    if source == "orders" and origin:
        return [SECTION_CRUMBS[origin["section"]], (origin["href"].split("#", 1)[0] + f"#order-programme-{programme['programme_id']}", origin["reference"])]
    if source == "products":
        course = learning_href(f"/products/{programme['product_id']}", course_order_params(origin, "from"))
        target = "course-related-programme" if course_entry == "primary" else f"course-programme-{programme['programme_id']}"
        course += f"#{target}"
        label = programme["product_name"]
        if origin:
            return [SECTION_CRUMBS[origin["section"]], (origin["href"], origin["reference"]), (course, label)]
        return [SECTION_CRUMBS["products"], (course, label)]
    if source == "reports":
        anchor = quote("programme-" + programme["reference"], safe="")
        return [(f"/reports#{anchor}", "Reports")]
    return [SECTION_CRUMBS[source]]


def programme_summary(row, today, source, origin=None):
    return {"name": row["name"], "href": programme_href(row["programme_id"], source, origin),
            "dates_text": date_range(row["starts_on"], row["ends_on"]), "state": programme_state(row, today)}


def programme_detail_values(programme, source, origin, role_view=False, selected=None, requested_role=None, course_entry=None):
    values = programme_summary(programme, datetime.datetime.now(UK_TIME).date(), source, origin)
    profile_context = {"programme": programme["programme_id"], **programme_params(source, origin, course_entry),
                       "roster_view": "roles" if role_view else None}
    groups = {status: [] for status in ("in progress", "completed", "withdrawn")}
    roles = {}
    for row in programme["roster"]:
        learner = {
            "name": row["full_name"], "attendance": row["attendance_pct"], "score": row["score"],
            "status": COMPLETION_LABELS[row["status"]], "tone": ENROLMENT_TONES[row["status"]],
            "role": recorded_role(row.get("job_title")),
            "href": person_href(row["person_id"], profile_context), "target": learner_target(row["person_id"]),
            "completion": ({"iso": row["completed_on"].isoformat(), "date_text": short_date(row["completed_on"])}
                           if row["status"] == "completed" and row["completed_on"] is not None else None),
        }
        groups[row["status"]].append(learner)
        role = recorded_role(row.get("job_title"))
        group = roles.setdefault(role, {"name": role, "learners": [], "completed": 0,
                                        "in_progress": 0, "withdrawn": 0, "open": False})
        group["learners"].append(learner)
        group[row["status"].replace(" ", "_")] += 1
        group["open"] |= str(row["person_id"]) == selected
    has_selected_learner = any(group["open"] for group in roles.values())
    for group in roles.values():
        group["key"] = role_key(group["name"])
        if not has_selected_learner:
            group["open"] = group["key"] == requested_role
    return {**values, "reference": programme["reference"],
            "ends_text": short_date(programme["ends_on"]),
            "product_href": learning_href(f"/products/{programme['product_id']}", course_order_params(origin, "from")),
            "product_name": programme["product_name"],
            "roles": sorted(roles.values(), key=lambda role: (-role["in_progress"], role["name"].casefold())),
            "role_view": role_view,
            "status_view_href": programme_href(programme["programme_id"], source, origin, course_entry) + "#roster-heading",
            "role_view_href": programme_roles_href(programme["programme_id"], source, origin, course_entry=course_entry),
            "roster_groups": [{"key": status.replace(" ", "-"),
                               "title": COMPLETION_LABELS[status], "learners": learners}
                              for status, learners in groups.items() if learners]}


def programme_figures(programme, roster, today):
    """Enrolled, Completed (n of n), Average attendance and, for a running programme, Days left; otherwise Average
    score. All four come from the roster the page lists."""
    enrolled = len(roster)
    counts = Counter(row["status"] for row in roster)
    completed, in_progress = counts["completed"], counts["in progress"]
    attendance = rounded_average(row["attendance_pct"] for row in roster)
    score = rounded_average(row["score"] for row in roster)
    dates = handover_dates(programme, today)
    items = [
        figure("Enrolled", number_text(enrolled), "learner" if enrolled == 1 else "learners",
               note=None if enrolled else "No learners enrolled"),
        figure("Completed", number_text(completed), f"of {enrolled:,}",
               meter={"share": share(completed, enrolled), "series": "success",
                      "label": f"{completed:,} of {enrolled:,} learners completed"}),
        figure("Average attendance", MISSING if attendance is None else f"{attendance}%",
               note="Not recorded" if attendance is None else None,
               meter=None if attendance is None else {"share": attendance, "series": "series-attendance",
                                                      "label": f"{attendance}% average attendance"}),
    ]
    if dates:
        items.append(figure("Days left", number_text(dates["remaining_days"])))
    else:
        items.append(figure("Average score", MISSING if score is None else f"{score}%",
                            note="Not recorded" if score is None else "Across recorded scores"))
    return items


def programme_state(programme, today):
    """Running, finished or not started yet, from the programme's dates and today's date."""
    if programme["starts_on"] and programme["starts_on"] > today:
        return {"label": "Starts " + short_date(programme["starts_on"]), "tone": "neutral"}
    if programme["ends_on"] and programme["ends_on"] < today:
        return {"label": "Finished", "tone": "success"}
    return {"label": "Running", "tone": "accent"}


def programme_register(programme):
    """Return exact status counts only when every enrolment is accounted for."""
    enrolled = programme.get("enrolled")
    counts = tuple(programme.get(key) for key in ("completed", "in_progress", "withdrawn"))
    return (counts if isinstance(enrolled, int) and 1 <= enrolled <= 24
            and all(isinstance(count, int) and count >= 0 for count in counts)
            and sum(counts) == enrolled else None)


def latest_completion_values(programme, source):
    latest = programme.get("latest_completion")
    if not latest:
        return None
    completed_on = datetime.date.fromisoformat(latest["completed_on"])
    return {"name": latest["name"], "iso": latest["completed_on"],
            "date_text": short_date(completed_on),
            "href": f"{programme_href(programme['programme_id'], source)}#{learner_target(latest['person_id'])}"}


def handover_dates(programme, today):
    start, end = programme.get("starts_on"), programme.get("ends_on")
    if start is None or end is None or start >= end or not start <= today <= end:
        return None

    def point(day):
        return {"iso": day.isoformat(), "label": short_date(day), "long": long_date(day)}

    total_days = (end - start).days
    return {
        "start": point(start), "end": point(end),
        "remaining_days": (end - today).days,
        "elapsed_days": (today - start).days, "total_days": total_days,
        "elapsed_share": share((today - start).days, total_days),
    }


def role_coverage_values(programme, source):
    counts = ("total", "in_progress", "completed", "withdrawn")
    roles = {}
    for row in programme.get("role_counts") or ():
        name = recorded_role(row["job_title"])
        group = roles.setdefault(name, {"name": name, **dict.fromkeys(counts, 0)})
        for label in counts:
            group[label] += row[label]
    groups = sorted((role for role in roles.values() if role["in_progress"]),
                    key=lambda role: (-role["in_progress"], role["name"].casefold(), role["name"]))
    if groups:
        for group in groups:
            group["href"] = programme_roles_href(programme["programme_id"], source, role=role_key(group["name"]))
        return {"href": programme_roles_href(programme["programme_id"], source), "groups": groups}
    return None


def report_role_counts(programme):
    """Return a small, fully reconciled list of roles with learners in progress."""
    enrolled, in_progress = programme.get("enrolled"), programme.get("in_progress")
    if (not isinstance(enrolled, int) or isinstance(enrolled, bool) or not 0 <= enrolled <= 24
            or not isinstance(in_progress, int) or isinstance(in_progress, bool)
            or not 0 <= in_progress <= enrolled):
        return None
    rows = programme.get("role_counts")
    if rows is None:
        return [] if enrolled == 0 else None
    if not isinstance(rows, list) or len(rows) > 24:
        return None
    roles = {}
    recorded_total = 0
    for row in rows:
        if not isinstance(row, dict):
            return None
        total, progress = row.get("total"), row.get("in_progress")
        if (not isinstance(total, int) or isinstance(total, bool) or total < 0
                or not isinstance(progress, int) or isinstance(progress, bool)
                or not 0 <= progress <= total):
            return None
        job_title = row.get("job_title")
        if job_title is not None and not isinstance(job_title, str):
            return None
        name = recorded_role(job_title)
        roles[name] = roles.get(name, 0) + progress
        recorded_total += total
    if recorded_total != enrolled or sum(roles.values()) != in_progress:
        return None
    return [[name, count] for name, count in sorted(roles.items(), key=lambda item: (item[0].casefold(), item[0]))
            if count]


def programme_end_order(programme):
    """The one order running programmes take on Overview and Reports: ending soonest first, then by name."""
    ends_on = programme["ends_on"] or datetime.date.max
    return ends_on, programme["name"].casefold(), programme["name"], programme["reference"]


def lead_programme(running):
    """The running programme whose roles Overview and Reports both follow up: the first, in programme_end_order, with
    learners in progress. running is already in that order; None when nobody is in progress."""
    return next((programme for programme in running if programme["follow_up_text"]), None)


def programme_page(request: Request, programme_id: str):
    reject_control_ids(programme_id)
    wanted = queries.uuid_text_or_none(programme_id)
    source = programme_source(request.query_params.get("from"))
    course_entry = request.query_params.get("course_entry")

    def read(conn):
        page = queries.read_programme_page(conn, wanted)
        programme = page["programme"]
        origin = None
        if programme and source in ("products", "orders"):
            origin = read_course_order_context(conn, request, programme["product_id"], "order_from")
        return page, origin

    caller, user, ((page, origin), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    programme = page["programme"]
    if programme is None:
        raise NotFound()
    if source == "orders" and not origin:
        source = "reports"
    active_nav = origin["section"] if origin else source
    today = datetime.datetime.now(UK_TIME).date()
    return render_page(request, "pages/programme_detail.html",
                       **signed_in_values(caller, user, page["customer"], active_nav, programme["name"]),
                       crumbs=programme_crumbs(programme, source, origin, course_entry),
                       sync_overdue=overdue_values(stamp), figures=programme_figures(programme, programme["roster"], today),
                       attendance_by_role=attendance_by_role(programme["roster"]),
                       programme=programme_detail_values(programme, source, origin,
                                                         role_view=request.query_params.get("view") == "roles",
                                                         selected=queries.uuid_text_or_none(request.query_params.get("selected")),
                                                         requested_role=request.query_params.get("role"),
                                                         course_entry=course_entry),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]))
