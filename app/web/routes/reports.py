# What it is for: the Reports page: completions, attendance and role coverage across programmes, with the check list of learners.
# What uses it: the route table in app/main.py and the report tests.
# What would break without it: the Reports page would be missing and no one could see completion across programmes.

import datetime
from collections import Counter

from fastapi import Request

from app import queries
from app.dates import MISSING
from app.web.charts import month_start, training_values, with_course_months
from app.web.formatting import UK_TIME, figure, number_text, overdue_values, plural, share, updated_values
from app.web.gate import read_consistent_learning, run_customer_request
from app.web.links import person_href
from app.web.render import render_page, signed_in_values
from app.web.routes.programmes import (
    handover_dates,
    latest_completion_values,
    lead_programme,
    programme_end_order,
    programme_register,
    programme_summary,
    recorded_role,
    report_role_counts,
    role_coverage_values,
)


def reports_values(programmes, learners):
    """Everything Reports shows: totals, the two charts (already measured, in percent) and the programme rows."""
    today = datetime.datetime.now(UK_TIME).date()
    rows = []
    for index, g in enumerate(programmes):
        enrolled = g["enrolled"] or 0
        completed, in_progress, withdrawn = (g.get(key) or 0 for key in ("completed", "in_progress", "withdrawn"))
        product_id = str(g.get("product_id"))
        summary_row = programme_summary(g, today, "reports")
        rows.append({
            **summary_row, "reference": g["reference"], "programme_id": g["programme_id"],
            "enrolled": number_text(enrolled), "completed": number_text(g.get("completed")),
            "learners_text": plural(enrolled, "learner", "learners"),
            "attendance": None if g["attendance_pct"] is None else int(g["attendance_pct"]),
            "score": None if g["average_score"] is None else int(g["average_score"]),
            "completed_share": share(completed, enrolled), "in_progress_share": share(in_progress, enrolled),
            "withdrawn_share": share(withdrawn, enrolled),
            "completion_text": f"{completed:,} of {enrolled:,}",
            "in_progress": number_text(g.get("in_progress")), "withdrawn": number_text(g.get("withdrawn")),
            "follow_up_text": f"{plural(in_progress, 'learner', 'learners')} in progress" if in_progress else None,
            "register": programme_register(g),
            "report_role_counts": report_role_counts(g),
            "role_coverage": role_coverage_values(g, "reports") if summary_row["state"]["label"] == "Running" else None,
            "latest_completion": latest_completion_values(g, "reports"),
            "handover": handover_dates(g, today),
            "starts_iso": g["starts_on"].isoformat() if g["starts_on"] else "",
            "ends_iso": g["ends_on"].isoformat() if g["ends_on"] else "",
            "index": index,
            "order": programme_end_order(g),
        })
    # Running programmes lead, in the order Overview uses; the others keep the order they were read in.
    rows.sort(key=lambda row: (0, row["order"]) if row["state"]["label"] == "Running" else (1, (row["index"],)))
    enrolled = sum(g["enrolled"] or 0 for g in programmes)
    completed = sum(g.get("completed") or 0 for g in programmes)
    totals = [{"label": "Programmes", "value": number_text(len(programmes)), "unit": ""},
              {"label": "Enrolments", "value": number_text(enrolled), "unit": ""},
              {"label": "Completion", "value": number_text(round(100 * completed / enrolled)) if enrolled else MISSING,
               "unit": "%" if enrolled else ""}]
    completion_detail = (f"{completed:,} of {plural(enrolled, 'enrolment', 'enrolments')} completed"
                         if enrolled else "No enrolments")
    primary = lead_programme([row for row in rows if row["state"]["label"] == "Running"])
    states = Counter(row["state"]["label"] if row["state"]["label"] in ("Running", "Finished") else "Upcoming"
                     for row in rows)
    summary = [f"{states[label]:,} {label.lower()}" for label in ("Running", "Upcoming", "Finished") if states[label]]
    return {"programmes": rows, "primary_report": primary, "totals": totals, "completion_detail": completion_detail, "scale": [100, 75, 50, 25, 0],
            "summary": summary or None}


def reports_page(request: Request):
    today = datetime.datetime.now(UK_TIME).date()
    period = month_start(today, -11), today

    def read(conn):
        page = with_course_months(conn, queries.read_reports_page(conn, period))
        values = reports_values(page["programmes"], page["learners"])
        primary = values["primary_report"]
        # The existing register limit bounds this preview and keeps large rosters on their own page.
        if primary and primary["register"]:
            programme = queries.read_programme(conn, primary["programme_id"])
            if programme:
                groups = {}
                for row in programme["roster"]:
                    if row["status"] != "in progress":
                        continue
                    name = recorded_role(row.get("job_title"))
                    group = groups.setdefault(name, {"name": name, "learners": []})
                    group["learners"].append({
                        "name": row["full_name"], "attendance": row["attendance_pct"],
                        "id": str(row["person_id"]),
                        "href": person_href(row["person_id"], {"programme": programme["programme_id"], "roster_view": "roles"}),
                    })
                if sum(len(group["learners"]) for group in groups.values()) == primary["register"][1]:
                    primary["worklist"] = sorted(groups.values(), key=lambda group: (-len(group["learners"]), group["name"].casefold(), group["name"]))
        return page, values

    caller, user, ((page, values), stamp) = run_customer_request(
        request, lambda conn: read_consistent_learning(conn, read))
    return render_page(request, "pages/reports.html",
                       training=training_values(page, today),
                       **signed_in_values(caller, user, page["customer"], "reports", "Reports"),
                       learning_sync=updated_values(stamp["synced_at"], stamp["age_seconds"]),
                       sync_overdue=overdue_values(stamp), figures=reports_figures(values["totals"], page["learners"], values["completion_detail"]),
                       **values)


def reports_figures(totals, learners, completion_detail):
    """Programmes, Enrolments, Completion (with its meter) and Learners, from the totals Reports already shows."""
    by_label = {total["label"]: total for total in totals}
    completion = by_label["Completion"]
    share_value = int(completion["value"]) if completion["unit"] == "%" else None
    return [
        figure("Programmes", by_label["Programmes"]["value"]),
        figure("Enrolments", by_label["Enrolments"]["value"], note="Across programmes"),
        figure("Completion", completion["value"] + completion["unit"],
               meter={"share": share_value, "series": "success", "label": completion_detail}
               if share_value is not None else None, note=None if share_value is not None else "No enrolments"),
        figure("Learners", number_text(learners), note="Enrolled at least once"),
    ]
