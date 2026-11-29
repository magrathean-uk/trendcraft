# What it is for: proves the People pages: search, role and tab filters, the register counts, the contextual provider draft and zero shown as a value.
# What uses it: pytest, through ./check.sh, on every commit and pull request.
# What would break without it: a filter could hide the wrong people, a count could be wrong, or a draft could name the wrong learner.

import re
from html import escape, unescape
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from app import cli
from tests.conftest import as_ops, connect


def test_people_search_filters_names_and_roles(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        learners = owner_conn.execute(
            """SELECT person_id, full_name, job_title FROM people
               WHERE customer_id = %s AND kind = 'learner' ORDER BY full_name""", [customers["A"]]).fetchall()
    person, other = learners[:2]
    href = f"/people/{person['person_id']}"
    headers = callers["A"]
    query = f"{person['full_name'].upper()}  {person['job_title']}"
    suffix = "?" + urlencode({"q": query})
    response = client.get("/people", params={"q": f"  {query}  "}, headers=headers)
    assert response.status_code == 200
    assert f'href="{href}{suffix}"' in response.text
    assert f'href="/people/{other["person_id"]}?' not in response.text
    # A group the search empties is left out rather than shown with an empty line.
    assert "No organisation contacts match your search." not in response.text
    assert 'id="people-contacts"' not in response.text
    assert 'href="/people">Clear</a>' in response.text
    # Clear comes before Search, so Search keeps its place when Clear appears.
    form = response.text.split('class="people-search"', 1)[1].split("</form>", 1)[0]
    assert form.index("data-people-clear") < form.index("people-search-submit")
    # Learners by role counts what the search found, and its links keep the search.
    roles = response.text.split("data-people-roles", 1)[1]
    assert roles.count('class="sheet-list-link') == 1
    assert f'aria-label="{escape(person["job_title"])}, 1 learner"' in roles
    assert urlencode({"q": query.strip()}).replace("&", "&amp;") in roles
    profile = client.get(href + suffix, headers=headers)
    assert f'class="back-link press" href="/people{suffix}#person-' in profile.text
    returned = client.get("/people" + suffix, headers=headers)
    assert f'name="q" value="{escape(query)}"' in returned.text
    none = client.get("/people", params={"q": "no match for this string"}, headers=headers)
    assert "No matching people." in none.text
    assert f'href="{href}' not in none.text


@pytest.mark.parametrize("customer", ("A", "B"))
def test_people_register_counts_programmes_and_groups_a_long_list_by_role(client, callers, customers, owner_conn, customer):
    with as_ops(owner_conn):
        learners = owner_conn.execute(
            """SELECT p.person_id, p.job_title, count(e.enrolment_id) AS programmes FROM people p
               LEFT JOIN enrolments e ON e.customer_id = p.customer_id AND e.person_id = p.person_id
               WHERE p.customer_id = %s AND p.kind = 'learner' GROUP BY p.person_id""", [customers[customer]]).fetchall()
    headers = callers[customer]
    page = client.get("/people", headers=headers).text
    assert '<span class="num people-programmes">Programmes</span><span class="people-latest">Latest enrolment</span>' in page
    for learner in learners:
        row = re.search(rf'id="person-{learner["person_id"]}">(.*?)</a>', page, re.S).group(1)
        assert f'<span class="visually-hidden">Programmes </span>{learner["programmes"]}</span>' in row
    assert page.count('<span class="num people-programmes people-none" aria-hidden="true">–</span>') >= 1
    # Latest is a plain word or a date: no status mark in this column.
    for cell in re.findall(r'<span class="people-latest">(.*?)</span>\s*<svg', page, re.S):
        assert 'class="status' not in cell, cell
    roles = sorted({learner["job_title"] for learner in learners}, key=str.casefold)
    # Without a search the group rows carry no counts: the figures and Learners by role give them.
    groups = re.findall(r'<h3 class="register-group people-group-title"[^>]*>([^<]+)</h3>', page)
    assert 'class="sheet-count' not in page.split("data-people-results", 1)[1].split("data-people-roles", 1)[0]
    if len(learners) > 20:
        assert groups == ["Organisation contacts", *roles]
        searched = client.get("/people", params={"q": roles[0]}, headers=headers).text
        assert re.findall(r'<h3 class="register-group people-group-title"[^>]*>([^<]+) <span', searched) == [roles[0]]
        # Inside a role group the group row names the role, so the rows keep it for assistive technology only and
        # the register has no Role column; a contact's role stays visible.
        learner = next(learner for learner in learners if learner["job_title"])
        row = re.search(rf'id="person-{learner["person_id"]}">(.*?)</a>', page, re.S).group(1)
        assert f'<span class="visually-hidden">Role {escape(learner["job_title"])}</span>' in row
        assert 'class="people-role' not in row
        assert 'class="register register-people register-people-grouped"' in page
        assert '<span>Name</span><span class="num people-programmes">' in page
    else:
        assert groups == ["Organisation contacts", "Learners"]
    learners_only = client.get("/people?view=learners", headers=headers).text
    assert "people-group-title" not in learners_only
    assert "register-people-grouped" not in learners_only and "<span>Name</span><span>Role</span>" in learners_only


@pytest.mark.parametrize("customer", ("A", "B"))
def test_people_tabs_filter_and_keep_the_search_and_view(client, callers, customers, owner_conn, customer):
    with as_ops(owner_conn):
        people = owner_conn.execute(
            "SELECT person_id, full_name, kind FROM people WHERE customer_id = %s ORDER BY person_id",
            [customers[customer]]).fetchall()
    headers = callers[customer]
    learner = next(person for person in people if person["kind"] == "learner")
    contacts = {person["person_id"] for person in people if person["kind"] == "contact"}
    directory = client.get("/people?view=contacts", headers=headers)
    assert 'href="/people?view=contacts" aria-current="page"' in directory.text
    # The figures carry the totals; the tabs count people only while a search narrows them.
    for label in ("All people", "Contacts", "Learners"):
        assert f'<span>{label}</span></a>' in directory.text
    assert "learning-people-count" not in directory.text
    assert not re.search(r"<h[23][^>]*>Organisation contacts <", directory.text)
    assert set(re.findall(r'href="/people/([^?]+)\?view=contacts"', directory.text)) == {str(id_) for id_ in contacts}

    query = learner["full_name"]
    context = urlencode({"q": query, "view": "learners"})
    profile = f"/people/{learner['person_id']}?{context}"
    result = client.get(f"/people?{context}", headers=headers)
    assert 'name="view" value="learners"' in result.text
    assert f'href="{escape(profile)}"' in result.text
    assert 'href="/people?view=learners">Clear</a>' in result.text
    assert '<span>Contacts</span> <span class="learning-people-count tabular">0</span>' in result.text
    assert not re.search(r"<h[23][^>]*>Learners <", result.text)
    detail = client.get(profile, headers=headers)
    assert f'class="back-link press" href="/people?{escape(context)}#person-' in detail.text
    assert "<span>Learners</span></a>" in detail.text
    no_match = client.get("/people", params={"q": "no learner has this name", "view": "learners"}, headers=headers)
    assert "No matching learners." in no_match.text
    assert 'href="/people?view=learners">Clear</a>' in no_match.text
    bogus = client.get("/people", params={"view": "//example.invalid"}, headers=headers)
    assert 'href="/people" aria-current="page"' in bogus.text
    assert "//example.invalid" not in bogus.text


def test_people_role_filter_matches_the_complete_recorded_role(client, callers):
    headers = callers["B"]
    result = client.get("/people", params={"view": "learners", "role": "Graduate Trainee"}, headers=headers)
    assert result.status_code == 200
    assert "4 learners" in result.text
    results = result.text.split("data-people-results", 1)[1].split("data-people-roles", 1)[0]
    assert "Audit Manager" not in results
    assert 'name="role" value="Graduate Trainee"' in result.text
    # A search's tab counts are the same with and without the role filter.
    searched = client.get("/people", params={"view": "learners", "role": "Graduate Trainee", "q": "e"}, headers=headers)
    unfiltered = client.get("/people", params={"view": "learners", "q": "e"}, headers=headers)
    for label in ("All people", "Contacts", "Learners"):
        count = rf'<span>{label}</span> <span class="learning-people-count tabular">([^<]+)</span>'
        assert re.search(count, searched.text).group(1) == re.search(count, unfiltered.text).group(1)
    assert 'href="/people?view=learners" aria-current="page"' in result.text

    profile_path = re.search(r'href="(/people/[0-9a-f-]+\?[^"]+role=Graduate\+Trainee)"', result.text)
    assert profile_path
    profile = client.get(unescape(profile_path.group(1)), headers=headers)
    assert 'role=Graduate+Trainee' in profile.text

    exact = client.get("/people", params={"view": "learners", "role": "Trainee"}, headers=headers)
    assert "No matching learners." in exact.text
    partial = client.get("/people", params={"view": "learners", "q": "Trainee"}, headers=headers)
    assert "Graduate Trainee" in partial.text


def test_contextual_provider_draft_uses_selected_learner_record(client, callers, urls, monkeypatch):
    from app import sync

    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|provider@example.invalid|")
    person = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    programme = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    route = f"/contact?from=people&person={person}&programme={programme}"

    def draft(*, changed_names=False, has_sync=True):
        page = client.get(route, headers=callers["A"])
        assert page.status_code == 200
        match = re.search(r'<a[^>]+href="([^"]+)"[^>]*>\s*(?:<span>)?Open email draft', page.text)
        assert match, "A contextual learner record should offer an email draft"
        link = urlsplit(unescape(match.group(1)))
        assert link.scheme == "mailto" and link.path == "provider@example.invalid"
        values = parse_qs(link.query)
        assert values["subject"] == ["Question about PG-VNMAQR"]
        assert len(values["body"]) == 1
        body = values["body"][0]
        assert "\r\n" in body and "\n" not in body.replace("\r\n", "")
        if changed_names:
            assert "Programme: Tax & Audit? 50%" in body
            assert "Learner: Jack & Jamie? 50%" in body
        else:
            assert "Accounting Fundamentals 2026" in body
            assert "Jack Jennings" in body
        assert "PG-VNMAQR" in body
        assert ("Records last updated" in body) is has_sync
        assert "Score" not in body and "Moodle" not in body
        return body

    try:
        before = draft()
        assert "In progress" in before and "Not recorded" in before
        with connect(urls["owner"]) as owner, as_ops(owner):
            owner.execute("UPDATE sync_status SET upstream_snapshot = 2")
            assert sync.reconcile(owner)["snapshot"] == 2
        after = draft()
        assert "Completed" in after and "Not recorded" not in after
        # A plain-text email: the long form of a date and ordinary spaces, as in the sentence about the last sync.
        assert re.search(r"Recorded completion date: \d{1,2} [A-Z][a-z]{3,8} 20\d\d\r\n", after)
        assert "\u00a0" not in after
        assert before != after
        with connect(urls["owner"]) as owner, as_ops(owner):
            owner.execute("UPDATE people SET full_name = %s WHERE person_id = %s", ["Jack & Jamie? 50%", person])
            owner.execute("UPDATE programmes SET name = %s WHERE programme_id = %s", ["Tax & Audit? 50%", programme])
            owner.execute("UPDATE sync_status SET synced_at = NULL")
        draft(changed_names=True, has_sync=False)
    finally:
        cli.reset(urls["owner"])

    for target in ("/contact", f"/contact?from=people&person={person}&programme=invalid"):
        assert "Open email draft" not in client.get(target, headers=callers["A"]).text
    monkeypatch.setenv("PORTAL_CONTACT_OVERRIDE", "Training Provider|Account Manager|bad email|")
    assert "Open email draft" not in client.get(route, headers=callers["A"]).text


def test_learner_metrics_show_zero_as_a_value(client, callers, customers, owner_conn):
    with as_ops(owner_conn):
        enrolled = owner_conn.execute(
            """SELECT enrolment_id, person_id, programme_id, score, attendance_pct
               FROM enrolments WHERE customer_id = %s ORDER BY enrolment_id LIMIT 1""", [customers["A"]]).fetchone()
        owner_conn.execute("UPDATE enrolments SET score = 0, attendance_pct = 0 WHERE enrolment_id = %s",
                           [enrolled["enrolment_id"]])
    try:
        profile = client.get(f"/people/{enrolled['person_id']}", headers=callers["A"])
        assert profile.status_code == 200
        assert '<span class="roster-figure">0%</span>' in profile.text
        assert '<span class="visually-hidden enrolment-label">Score </span>0%' in profile.text
        context_profile = client.get(
            f"/people/{enrolled['person_id']}?programme={enrolled['programme_id']}", headers=callers["A"]
        )
        assert context_profile.status_code == 200
        selected = context_profile.text.split('class="learning-selected-enrolment"', 1)[1].split("</li>", 1)[0]
        assert '<span class="roster-figure">0%</span>' in selected
        assert 'class="meter-fill" style="--meter: 0.0"' in selected
        roster = client.get(f"/programmes/{enrolled['programme_id']}", headers=callers["A"])
        assert roster.status_code == 200
        assert '<span class="roster-figure">0%</span>' in roster.text
        assert "Score </span>0%" in roster.text
    finally:
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE enrolments SET score = %s, attendance_pct = %s WHERE enrolment_id = %s",
                               [enrolled["score"], enrolled["attendance_pct"], enrolled["enrolment_id"]])
