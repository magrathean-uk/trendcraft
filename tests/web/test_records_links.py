# What it is for: proves the links between records keep their context: the way back from an order, a learner, a course or a help page leads to the page and the row the person came from.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a Back link could land on the wrong page or row, or carry another customer's address, and every other test would still pass.

import datetime
import re
from html import escape, unescape
from urllib.parse import quote, urlencode

import pytest

from app import queries
from app.dates import short_date
from tests.conftest import as_ops
from tests.web.conftest import first_id


@pytest.mark.parametrize(
    ("query", "back_href", "back_label", "active_href"),
    [
        ("", "/orders", "Orders", "/orders"),
        ("?from=overview", "/", "Overview", "/"),
        ("?from=unknown", "/orders", "Orders", "/orders"),
    ],
    ids=("orders-list", "overview", "unknown-source"),
)
def test_order_detail_back_destination_matches_exact_overview_context(
        query, back_href, back_label, active_href, client, callers):
    overview = client.get("/", headers=callers["A"])
    assert overview.status_code == 200
    overview_hrefs = re.findall(r'href="(/orders/[^\"]+\?from=overview)"', overview.text)
    assert overview_hrefs, "Overview order links must carry their return context"
    order_href, separator, _context = overview_hrefs[0].partition("?")
    assert separator

    orders = client.get("/orders", headers=callers["A"])
    assert orders.status_code == 200
    order_target = "order-" + order_href.rsplit("/", 1)[-1]
    assert f'href="{order_href}?from=overview" id="{order_target}"' in overview.text
    assert f'href="{order_href}" id="{order_target}"' in orders.text
    assert f'href="{order_href}?from=overview"' not in orders.text

    detail = client.get(order_href + query, headers=callers["A"])
    assert detail.status_code == 200
    back_link = detail.text.split('<a class="back-link press"', 1)[1].split("</a>", 1)[0]
    expected_back = f"{back_href}#{order_target}"
    assert f'href="{expected_back}"' in back_link
    assert f"<span>{back_label}</span>" in back_link
    for nav_class in ("nav-item", "tab"):
        for href in ("/", "/orders"):
            marker = f'class="{nav_class} press" href="{href}" aria-current="page"'
            assert (marker in detail.text) == (href == active_href)


def test_who_am_i_lights_the_allowed_source_and_no_tab_otherwise(client, callers):
    cases = [("", None), ("?from=overview", "/"), ("?from=orders", "/orders"), ("?from=products", "/products"),
             ("?from=people", "/people"), ("?from=reports", "/reports"), ("?from=admin", None), ("?from=unknown", None)]
    nav_hrefs = ("/", "/orders", "/products", "/people", "/reports")
    for query, active_href in cases:
        reply = client.get("/me" + query, headers=callers["A"])
        assert reply.status_code == 200
        # My account is reached from the account menu; the tab it came from stays lit, and the help links carry it.
        # Reached any other way, it belongs to no section, so no tab is lit and the help links carry none.
        if active_href is None:
            assert '/privacy?from=account"' in reply.text
        else:
            section = active_href.strip("/") or "overview"
            assert f'/privacy?from=account&amp;section={section}"' in reply.text
        for nav_class in ("nav-item", "tab"):
            for href in nav_hrefs:
                marker = f'class="{nav_class} press" href="{href}" aria-current="page"'
                assert (marker in reply.text) == (href == active_href)


def test_review_navigation_stays_in_the_in_progress_roster(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        roster = owner_conn.execute(
            """SELECT e.programme_id, p.person_id FROM programmes g
               JOIN enrolments e USING (customer_id, programme_id)
               JOIN people p USING (customer_id, person_id)
               WHERE g.customer_id = %s AND g.reference = 'PG-VNMAQR' AND e.status = 'in progress'
               ORDER BY p.full_name, p.reference""", [customers["A"]]).fetchall()
    assert len(roster) == 7
    programme = roster[0]["programme_id"]
    headers = callers["A"]
    context = f"?programme={programme}&from=overview"

    for index, neighbour in ((0, 1), (len(roster) - 1, len(roster) - 2)):
        person = roster[index]["person_id"]
        response = client.get(f"/people/{person}{context}", headers=headers)
        assert response.status_code == 200
        review = response.text.split('class="learning-review-sequence"', 1)[1].split("</nav>", 1)[0]
        assert f"{index + 1} of {len(roster)}" in review
        assert re.findall(r'href="([^"]+)"', review) == [
            escape(f"/people/{roster[neighbour]['person_id']}{context}"),
            f"/programmes/{programme}?from=overview#learner-{person}",
        ]

    directory = client.get(f"/people/{roster[0]['person_id']}", headers=headers)
    assert 'class="learning-review-sequence"' not in directory.text


@pytest.mark.parametrize("source", ["people", "unknown", "admin", None])
def test_public_help_keeps_only_known_customer_tabs_as_return_destinations(client, source):
    query = f"?from={source}" if source else ""
    for path in ("/privacy", "/faq", "/how-it-works"):
        reply = client.get(path + query)
        assert reply.status_code == 200
        if source == "people":
            assert 'class="back-link press" href="/people"' in reply.text
        else:
            # Without a known tab to return to, the way back is the sign-in page, not the product name again.
            assert re.search(r'class="back-link press" href="/">.*?<span>Sign in</span>', reply.text)
        assert '<a class="band-brand press" href="/">' in reply.text
        assert 'aria-label="Main"' not in reply.text


@pytest.mark.parametrize("section", ["people", "admin", "overview", "unknown", None])
def test_public_help_returns_to_account_with_safe_context(client, section):
    query = "?from=account" + (f"&section={section}" if section else "")
    suffix = f"?from={section}" if section in ("people", "admin", "overview") else ""
    for path in ("/privacy", "/faq", "/how-it-works"):
        reply = client.get(path + query)
        assert reply.status_code == 200
        assert f'class="back-link press" href="/me{suffix}"' in reply.text
        assert ">My account</span>" in reply.text
        other_help = "/faq" if path == "/privacy" else "/privacy"
        clean_query = "?from=account" + (f"&amp;section={section}" if suffix else "")
        assert f'href="{other_help}{clean_query}"' in reply.text


def test_unknown_page_ignores_help_navigation_context(client):
    direct = client.get("/missing")
    with_context = client.get("/missing?from=people")
    assert direct.status_code == with_context.status_code == 404
    assert direct.content == with_context.content


def roster_group_of(html, element_id):
    """The group row title (a status or a role) of the roster group holding the element with this id."""
    for section in re.findall(r'<section class="roster-group".*?</section>', html, re.S):
        if f'id="{element_id}"' in section:
            return re.search(r'<span class="roster-group-label">([^<]+)</span>', section)[1]
    return None


def test_roster_by_role_returns_to_the_selected_learner(client, callers, customers, owner_conn):
    headers = callers["A"]
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT g.programme_id, p.person_id, p.job_title, p.full_name
               FROM programmes g JOIN enrolments e USING (programme_id, customer_id)
               JOIN people p USING (person_id, customer_id)
               WHERE g.customer_id = %s AND p.job_title = 'Paralegal'
               ORDER BY p.full_name LIMIT 1""", [customers["A"]]).fetchone()
        other = owner_conn.execute(
            """SELECT p.person_id FROM enrolments e JOIN people p USING (person_id, customer_id)
               WHERE e.programme_id = %s AND p.job_title = 'Finance Assistant'
               ORDER BY p.full_name LIMIT 1""", [programme["programme_id"]]).fetchone()
    path = f"/programmes/{programme['programme_id']}"
    page = client.get(path + "?view=roles", headers=headers)
    assert page.status_code == 200
    assert "Paralegal" in page.text
    assert "Legal Analyst" in page.text
    assert "Finance Assistant" in page.text
    assert page.text.count('learning-roster-row press') == 14
    assert "3 in progress" in page.text
    assert "3 completed" in page.text
    assert roster_group_of(page.text, f"learner-{programme['person_id']}") == "Paralegal"
    person = str(programme["person_id"])
    profile = client.get(f"/people/{person}?programme={programme['programme_id']}&roster_view=roles", headers=headers)
    assert "Paralegal · Learner 1 of 3 in progress" in profile.text
    returned = f"{path}?view=roles&amp;selected={person}#learner-{person}"
    assert f'href="{returned}"' in profile.text
    provider = client.get(f"/contact?from=people&person={person}&programme={programme['programme_id']}&roster_view=roles", headers=headers)
    assert f'roster_view=roles' in provider.text
    back = client.get(f"{path}?view=roles&selected={person}", headers=headers)
    assert roster_group_of(back.text, f"learner-{person}") == "Paralegal"
    other_back = client.get(f"{path}?view=roles&selected={other['person_id']}", headers=headers)
    assert roster_group_of(other_back.text, f"learner-{other['person_id']}") == "Finance Assistant"


def test_customer_can_follow_learning_records(client, callers, customers, owner_conn, monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 26, 12, tzinfo=tz)

    monkeypatch.setattr("datetime.datetime", FixedDateTime)
    headers = callers["A"]
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT programme_id, product_id, name, reference FROM programmes
               WHERE customer_id = %s AND ends_on >= '2026-11-26' ORDER BY ends_on LIMIT 1""",
            [customers["A"]]).fetchone()
        enrolled = owner_conn.execute(
            """SELECT person_id, status, attendance_pct, score FROM enrolments WHERE programme_id = %s
               ORDER BY score NULLS FIRST, person_id LIMIT 1""", [programme["programme_id"]]).fetchone()
        contact = owner_conn.execute(
            """SELECT person_id, full_name, reference, email FROM people
               WHERE customer_id = %s AND kind = 'contact' ORDER BY full_name LIMIT 1""",
            [customers["A"]]).fetchone()

    path = f"/programmes/{programme['programme_id']}"
    person_href = f"/people/{enrolled['person_id']}"
    course_href = f"/products/{programme['product_id']}"
    reports_index = client.get("/reports", headers=headers)
    assert f'href="{path}"' in reports_index.text
    review_href = f"{path}#roster-in-progress"
    name = escape(programme["name"])
    assert reports_index.text.count(f'href="{review_href}"') == 1
    assert f'href="{review_href}" aria-label="Review 7 learners in progress in {name}"' in reports_index.text
    overview = client.get("/", headers=headers)
    assert f'href="{path}?from=overview"' in overview.text
    for page in (reports_index, overview):
        assert re.search(r'<time\b[^>]*\sdatetime="2026-01-12"[^>]*>12\u00a0Jan\u00a02026</time>', page.text)
        assert re.search(r'<time\b[^>]*\sdatetime="2026-12-18"[^>]*>18\u00a0Dec\u00a02026</time>', page.text)
        assert "22 days left" in page.text
    # The completions chart lives on Reports only; Overview links there through its attendance figure.
    assert 'aria-labelledby="overview-completions"' not in overview.text
    calendar = re.search(r'<figure[^>]*aria-labelledby="report-completions">.*?</figure>', reports_index.text, re.S)[0]
    assert calendar.count('class="activity-month"') == 12
    assert "June 2026: 15" in calendar
    assert "October 2026: 1" in calendar
    assert "November 2026: 0" in calendar
    assert f'href="{path}?from=overview#attendance"' in overview.text
    assert f'href="{path}?view=roles#roles"' in reports_index.text
    # Both pages follow up the same programme by role and name it below the heading.
    for page in (reports_index, overview):
        assert f'<p class="sheet-quiet sheet-scope-line">{name}</p>' in page.text
    assert 'href="#compare-results"' in reports_index.text and 'id="compare-results"' in reports_index.text
    assert 'Paralegal</span>' in reports_index.text
    assert '<strong>3</strong><span class="visually-hidden"> in progress</span>' in reports_index.text
    assert 'Finance Assistant</span>' in reports_index.text
    assert '<strong>2</strong><span class="visually-hidden"> in progress</span>' in reports_index.text
    assert reports_index.text.count('report-worklist-person press record-return-target"') == 7
    assert f'href="{path}?from=overview&amp;view=roles#roles"' in overview.text
    assert '<strong>3</strong> of 3' in overview.text
    assert '<strong>2</strong> of 2' in overview.text
    role_links = re.findall(rf'href="({path}\?from=overview&amp;view=roles&amp;role=[a-f0-9]{{16}}#role-[a-f0-9]{{16}})"', overview.text)
    assert len(role_links) == 4
    role_path, role_heading = role_links[1].replace("&amp;", "&").split("#")
    selected_role = client.get(role_path, headers=headers).text
    assert roster_group_of(selected_role, role_heading) == "Finance Assistant"
    manager_path, manager_heading = role_links[3].replace("&amp;", "&").split("#")
    manager_roster = client.get(manager_path, headers=headers)
    assert manager_roster.status_code == 200
    assert roster_group_of(manager_roster.text, manager_heading) == "Finance Manager"
    manager_role = next(section for section in re.findall(r'<section class="roster-group".*?</section>', manager_roster.text, re.S)
                      if f'id="{manager_heading}"' in section)
    assert 'Jack Jennings' in manager_role

    read_overview = queries.read_overview_page

    def same_day_overview(conn, period=None):
        page = read_overview(conn, period)
        for row in page["programmes"]:
            if row["programme_id"] == programme["programme_id"]:
                row["starts_on"] = row["ends_on"] = datetime.date(2026, 11, 26)
        return page

    with monkeypatch.context() as same_day:
        same_day.setattr(queries, "read_overview_page", same_day_overview)
        reply = client.get("/", headers=headers)
        assert reply.status_code == 200
        assert all(f'href="{link}"' in reply.text for link in role_links)

    report = client.get(path + "?from=overview", headers=headers)
    assert report.status_code == 200
    assert 'class="back-link press" href="/"' in report.text
    # The head states the programme's dates, reference and status once; no details card repeats them, and it
    # carries no course link or breadcrumb text (see test_programme_head_shows_only_the_back_icon).
    header = report.text.split('<header class="head"', 1)[1].split("</header>", 1)[0]
    head = header.split('<p class="head-meta">', 1)[1].split("</p>", 1)[0]
    assert f'href="{course_href}"' not in header and "12\u00a0Jan\u00a02026" in head and "18\u00a0Dec\u00a02026" in head
    assert programme["reference"] in head and 'class="status status-' in head
    assert report.text.count("12\u00a0Jan\u00a02026") == 1 and "Programme details" not in report.text
    profile_href = f"{person_href}?programme={programme['programme_id']}&from=overview"
    assert f'href="{profile_href.replace("&", "&amp;")}"' in report.text

    profile = client.get(profile_href, headers=headers)
    assert profile.status_code == 200
    target = f"learner-{enrolled['person_id']}"
    assert f'id="{target}"' in report.text
    assert f'class="back-link press" href="{path}?from=overview#{target}"' in profile.text
    assert f'<span>{escape(programme["name"])}</span></a>' in profile.text
    programme_link_title = f'<span class="vt-title" data-vt-title>{name}</span></a>'
    assert f'href="{path}?from=overview#{target}">{programme_link_title}' in profile.text
    products_profile = client.get(f"{person_href}?programme={programme['programme_id']}&from=products", headers=headers)
    assert f'href="{path}?from=products#{target}">{programme_link_title}' in products_profile.text
    directory_profile = client.get(person_href, headers=headers)
    assert f'class="register-row enrolment-row press" href="{path}"' in directory_profile.text
    assert f'{enrolled["attendance_pct"]}%' in profile.text
    assert enrolled["score"] is None
    assert '<span class="visually-hidden">Score not recorded</span>' in profile.text
    assert report.text.index('id="roster-in-progress"') < report.text.index('id="roster-completed"')
    assert re.search(r'id="roster-in-progress" tabindex="-1">\s*<span class="roster-group-name"><span class="roster-group-label">In progress</span> <span class="sheet-count tabular">7</span>', report.text)
    assert re.search(r'id="roster-completed" tabindex="-1">\s*<span class="roster-group-name"><span class="roster-group-label">Completed</span> <span class="sheet-count tabular">7</span>', report.text)
    assert "Score not recorded" in report.text
    assert report.text.count('<span class="num">Score</span>') == 1
    assert 'record-status' not in report.text
    reports_programme = client.get(path, headers=headers)
    report_target = quote("programme-" + programme["reference"], safe="")
    assert f'class="back-link press" href="/reports#{report_target}"' in reports_programme.text
    assert 'class="tab press" href="/reports" aria-current="page"' in reports_programme.text
    reports_profile = client.get(f"{person_href}?programme={programme['programme_id']}", headers=headers)
    assert f'class="back-link press" href="{path}#{target}"' in reports_profile.text
    assert 'class="tab press" href="/reports" aria-current="page"' in reports_profile.text
    foreign_programme = first_id("programmes", "programme_id", customers["B"])
    spoofed = client.get(person_href, params={"programme": foreign_programme}, headers=headers)
    assert 'class="back-link press" href="/people#person-' in spoofed.text
    assert f'/programmes/{foreign_programme}' not in spoofed.text

    contact_href = f"/people/{contact['person_id']}"
    directory = client.get("/people", headers=headers)
    assert f'href="{contact_href}"' in directory.text
    assert f'href="{person_href}"' in directory.text
    assert "Organisation contacts" in directory.text
    assert contact["email"] not in directory.text
    assert contact["reference"] not in directory.text

    contact_page = client.get(contact_href, headers=headers)
    assert contact_page.status_code == 200
    assert contact["full_name"] in contact_page.text
    assert f'href="mailto:{contact["email"]}"' in contact_page.text
    # The address is whole: one unbroken span, never split at the @ or a dot.
    assert f'<span class="email">{escape(contact["email"])}</span></a>' in contact_page.text
    assert "<span>Organisation</span>" in contact_page.text and "Employer" not in contact_page.text
    # The fictional Reports excerpt can name the metric. The contact has no learner record section.
    assert 'id="enrolments-heading"' not in contact_page.text
    # A contact is not in training: the head stands alone, with no learner figures and no generic record links.
    assert '<header class="head head-alone"' in contact_page.text
    assert 'class="figures"' not in contact_page.text and "Not recorded" not in contact_page.text
    assert "Organisation records" not in contact_page.text
    # The role is the head's line and is not repeated in the details.
    assert "<span>Role</span>" not in contact_page.text
    assert "<span>Role</span>" not in profile.text
    # A learner's attendance and scores are the Enrolments register's alone.
    assert "Attendance by programme" not in profile.text and "Assessment results" not in profile.text


def test_programme_head_shows_only_the_back_icon(client, callers, customers, owner_conn):
    """Programme detail names no Reports, Overview or course text in its head; Back stays a labelled chevron link."""
    headers = callers["A"]
    with as_ops(owner_conn):
        programme = owner_conn.execute(
            """SELECT programme_id, product_id, name, reference FROM programmes
               WHERE customer_id = %s ORDER BY reference LIMIT 1""", [customers["A"]]).fetchone()
    path = f"/programmes/{programme['programme_id']}"
    course = f"/products/{programme['product_id']}"
    anchor = quote("programme-" + programme["reference"], safe="")
    cases = [
        (path, f'href="/reports#{anchor}"', "Reports"),
        (path + "?from=overview", 'href="/"', "Overview"),
        (path + "?from=products", f'href="{course}#', None),
    ]
    for url, back_href, section in cases:
        page = client.get(url, headers=headers)
        assert page.status_code == 200, url
        header = page.text.split('<header class="head"', 1)[1].split("</header>", 1)[0]
        parent = header.split('<p class="head-parent">', 1)[1].split("</p>", 1)[0]
        link = re.fullmatch(r'\s*<a class="back-link press" (href="[^"]+") style="min-width: var\(--hit\)">'
                            r'<svg class="icon icon-xs" aria-hidden="true"><use href="#i-chevron-left"/></svg>'
                            r'<span class="visually-hidden">([^<]+)</span></a>\s*', parent)
        assert link, (url, parent)
        assert back_href in link[1], (url, link[1])
        label = unescape(link[2])
        # The label survives for assistive technology only: nothing else in the head says it.
        text_outside_title = re.sub(r"<[^>]+>", " ", header.replace(parent, ""))
        assert label not in text_outside_title and programme["name"] in header
        assert "Course" not in text_outside_title and 'head-meta-link' not in header
        assert f'href="{course}"' not in header
        assert section is None or section in label
        assert programme["reference"] in header and 'class="status status-' in header
    # Other pages keep the visible label and the course link on the profile heading.
    profile = client.get(f"/products/{programme['product_id']}", headers=headers)
    assert re.search(r'class="back-link press" href="[^"]+"><svg[^>]*>.*?</svg><span>[^<]+</span></a>', profile.text)


def test_training_provider_returns_to_the_people_view_that_opened_it(client, callers, customers, owner_conn, monkeypatch):
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|provider@example.invalid|")
    with as_ops(owner_conn):
        enrolled = owner_conn.execute(
            """SELECT e.person_id, e.programme_id, e.status, e.completed_on, g.starts_on, g.ends_on,
                      p.full_name, g.name AS programme_name,
                      g.reference AS programme_reference FROM enrolments e
               JOIN people p USING (person_id, customer_id)
               JOIN programmes g USING (programme_id, customer_id)
               WHERE e.customer_id = %s ORDER BY e.enrolment_id LIMIT 1""", [customers["A"]]).fetchone()
        foreign_id = owner_conn.execute(
            "SELECT person_id FROM people WHERE customer_id = %s AND kind = 'learner' LIMIT 1",
            [customers["B"]]).fetchone()["person_id"]
        foreign_programme = owner_conn.execute(
            "SELECT programme_id FROM programmes WHERE customer_id = %s LIMIT 1",
            [customers["B"]]).fetchone()["programme_id"]
    headers = callers["A"]
    profile = f"/people/{enrolled['person_id']}"
    programme_id = enrolled["programme_id"]
    directory_context = urlencode({"q": "Résumé &from=/orders #people", "view": "learners"})
    paths = [
        (f"/people?{directory_context}", f"/contact?from=people&{directory_context}",
         "Learners", "/people", "Contact training provider"),
        (f"{profile}?{directory_context}", f"/contact?from=people&person={enrolled['person_id']}&{directory_context}",
         enrolled["full_name"], "/people", "Contact training provider"),
        (f"{profile}?programme={programme_id}&from=overview",
         f"/contact?from=people&person={enrolled['person_id']}&programme={programme_id}&programme_from=overview",
         enrolled["full_name"], "/", "Training Provider"),
    ]
    for origin, target, label, active_href, link_text in paths:
        start = client.get(origin, headers=headers)
        if origin.startswith("/people/"):
            assert f'id="provider-contact" class="sheet-list-link sheet-contact press record-return-target" href="{escape(target)}"' in start.text
        else:
            assert "Contact training provider" not in start.text
        provider = client.get(target, headers=headers)
        assert "Training Provider" in provider.text
        assert f'class="tab press" href="{active_href}" aria-current="page"' in provider.text
        back = f"{origin}#provider-contact" if origin.startswith("/people/") else origin
        assert f'class="back-link press" href="{escape(back)}"' in provider.text
        assert f'<span>{escape(label)}</span></a>' in provider.text

    contextual = client.get(paths[2][1], headers=headers)
    selected = client.get(paths[2][0], headers=headers)
    assert 'aria-label="Programme record"' in selected.text
    assert escape(enrolled["programme_reference"]) in selected.text
    assert short_date(enrolled["starts_on"]) in selected.text
    assert short_date(enrolled["ends_on"]) in selected.text
    email = "mailto:provider@example.invalid"
    subject = "Question%20about%20" + quote(enrolled["programme_reference"], safe="")
    assert f'href="{email}?subject={subject}"' in contextual.text
    assert escape(enrolled["programme_reference"]) in contextual.text
    assert escape(enrolled["programme_name"]) in contextual.text
    assert 'aria-label="Your question"' in contextual.text
    assert 'aria-label="Programme record"' in contextual.text
    assert short_date(enrolled["starts_on"]) in contextual.text
    assert short_date(enrolled["ends_on"]) in contextual.text
    assert f'Learner: {escape(enrolled["full_name"])}' in contextual.text
    completed_on = enrolled["completed_on"]
    completion = "Not recorded"
    if completed_on is not None:
        completion = (rf'<time\b[^>]*\bdatetime="{completed_on.isoformat()}">'
                      rf'{short_date(completed_on)}</time>')
    status = re.escape(enrolled["status"].capitalize())
    for response in (selected, contextual):
        assert re.search(rf'<span>Learner status</span></dt><dd\b[^>]*>{status}</dd>', response.text)
        assert re.search(rf"<span>Recorded completion date</span></dt><dd>{completion}</dd>", response.text)
    assert "Records last updated" not in selected.text
    assert "Records last updated" in contextual.text
    assert "Open email draft" in contextual.text
    assert 'aria-label="Your question"' not in client.get(paths[1][1], headers=headers).text
    invalid_programme = client.get(paths[1][1] + "&programme=invalid", headers=headers)
    assert f'href="{email}"' in invalid_programme.text
    assert 'aria-label="Your question"' not in invalid_programme.text
    foreign_context = client.get(paths[1][1] + f"&programme={foreign_programme}", headers=headers)
    assert f'href="{email}"' in foreign_context.text
    assert 'aria-label="Your question"' not in foreign_context.text
    assert "Recorded completion date" not in foreign_context.text
    assert "Records last updated" not in foreign_context.text
    unknown_context = client.get(paths[1][1] + "&programme=00000000-0000-0000-0000-000000000000", headers=headers)
    assert f'href="{email}"' in unknown_context.text
    assert 'aria-label="Your question"' not in unknown_context.text

    for bogus in (str(foreign_id), "//example.invalid"):
        refused_context = client.get("/contact", params={"from": "people", "person": bogus}, headers=headers)
        assert f'href="{email}"' in refused_context.text
        assert 'class="back-link press" href="/people"' in refused_context.text
        assert bogus not in refused_context.text
        assert 'aria-label="Your question"' not in refused_context.text
    overview_contact = client.get("/contact", headers=headers)
    assert 'class="back-link press" href="/"' in overview_contact.text
    assert 'class="tab press" href="/" aria-current="page"' in overview_contact.text
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|bad email|")
    unavailable = client.get(paths[2][1], headers=headers)
    assert unavailable.status_code == 200
    assert "No contact details yet" in unavailable.text
    assert "mailto:" not in unavailable.text


def test_customer_can_follow_course_and_order_records(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        product_id = owner_conn.execute(
            "SELECT product_id FROM programmes WHERE customer_id = %s ORDER BY starts_on LIMIT 1",
            [customers["A"]]).fetchone()["product_id"]
        orders = {str(row["order_id"]): row for row in owner_conn.execute(
            """SELECT l.line_id, o.order_id, o.reference FROM order_lines l JOIN orders o USING (customer_id, order_id)
               WHERE l.product_id = %s ORDER BY l.line_id DESC""", [product_id])}
        programmes = {str(row["programme_id"]) for row in owner_conn.execute(
            "SELECT programme_id FROM programmes WHERE product_id = %s", [product_id])}

    headers = callers["A"]
    product_href = f"/products/{product_id}"
    assert f'href="{product_href}"' in client.get("/products", headers=headers).text
    course = client.get(product_href, headers=headers)
    assert course.status_code == 200
    with as_ops(owner_conn):
        counts = owner_conn.execute(
            """SELECT count(*) AS enrolled,
                      count(*) FILTER (WHERE status = 'completed') AS completed,
                      count(*) FILTER (WHERE status = 'in progress') AS in_progress,
                      count(*) FILTER (WHERE status = 'withdrawn') AS withdrawn
               FROM enrolments WHERE programme_id = %s""", [min(programmes)]).fetchone()
    match = re.search(rf'<a\b[^>]*id="course-programme-{min(programmes)}"[^>]*>(.*?)</a>', course.text, re.S)
    assert match
    row = match[1]
    assert f'{counts["completed"]:,} of {counts["enrolled"]:,}' in row
    for label, key in (("in progress", "in_progress"), ("withdrawn", "withdrawn")):
        assert (f"{counts[key]:,} {label}" in row) == (counts[key] > 0)
    assert "Records last updated" not in course.text  # My account and Admin say it, once each
    assert 'id="booking-heading"' not in course.text
    assert set(re.findall(r'href="/orders/([a-f0-9-]+)"', course.text)) == orders.keys()
    assert set(re.findall(r'href="/programmes/([a-f0-9-]+)\?from=products"', course.text)) == programmes
    assert f'class="back-link press" href="/products#product-{product_id}"' in course.text

    programme = client.get(f"/programmes/{min(programmes)}?from=products", headers=headers)
    assert f'class="back-link press" href="{product_href}#course-programme-{min(programmes)}"' in programme.text
    assert 'class="tab press" href="/products" aria-current="page"' in programme.text
    assert "course_entry=" not in client.get(f"/programmes/{min(programmes)}?course_entry=primary", headers=headers).text
    order_id = min(orders)
    order_href = f"/orders/{order_id}"
    assert f'href="{order_href}"' in client.get("/orders", headers=headers).text
    line = orders[order_id]
    for from_overview in ("", "overview"):
        overview_context = {"from": from_overview} if from_overview else {}
        receipt_href = order_href + ("?" + urlencode(overview_context) if overview_context else "")
        receipt = client.get(receipt_href, headers=headers)
        context = urlencode({"order": order_id, **overview_context, "line": line["line_id"]})
        contextual_course = f"{product_href}?{context}"
        target = f"line-{line['line_id']}"
        assert f'href="{escape(contextual_course)}" id="{target}"' in receipt.text
        from_receipt = client.get(contextual_course, headers=headers)
        assert f'class="back-link press" href="{receipt_href}#{target}"' in from_receipt.text
        assert f'<span>{escape(line["reference"])}</span></a>' in from_receipt.text
        booking = from_receipt.text.split('<section class="sheet-section course-booking', 1)[1].split('</section>', 1)[0]
        assert ('id="course-related-programme"' in booking) == (len(programmes) == 1)
        section = "/" if from_overview else "/orders"
        assert f'class="tab press" href="{section}" aria-current="page"' in from_receipt.text

        lineage = {"from": "products", "order": order_id}
        if from_overview:
            lineage["order_from"] = from_overview
        lineage["line"] = line["line_id"]
        programme_href = f"/programmes/{min(programmes)}?{urlencode(lineage)}"
        assert f'href="{escape(programme_href)}"' in from_receipt.text
        via_course = client.get(programme_href, headers=headers)
        row_target = f"course-programme-{min(programmes)}"
        assert f'id="{row_target}"' in from_receipt.text
        assert f'class="back-link press" href="{escape(contextual_course)}#{row_target}"' in via_course.text
        primary = client.get(programme_href + "&course_entry=primary", headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in primary.text
        # Keep the chosen course control through role, learner and provider returns.
        def follow_href(html, pattern):
            match = re.search(pattern, html)
            assert match
            return unescape(match[1])

        role_href = follow_href(primary.text, r'href="([^"]+)"[^>]*>By role</a>')
        assert "course_entry=primary" in role_href
        role = client.get(role_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in role.text
        status_href = follow_href(role.text, r'href="([^"]+)"[^>]*>By status</a>')
        status = client.get(status_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in status.text
        learner_href = follow_href(primary.text, r'href="(/people/[a-f0-9-]+\?programme=[^"]+)" id="learner-')
        assert "course_entry=primary" in learner_href
        learner = client.get(learner_href, headers=headers)
        return_href = follow_href(learner.text, r'class="back-link press" href="([^"]+)"')
        returned = client.get(return_href, headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#course-related-programme"' in returned.text
        provider_href = follow_href(learner.text, r'href="(/contact\?from=people[^"]+)"')
        assert "course_entry=primary" in provider_href
        provider = client.get(provider_href, headers=headers)
        provider_return = follow_href(provider.text, r'class="back-link press" href="([^"]+)"')
        assert "course_entry=primary" in provider_return
        assert client.get(provider_return, headers=headers).status_code == 200
        for link in re.findall(r'href="([^"]+)"[^>]*>(?:<svg[^>]*><use[^>]*/></svg><span>)?(?:Check for updates|Next learner)', learner.text):
            assert "course_entry=primary" in unescape(link)

        invalid = client.get(programme_href + "&course_entry=arbitrary", headers=headers)
        assert f'class="back-link press" href="{escape(contextual_course)}#{row_target}"' in invalid.text
        assert "course_entry=" not in invalid.text
        assert "course_entry=" not in via_course.text
        assert f'class="tab press" href="{section}" aria-current="page"' in via_course.text
        profile_link = re.search(r'href="(/people/[a-f0-9-]+\?programme=[^"]+)" id="(learner-[a-f0-9-]+)"', via_course.text)
        assert profile_link
        profile = client.get(profile_link[1].replace("&amp;", "&"), headers=headers)
        assert f'class="back-link press" href="{escape(programme_href)}#{profile_link[2]}"' in profile.text

    legacy = client.get(f"{product_href}?order={order_id}", headers=headers)
    assert f'class="back-link press" href="{order_href}#line-' in legacy.text
    foreign_order = first_id("orders", "order_id", customers["B"])
    spoofed = client.get(f"{product_href}?order={foreign_order}", headers=headers)
    assert f'class="back-link press" href="/products#product-{product_id}"' in spoofed.text
    assert 'id="booking-heading"' not in spoofed.text
    assert f'/orders/{foreign_order}' not in spoofed.text


def test_course_returns_to_the_exact_line_when_the_receipt_repeats_it(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        first = owner_conn.execute(
            """SELECT line_id, order_id, product_id FROM order_lines
               WHERE customer_id = %s ORDER BY line_id LIMIT 1""", [customers["B"]]).fetchone()
        second = owner_conn.execute(
            """INSERT INTO order_lines (customer_id, order_id, product_id, quantity, unit_price_pence)
               VALUES (%s, %s, %s, 2, 100) RETURNING line_id""",
            [customers["B"], first["order_id"], first["product_id"]]).fetchone()["line_id"]
    try:
        receipt = f"/orders/{first['order_id']}"
        course = f"/products/{first['product_id']}"
        headers = callers["B"]
        rendered = client.get(receipt, headers=headers)
        for line_id in (first["line_id"], second):
            url = f"{course}?order={first['order_id']}&line={line_id}"
            anchor = f"line-{line_id}"
            assert f'href="{escape(url)}" id="{anchor}"' in rendered.text
            detail = client.get(url, headers=headers)
            assert f'class="back-link press" href="{receipt}#{anchor}"' in detail.text
            header = detail.text.split('<header class="head" data-page-header>', 1)[1].split('</header>', 1)[0]
            assert header.count(f'href="{receipt}#{anchor}"') == 1
            if line_id == second:
                booking = detail.text.split('<section class="sheet-section course-booking', 1)[1].split('</section>', 1)[0]
                assert '<span>Units</span></dt><dd>2</dd>' in booking
                assert '<span>Unit price</span></dt><dd><span class="amount-sign">£</span>1</dd>' in booking
                assert '<span>Amount</span></dt><dd><span class="amount-sign">£</span>2</dd>' in booking
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("DELETE FROM order_lines WHERE line_id = %s", [second])


@pytest.mark.parametrize("paid", [False, True])
def test_order_document_links_follow_course_context(client, callers, customers, owner_conn, paid):
    with as_ops(owner_conn):
        order = owner_conn.execute(
            "SELECT order_id, reference FROM orders WHERE customer_id = %s AND (status = 'paid') = %s "
            "ORDER BY order_id LIMIT 1",
            [customers["A"], paid],
        ).fetchone()
    order_id = order["order_id"]
    label = "Receipt PDF" if paid else "Order PDF"
    detail = client.get(f"/orders/{order_id}", headers=callers["A"])
    assert f'href="/orders/{order_id}/document.pdf"' in detail.text
    assert f">{label}</span>" in detail.text
    course = re.search(r'href="(/products/[a-f0-9-]+\?order=[^"]+)"', detail.text)
    assert course
    course_page = client.get(unescape(course.group(1)), headers=callers["A"])
    # The booking it was opened from names that order; each row of the Orders register carries its own document,
    # so this order's document is offered once, in its row.
    booking = course_page.text.split('<section class="sheet-section course-booking', 1)[1].split("</section>", 1)[0]
    assert escape(order["reference"]).replace("-", "-<wbr>") in booking
    assert "/document.pdf" not in booking
    orders = course_page.text.split('id="course-order-list"', 1)[1].split("</section>", 1)[0]
    assert orders.count(f'href="/orders/{order_id}/document.pdf"') == 1
    assert f'<span class="visually-hidden">{label}, {escape(order["reference"])}</span>' in orders
    assert course_page.text.count(f"/orders/{order_id}/document.pdf") == 1
    assert course_page.text.count("/document.pdf") == orders.count('class="course-order-document press"')
    assert "Order documents" not in course_page.text
