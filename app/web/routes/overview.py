# What it is for: the Overview page a person lands on: the four figures, the programmes running, recent orders and the training charts.
# What uses it: the route table in app/main.py and the programme and report tests.
# What would break without it: the home page would be missing, and a signed-in person would have nowhere to land.

import datetime
import os

from fastapi import Request

from app import identity, owner_auth, queries
from app.dates import MISSING
from app.web.formatting import UK_TIME, date_range, overdue_values, plural, share
from app.web.gate import read_consistent_learning, run_customer_request
from app.web.links import programme_href
from app.web.render import contact_override, contact_values, render_page, signed_in_values
from app.web.routes.orders import order_row
from app.web.routes.programmes import (
    handover_dates,
    latest_completion_values,
    lead_programme,
    programme_end_order,
    programme_register,
    programme_state,
    role_coverage_values,
)

def overview_programmes(programmes):
    """Running customer programmes, in programme_end_order, with their learner progress."""
    today = datetime.datetime.now(UK_TIME).date()
    rows = []
    for programme in programmes:
        if programme_state(programme, today)["label"] != "Running":
            continue
        register, handover = programme_register(programme), handover_dates(programme, today)
        enrolled = programme["enrolled"] or 0
        completed = programme["completed"] or 0
        in_progress = programme["in_progress"] or 0
        rows.append((programme_end_order(programme), {
            "name": programme["name"],
            "programme_id": programme["programme_id"],
            "reference": programme["reference"],
            "href": programme_href(programme["programme_id"], "overview"),
            "completion_text": f"{completed:,} of {enrolled:,}" if enrolled else "No learners enrolled",
            "follow_up_text": f"{plural(in_progress, 'learner', 'learners')} in progress" if in_progress else None,
            "in_progress": in_progress,
            "completed": completed,
            "withdrawn": programme.get("withdrawn") or 0,
            "enrolled": enrolled,
            "register": register,
            "role_coverage": role_coverage_values(programme, "overview"),
            "latest_completion": latest_completion_values(programme, "overview"),
            "handover": handover,
            "dates_text": date_range(programme["starts_on"], programme["ends_on"]),
            "attendance": None if programme["attendance_pct"] is None else int(programme["attendance_pct"]),
            "score": None if programme.get("average_score") is None else int(programme["average_score"]),
        }))
    rows.sort(key=lambda row: row[0])
    return [row[1] for row in rows]


def overview_meta(running):
    """"2 programmes running" under the Overview title: the scope of the four figures, which count across them."""
    if not running:
        return "No programmes running"
    return f"{plural(len(running), 'programme', 'programmes')} running"


def overview_figures(running, attendance):
    """The four Overview figures, each across every running programme; each programme's own figures are in its section.
    attendance is the average recorded attendance over those programmes' enrolments, or None."""
    in_progress = sum(programme["in_progress"] for programme in running)
    completed = sum(programme["completed"] for programme in running)
    enrolled = sum(programme["enrolled"] for programme in running)
    remaining = [programme["handover"]["remaining_days"] for programme in running if programme["handover"]]
    return [
        {"label": "In progress", "value": f"{in_progress:,}", "unit": "learner" if in_progress == 1 else "learners"},
        {"label": "Completed", "value": f"{completed:,}", "unit": f"of {enrolled:,}",
         "meter": {"share": share(completed, enrolled), "series": "success",
                   "label": f"{completed:,} of {enrolled:,} learners completed"}},
        {"label": "Average attendance", "value": MISSING if attendance is None else f"{attendance}%",
         **({"note": "Not recorded"} if attendance is None else
            {"meter": {"share": attendance, "series": "series-attendance",
                       "label": f"{attendance}% average attendance"}})},
        {"label": "Days left", "value": f"{min(remaining):,}" if remaining else MISSING,
         "note": "Until the next programme ends" if remaining else None},
    ]


def overview_page(request: Request):
    # The root is also the public front door. A present header still goes through the usual sign-in gate.
    if (identity.PRINCIPAL_HEADER not in request.headers and not identity.shim_is_enabled()
            and owner_auth.session_identity(request.cookies) is None):
        return render_page(request, "landing.html", page_title="Sign in")
    def read(conn):
        page = queries.read_overview_page(conn)
        page["running"] = overview_programmes(page["programmes"])
        page["attendance"] = queries.read_average_attendance(conn, [row["programme_id"] for row in page["running"]])
        return page

    caller, user, (page, stamp) = run_customer_request(request, lambda conn: read_consistent_learning(conn, read))
    next_session = os.environ.get("PORTAL_NEXT_SESSION", "").strip()
    running = page["running"]
    return render_page(
        request, "overview.html", **signed_in_values(caller, user, page["customer"], "overview", "Overview"),
        sync_overdue=overdue_values(stamp),
        figures=overview_figures(running, page["attendance"]), head_meta=overview_meta(running),
        recent_orders=[order_row(o) for o in page["recent_orders"]],
        running_programmes=running, lead=lead_programme(running),
        contact=contact_values(contact_override() or page["contact"]),
        next_session={"title": next_session} if next_session else None)
