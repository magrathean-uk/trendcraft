# What it is for: proves the programme figures: which programmes the Overview lists, that Overview and Reports follow up the same programme, and that course programme counts are customer-scoped.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a programme could be counted twice, miscounted when empty, or counted from another customer.

import datetime
import re
import uuid

from app.web.routes.programmes import lead_programme
from app.web.routes.overview import overview_figures, overview_programmes
from app.web.routes.reports import reports_values
from tests.conftest import as_ops


def test_overview_programmes_exclude_inactive_and_handle_zero_enrolments(monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)
    programmes = [
        {"name": "Finished", "reference": "PG-DONE", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 11, 25), "enrolled": 1, "completed": 1, "in_progress": 0, "attendance_pct": 100},
        {"name": "Future", "reference": "PG-FUTURE", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 11, 27),
         "ends_on": datetime.date(2026, 12, 1), "enrolled": 1, "completed": 0, "in_progress": 1, "attendance_pct": None},
    ]
    assert overview_programmes(programmes) == []

    programmes.extend([
        {"name": "Zero enrolments", "reference": "PG-ZERO", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 11, 27), "enrolled": 0, "completed": 0, "in_progress": 0, "attendance_pct": None},
        {"name": "Accounting Fundamentals", "reference": "PG-ACCOUNTS", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 1, 1),
         "ends_on": datetime.date(2026, 12, 18), "enrolled": 14, "completed": 7, "in_progress": 7, "withdrawn": 0, "attendance_pct": 83},
        {"name": "Winter cohort", "reference": "PG-WINTER", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 11, 1),
         "ends_on": datetime.date(2027, 1, 3), "enrolled": 10, "completed": 4, "in_progress": 1, "attendance_pct": None},
    ])
    running = overview_programmes(programmes)
    assert [programme["reference"] for programme in running] == ["PG-ZERO", "PG-ACCOUNTS", "PG-WINTER"]
    assert running[0]["completion_text"] == "No learners enrolled"
    assert running[0]["follow_up_text"] is None
    assert running[0]["attendance"] is None
    assert running[0]["register"] is None
    assert running[1]["completion_text"] == "7 of 14"
    assert running[1]["follow_up_text"] == "7 learners in progress"
    assert running[1]["register"] == (7, 7, 0)
    assert reports_values([{**programmes[3], "average_score": None}], 14)["programmes"][0]["register"] == (7, 7, 0)
    assert running[2]["follow_up_text"] == "1 learner in progress"
    assert running[2]["register"] is None


def test_overview_and_reports_follow_up_the_same_programme(monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("app.main.datetime.datetime", FixedDateTime)
    common = {"starts_on": datetime.date(2026, 1, 12), "ends_on": datetime.date(2026, 12, 18), "withdrawn": 0,
              "attendance_pct": 80, "average_score": None}
    programmes = [
        {**common, "name": "Valuation Essentials", "reference": "PG-A", "programme_id": uuid.uuid4(),
         "starts_on": datetime.date(2026, 9, 5), "enrolled": 15, "completed": 12, "in_progress": 3},
        {**common, "name": "Accounting Fundamentals", "reference": "PG-B", "programme_id": uuid.uuid4(),
         "enrolled": 14, "completed": 7, "in_progress": 7},
        {**common, "name": "Nobody in progress", "reference": "PG-C", "programme_id": uuid.uuid4(),
         "ends_on": datetime.date(2026, 12, 1), "enrolled": 2, "completed": 2, "in_progress": 0},
    ]
    # One order on both pages: ending soonest first, then by name, whatever order the programmes were read in.
    expected = ["Nobody in progress", "Accounting Fundamentals", "Valuation Essentials"]
    running = overview_programmes(programmes)
    assert [programme["name"] for programme in running] == expected
    report = reports_values(programmes, 31)
    assert [programme["name"] for programme in report["programmes"]] == expected
    assert lead_programme(running)["name"] == report["primary_report"]["name"] == "Accounting Fundamentals"

    # The figures count across every running programme, so they never repeat one programme's section.
    figures = {figure["label"]: figure for figure in overview_figures(running, 84)}
    assert (figures["In progress"]["value"], figures["In progress"]["unit"]) == ("10", "learners")
    assert (figures["Completed"]["value"], figures["Completed"]["unit"]) == ("21", "of 31")
    assert figures["Average attendance"]["value"] == "84%"
    assert figures["Days left"]["value"] == str(running[0]["handover"]["remaining_days"])
    assert all(not figure.get("note") for figure in overview_figures([], None)[:2])


def test_course_programme_counts_include_empty_programmes_and_are_customer_scoped(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        products = owner_conn.execute(
            """SELECT customer_id, product_id FROM products
               WHERE customer_id IN (%s, %s) ORDER BY customer_id, product_id""",
            [customers["A"], customers["B"]]).fetchall()
        product_a = next(row["product_id"] for row in products if row["customer_id"] == customers["A"])
        product_b = next(row["product_id"] for row in products if row["customer_id"] == customers["B"])
        empty = owner_conn.execute(
            """INSERT INTO programmes (customer_id, product_id, reference, name, starts_on, ends_on)
               VALUES (%s, %s, 'PG-EMPTY-TEST', 'Empty programme', '2026-01-01', '2026-12-31')
               RETURNING programme_id""", [customers["A"], product_a]).fetchone()["programme_id"]
    try:
        response = client.get(f"/products/{product_a}", headers=callers["A"])
        assert response.status_code == 200
        row = re.search(rf'<a\b[^>]*id="course-programme-{empty}"[^>]*>(.*?)</a>', response.text, re.S)
        assert row and "No learners enrolled" in row[1]
        assert "in progress" not in row[1]
        assert "withdrawn" not in row[1]
        # The side column names the provider's contact with the same section as Overview and Orders.
        assert '<h2 class="sheet-title" id="course-contact-title">Point of contact</h2>' in response.text
        assert "A question about this course?" not in response.text
        orders = client.get("/orders", headers=callers["A"]).text
        contact_section = re.compile(r'<a(?: id="[^"]+")? class="sheet-list-link sheet-contact press[^"]*" href="/contact">(.*?)</p>', re.S)
        assert contact_section.search(response.text)[1] == contact_section.search(orders)[1]
        assert client.get(f"/products/{product_a}", headers=callers["B"]).status_code == 404
        assert client.get(f"/products/{product_b}", headers=callers["A"]).status_code == 404
        other = client.get(f"/products/{product_b}", headers=callers["B"])
        assert other.status_code == 200
        assert "Empty programme" not in other.text
        with as_ops(owner_conn):
            no_programmes = next(
                row["product_id"] for row in products
                if row["customer_id"] == customers["B"] and owner_conn.execute(
                    "SELECT 1 FROM programmes WHERE product_id = %s", [row["product_id"]]).fetchone() is None
            )
        empty_course = client.get(f"/products/{no_programmes}", headers=callers["B"])
        assert empty_course.status_code == 200
        assert "No programmes use this course." in empty_course.text
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("DELETE FROM programmes WHERE programme_id = %s", [empty])
