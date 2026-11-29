# What it is for: proves the Reports pages: scoped completion and attendance, the sync status and its retries, the programme check and the rosters by role.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a report could show another customer's completion, a stale sync could pass for fresh, or a read that raced a sync could be served half-updated.

import datetime
import re

import pytest

from app import cli, data, db
from app.dates import short_date
from app.web import charts, formatting, render
from app.web.routes import reports as reports_module
from tests.conftest import as_ops, connect, patch_render_page
from tests.web.conftest import first_id


def test_reports_omit_course_photography(client, callers):
    page = client.get("/reports", headers=callers["A"])
    assert page.status_code == 200
    assert "<img" not in page.text
    assert "Accounting Fundamentals 2026" in page.text


def test_reports_count_only_the_customers_enrolled_learners(member_of, customers, owner_conn):
    for letter in ("A", "B"):
        tenant_id, object_id, _ = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            shown = data.read_reports_page(conn)["learners"]
        with as_ops(owner_conn):
            own = owner_conn.execute(
                "SELECT count(DISTINCT person_id) AS n FROM enrolments WHERE customer_id = %s",
                [customers[letter]]).fetchone()["n"]
        assert own > 0
        assert shown == own


def test_selected_learner_context_uses_the_scoped_reports_attendance(member_of, customers):
    for letter in ("A", "B"):
        tenant_id, object_id, _ = member_of(customers[letter])
        with db.customer_request(tenant_id, object_id) as (conn, _user):
            reports = {
                row["programme_id"]: row["attendance_pct"]
                for row in data.read_programme_reports(conn)
            }
            learner = conn.execute(
                "SELECT person_id FROM enrolments WHERE attendance_pct IS NOT NULL ORDER BY person_id LIMIT 1"
            ).fetchone()
            enrolments = data.read_person(conn, learner["person_id"])["enrolments"]
            assert enrolments
            for enrolment in enrolments:
                assert enrolment["programme_attendance_pct"] == reports[enrolment["programme_id"]]


def test_learning_sync_and_status_context(client, callers, customers, owner_conn, monkeypatch):
    import app.main as main

    with as_ops(owner_conn):
        rows = owner_conn.execute(
            """SELECT e.person_id, e.programme_id, e.status, e.completed_on
               FROM enrolments e WHERE e.customer_id = %s
               ORDER BY e.status, e.person_id""", [customers["A"]]).fetchall()
    in_progress = next(row for row in rows if row["status"] == "in progress")
    completed = next(row for row in rows if row["status"] == "completed")
    contexts = []
    original_render = render.render_page
    original_stamp = data.read_sync_stamp
    stamp_reads = []

    def capture_render(request, template, **values):
        contexts.append(values)
        return original_render(request, template, **values)

    def capture_stamp(conn):
        stamp_reads.append(True)
        return original_stamp(conn)

    patch_render_page(monkeypatch, capture_render)
    monkeypatch.setattr(data, "read_sync_stamp", capture_stamp)
    headers = callers["A"]
    assert client.get("/reports", headers=headers).status_code == 200
    assert set(contexts[-1]["learning_sync"]) == {"iso", "time_text", "age_text"}
    assert client.get(f"/programmes/{completed['programme_id']}", headers=headers).status_code == 200
    context = contexts[-1]
    assert context["learning_sync"]
    learners = [learner for group in context["programme"]["roster_groups"] for learner in group["learners"]]
    learner = next(row for row in learners if row["target"] == f"learner-{completed['person_id']}")
    expected = completed["completed_on"]
    assert learner["completion"] == ({"iso": expected.isoformat(), "date_text": short_date(expected)} if expected else None)
    person = f"/people/{in_progress['person_id']}"
    programme = in_progress["programme_id"]
    assert client.get(f"{person}?programme={programme}&from=overview", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"]
    assert contexts[-1]["learner_status_href"] == f"{person}?programme={programme}&from=overview"
    count = len(stamp_reads)
    assert client.get(person, headers=headers).status_code == 200
    assert len(stamp_reads) == count
    assert contexts[-1]["learning_sync"] is None and contexts[-1]["learner_status_href"] is None
    foreign = first_id("programmes", "programme_id", customers["B"])
    assert client.get(f"{person}?programme={foreign}", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"] is None and contexts[-1]["learner_status_href"] is None
    assert client.get(f"/people/{completed['person_id']}?programme={completed['programme_id']}", headers=headers).status_code == 200
    assert contexts[-1]["learning_sync"] and contexts[-1]["learner_status_href"] is None


def test_learning_read_retries_when_sync_commits_mid_request(client, callers, urls, monkeypatch):
    import app.main as main
    from app import sync

    person = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    programme = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    original_read = data.read_programme
    original_render = render.render_page
    contexts = []
    applied = []

    def sync_before_roster(conn, programme_id):
        if not applied:
            with connect(urls["owner"]) as owner, as_ops(owner):
                owner.execute("UPDATE sync_status SET upstream_snapshot = 2")
                result = sync.reconcile(owner)
                assert result["snapshot"] == 2
            applied.append(True)
        return original_read(conn, programme_id)

    def capture_render(request, template, **values):
        contexts.append(values)
        return original_render(request, template, **values)

    monkeypatch.setattr(data, "read_programme", sync_before_roster)
    patch_render_page(monkeypatch, capture_render)
    try:
        response = client.get(f"/people/{person}?programme={programme}", headers=callers["A"])
        assert response.status_code == 200 and applied
        with connect(urls["owner"]) as owner, as_ops(owner):
            stamp = owner.execute("SELECT applied_snapshot, synced_at FROM sync_status").fetchone()
        assert stamp["applied_snapshot"] == 2
        context = contexts[-1]
        selected = next(row for row in context["person"]["enrolments"] if row["selected"])
        assert selected["status"] == "Completed"
        assert context["review"] is None and context["learner_status_href"] is None
        assert context["learning_sync"]["iso"] == stamp["synced_at"].isoformat(timespec="seconds")
        assert response.headers["cache-control"] == "private, no-store"
    finally:
        cli.reset(urls["owner"])


@pytest.mark.parametrize("path", ["/reports", "/"])
def test_learning_read_returns_no_store_503_after_three_changing_generations(client, callers, monkeypatch, path):
    original = data.read_sync_stamp
    reads = []

    def changing_stamp(conn):
        stamp = original(conn)
        reads.append(True)
        return {**stamp, "applied_snapshot": len(reads)}

    monkeypatch.setattr(data, "read_sync_stamp", changing_stamp)
    response = client.get(path, headers=callers["A"])
    assert len(reads) == 6
    assert response.status_code == 503
    assert response.headers["cache-control"] == "private, no-store"
    assert "Page unavailable" in response.text


def test_page_head_has_no_sync_stamp_and_an_overdue_sync_is_one_plain_line(client, callers, monkeypatch):
    import app.main as main
    fresh = client.get("/orders", headers=callers["A"]).text
    assert "head-stamp" not in fresh and "Records may be out of date" not in fresh and "Connected" not in fresh
    original = data.read_sync_stamp
    monkeypatch.setattr(data, "read_sync_stamp",
                        lambda conn: {**original(conn), "age_seconds": formatting.SYNC_OVERDUE_SECONDS + 60})
    stale = client.get("/orders", headers=callers["A"]).text
    assert stale.count("Records may be out of date.") == 1
    assert stale.index('class="sync-overdue') > stale.index("</header>"), "the overdue line is in the page head"


def test_reports_latest_completion_is_scoped_and_uses_recorded_dates(client, callers, customers, owner_conn, urls, monkeypatch):
    import app.main as main

    with as_ops(owner_conn):
        programmes = owner_conn.execute(
            """SELECT programme_id FROM enrolments WHERE customer_id = %s
               GROUP BY programme_id HAVING count(*) FILTER (WHERE status = 'completed') >= 2
               ORDER BY programme_id LIMIT 2""", [customers["A"]]).fetchall()
        assert len(programmes) == 2
        target, no_dates = (row["programme_id"] for row in programmes)
        today = datetime.datetime.now(formatting.UK_TIME).date()
        owner_conn.execute("UPDATE programmes SET starts_on = %s, ends_on = %s WHERE customer_id = %s AND programme_id IN (%s, %s)",
                           [today, today, customers["A"], target, no_dates])
        tied = owner_conn.execute(
            """SELECT person_id FROM enrolments WHERE customer_id = %s AND programme_id = %s
               AND status = 'completed' ORDER BY person_id LIMIT 2""", [customers["A"], target]).fetchall()
        owner_conn.execute("UPDATE enrolments SET completed_on = NULL WHERE customer_id = %s AND programme_id IN (%s, %s)",
                           [customers["A"], target, no_dates])
        owner_conn.execute("UPDATE enrolments SET completed_on = '2030-01-02' WHERE customer_id = %s AND programme_id = %s AND person_id = ANY(%s)",
                           [customers["A"], target, [row["person_id"] for row in tied]])
        owner_conn.execute("UPDATE enrolments SET completed_on = '2031-01-01' WHERE customer_id = %s AND programme_id = %s AND status = 'in progress'",
                           [customers["A"], target])
        expected_name = owner_conn.execute("SELECT full_name FROM people WHERE customer_id = %s AND person_id = %s",
                                           [customers["A"], tied[0]["person_id"]]).fetchone()["full_name"]
        expected_b = owner_conn.execute(
            """SELECT DISTINCT ON (e.programme_id) e.programme_id, e.person_id, e.completed_on, p.full_name
               FROM enrolments e JOIN people p USING (customer_id, person_id)
               WHERE e.customer_id = %s AND e.status = 'completed' AND e.completed_on IS NOT NULL
               ORDER BY e.programme_id, e.completed_on DESC, e.person_id""", [customers["B"]]).fetchall()
    contexts = []
    original_render = render.render_page

    def capture(request, template, **values):
        contexts.append(values)
        return original_render(request, template, **values)

    patch_render_page(monkeypatch, capture)
    try:
        assert client.get("/reports", headers=callers["A"]).status_code == 200
        programmes_a = {row["href"]: row for row in contexts[-1]["programmes"]}
        latest = programmes_a[f"/programmes/{target}"]["latest_completion"]
        assert latest == {"name": expected_name, "iso": "2030-01-02", "date_text": short_date(datetime.date(2030, 1, 2)),
                          "href": f"/programmes/{target}#learner-{tied[0]['person_id']}"}
        assert programmes_a[f"/programmes/{no_dates}"]["latest_completion"] is None
        assert client.get("/", headers=callers["A"]).status_code == 200
        overview_a = {row["href"]: row for row in contexts[-1]["running_programmes"]}
        assert overview_a[f"/programmes/{target}?from=overview"]["latest_completion"] == {
            **latest, "href": f"/programmes/{target}?from=overview#learner-{tied[0]['person_id']}"}
        assert overview_a[f"/programmes/{no_dates}?from=overview"]["latest_completion"] is None
        assert client.get("/", headers=callers["B"]).status_code == 200
        assert f"/programmes/{target}?from=overview" not in {row["href"] for row in contexts[-1]["running_programmes"]}
        assert client.get("/reports", headers=callers["B"]).status_code == 200
        programmes_b = {row["href"]: row for row in contexts[-1]["programmes"]}
        assert f"/programmes/{target}" not in programmes_b
        assert expected_b
        for row in expected_b:
            latest_b = programmes_b[f"/programmes/{row['programme_id']}"]["latest_completion"]
            assert latest_b == {"name": row["full_name"], "iso": row["completed_on"].isoformat(),
                                "date_text": short_date(row["completed_on"]),
                                "href": f"/programmes/{row['programme_id']}#learner-{row['person_id']}"}
    finally:
        cli.reset(urls["owner"])


def frozen_at(monkeypatch, day):
    """Makes the app's clock read noon on this day."""
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(day.year, day.month, day.day, 12, tzinfo=tz)

    monkeypatch.setattr("datetime.datetime", FixedDateTime)


def refresh_target(html, path):
    """What Reports' "Check for updates" finds for one programme in a fresh copy of the page: the one element whose
    data-report-programme is the path, as (opening tag, the element's markup)."""
    tags = [m for m in re.finditer(r'<(li|section)\b[^>]*\bdata-report-programme="([^"]+)"[^>]*>', html) if m[2] == path]
    assert len(tags) == 1, f"{len(tags)} elements carry data-report-programme for {path}"
    end = html.index(f"</{tags[0][1]}>", tags[0].end())
    return tags[0][0], html[tags[0].start():end]


def test_reports_can_check_a_programme_that_has_just_finished(client, callers, customers, owner_conn, monkeypatch):
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT g.programme_id, g.ends_on FROM programmes g JOIN enrolments e USING (programme_id, customer_id)
               WHERE g.customer_id = %s AND e.status = 'in progress' AND g.ends_on IS NOT NULL
                 AND EXISTS (SELECT 1 FROM enrolments d WHERE d.programme_id = g.programme_id
                             AND d.status = 'completed' AND d.completed_on IS NOT NULL)
               ORDER BY g.ends_on DESC LIMIT 1""", [customers["A"]]).fetchone()
    path = f"/programmes/{programme['programme_id']}"
    opened = {}
    for day, state in ((programme["ends_on"], "running"), (programme["ends_on"] + datetime.timedelta(days=1), "finished")):
        frozen_at(monkeypatch, day)
        page = client.get("/reports", headers=callers["A"])
        assert page.status_code == 200
        tag, markup = refresh_target(page.text, path)
        counts = {name: re.search(rf'data-report-{name}="(\d+)"', tag) for name in ("completed", "enrolled", "in-progress")}
        assert counts["completed"] and counts["enrolled"], f"{state}: no counts for the update check"
        latest = re.search(r'class="[^"]*report-latest-link[^"]*"[^>]*\bhref="([^"]+)"[^>]*><span>[^<]+</span>, <time datetime="(\d{4}-\d{2}-\d{2})">', markup)
        assert latest, f"{state}: no latest completion for the update check"
        found = {name: m[1] for name, m in counts.items() if m} | {"latest": latest[1].split("#")[0]}
        if state == "running":
            assert tag.startswith("<section") and "report-programme" in tag
            opened = found
        else:
            assert tag.startswith("<li") and 'class="register register-finished"' in page.text
            assert found == opened, "the finished row gives the update check other figures than the running section"
            assert latest[1].startswith(path + "#learner-")
            finished = page.text[page.text.index('class="register register-finished"'):]
            ranges = re.findall(r'class="sheet-row-sub tabular date-range">([^<]*)<', finished)
            assert ranges, "the finished register shows each programme's dates"
            # Only the gaps around "to" may break; the words of each date are joined by non-breaking spaces.
            assert all(re.fullmatch(r"\d{1,2}\u00a0[A-Z][a-z]{2}\u00a0\d{4} to \d{1,2}\u00a0[A-Z][a-z]{2}\u00a0\d{4}", text)
                       for text in ranges), ranges


def test_reports_always_has_the_attendance_section(client, callers, monkeypatch):
    import app.main as main

    for letter in ("A", "B"):
        assert 'id="attendance"' in client.get("/reports", headers=callers[letter]).text
    real = charts.training_values

    def no_monthly_attendance(page, today):
        return {**real(page, today), "attendance": None}

    monkeypatch.setattr(reports_module, "training_values", no_monthly_attendance)
    reports = client.get("/reports", headers=callers["A"]).text
    section = reports.split('id="attendance"', 1)[1].split("</section>", 1)[0]
    assert 'class="sheet-empty empty-text"' in section and "No dated completions" in section


def test_roster_by_role_shows_each_learners_status_or_completion_date(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT programme_id, customer_id FROM enrolments WHERE customer_id = ANY(%s)
               GROUP BY programme_id, customer_id HAVING count(DISTINCT status) = 3
               ORDER BY programme_id LIMIT 1""", [[customers["A"], customers["B"]]]).fetchone()
    letter = "A" if programme["customer_id"] == customers["A"] else "B"
    with as_ops(owner_conn):
        enrolment = owner_conn.execute(
            """SELECT enrolment_id, completed_on FROM enrolments
               WHERE programme_id = %s AND status = 'completed' AND completed_on IS NOT NULL LIMIT 1""",
            [programme["programme_id"]]).fetchone()
        # One completed learner without a recorded date: the word, not a blank cell.
        owner_conn.execute("UPDATE enrolments SET completed_on = NULL WHERE enrolment_id = %s", [enrolment["enrolment_id"]])
    try:
        path = f"/programmes/{programme['programme_id']}"
        by_role = client.get(path + "?view=roles", headers=callers[letter]).text
        cells = re.findall(r'<span class="roster-completed tabular">(.*?)</span>\s*<span class="roster-attendance', by_role, re.S)
        assert cells and len(cells) == by_role.count("learning-roster-row press")
        assert all("<time datetime=" in cell or re.search(r'<span class="status status-\w+">[A-Z]', cell) for cell in cells)
        words = {re.search(r'<span class="status status-(\w+)">([^<]+)</span>', c).groups() for c in cells if "<time" not in c}
        assert words == {("accent", "In progress"), ("neutral", "Withdrawn"), ("success", "Completed")}
        assert any("<time datetime=" in cell for cell in cells), "a recorded date is kept"
        assert "<span>Status</span>" in by_role
        # By status the group row says it, so the column keeps only the date.
        by_status = client.get(path, headers=callers[letter]).text
        assert 'class="status status-' not in "".join(re.findall(r'<span class="roster-completed tabular">.*?</span>\s*<span class="roster-attendance', by_status, re.S))
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE enrolments SET completed_on = %s WHERE enrolment_id = %s",
                               [enrolment["completed_on"], enrolment["enrolment_id"]])
