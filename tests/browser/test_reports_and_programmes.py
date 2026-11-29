# What it is for: proves the people, reports and programme pages that follow learners' recorded progress: the profile, the charts, the review after a sync, the report check and the point of contact return.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a report could show stale completion, a chart could draw twice, or a return link could land in the wrong place, and only the browser would show it.

"""What each test here proves, and what an engine cannot do:

- test_charts_draw_once: stacked bars and meters grow at 600ms once seen.
- test_point_of_contact_returns_to_the_learner: from a learner's Point of contact (direct, or through Reports'
  in-progress and completed rosters) to the contact page and back by its back link and by browser Back, the learner
  page returns at #provider-contact with the link on screen and focused (three engines at 390px with JavaScript,
  Chromium at 320px without).
"""

import re

import pytest
from playwright.sync_api import Error as PlaywrightError, expect

from app import cli
from tests.browser.conftest import ENGINES, SCREENSHOTS
from tests.browser.probes import new_context, settle
from tests.conftest import as_ops, connect


@pytest.mark.parametrize("engine", ENGINES)
def test_learner_profile_shows_recorded_progress(portal, browsers, urls, customers, engine):
    """The Enrolments register is the one place a learner's stored attendance and scores appear."""
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        learner_id = portal["learner"].rsplit("/", 1)[1]
        with connect(urls["owner"]) as conn, as_ops(conn):
            recorded = conn.execute(
                """SELECT g.name, e.attendance_pct, e.score
                   FROM enrolments e JOIN programmes g USING (programme_id)
                   WHERE e.person_id = %s AND e.customer_id = %s
                   ORDER BY g.starts_on DESC, g.reference""",
                [learner_id, customers["A"]],
            ).fetchall()
        page = context.new_page()
        page.goto(base + portal["learner"])
        expect(page.get_by_role("heading", name="Enrolments")).to_be_visible()
        expect(page.get_by_role("heading", name="Attendance by programme")).to_have_count(0)
        expect(page.get_by_role("heading", name="Assessment results")).to_have_count(0)
        for row in recorded:
            enrolment = page.locator(".enrolment-row").filter(has_text=row["name"])
            expect(enrolment).to_have_count(1)
            if row["attendance_pct"] is not None:
                expect(enrolment.locator(".roster-figure")).to_contain_text(f'{row["attendance_pct"]}%')
            if row["score"] is not None:
                expect(enrolment.locator(".roster-score")).to_contain_text(f'{row["score"]}%')
        expect(page.locator(".person-record-foot .learning-sync-status")).to_have_count(0)
        page.goto(base + "/me")
        expect(page.get_by_role("region", name="Account details").locator(".learning-sync-status")).to_be_visible()
        expect(page.locator(".learning-sync-status")).to_have_count(1)
        page.goto(base + portal["contact"])
        expect(page.locator("#person-attendance-heading, #person-assessments-heading")).to_have_count(0)
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_charts_draw_once(portal, browsers, engine):
    """The course-stacked completions chart grows from its baseline and the finished programmes' attendance meters
    from the left, once each, at the 600ms showcase speed, when first seen."""
    context, base = new_context(browsers(engine), portal, "a", 1440)
    page = context.new_page()
    page.goto(base + "/reports")
    page.get_by_role("link", name=re.compile(r"^(View|Compare) results$")).click()
    expect(page.locator("[data-chart].is-seen")).to_have_count(2)
    settle(page)
    grown = [a for a in page.evaluate("window.__animations") if a["name"] in ("grow-up", "grow-right")]
    assert {a["name"] for a in grown} == {"grow-up", "grow-right"}, grown
    assert all(a["duration"] == 600 for a in grown), "bars did not grow at 600ms"
    finished = page.get_by_role("list", name=re.compile(r"^Finished programmes"))
    assert finished.locator("a.register-row").count() >= 1
    context.close()


@pytest.mark.parametrize("engine,width,javascript", (
    ("chromium", 1440, True), ("webkit", 390, True), ("firefox", 320, False),
))
def test_learner_review_follows_a_sync_to_the_completed_row(portal, browsers, urls, engine, width, javascript):
    browser = browsers(engine)
    context, base = new_context(browser, portal, "a", width, reduced_motion="reduce", javascript=javascript)
    staff, _ = new_context(browser, portal, "staff", 1440, reduced_motion="reduce")
    captures = SCREENSHOTS / f"status-review-{width}"
    captures.mkdir(parents=True, exist_ok=True)
    try:
        page = context.new_page()
        page.goto(base + "/")
        overview_latest = page.locator(".overview-latest-link").first
        expect(overview_latest).to_contain_text("Isla Cole")
        expect(page.locator(".overview-programme .sheet-foot time").first).to_have_attribute("datetime", "2026-10-16")
        page.screenshot(path=captures / "overview-before.png", animations="disabled")
        page.goto(base + "/reports")
        with connect(urls["owner"]) as conn, as_ops(conn):
            first_sync = conn.execute("SELECT synced_at FROM sync_status").fetchone()["synced_at"].isoformat(timespec="seconds")
        latest = page.locator(".report-programme--priority .report-latest-link")
        expect(latest).to_contain_text("Isla Cole")
        expect(latest.locator("time")).to_have_attribute("datetime", "2026-10-16")
        page.screenshot(path=captures / "reports-before.png", animations="disabled")
        page.get_by_role("link", name="Review 7 learners in progress in Accounting Fundamentals 2026").press("Enter")

        roster = page.locator('[aria-labelledby="roster-in-progress"]')
        selected = roster.locator(".learning-roster-row", has_text="Jack Jennings")
        target = selected.get_attribute("id")
        selected.press("Enter")
        learner_url = page.url
        expect(page.get_by_role("heading", level=1)).to_have_text("Jack Jennings")
        expect(page.locator(".learning-selected-enrolment .record-status")).to_have_text("In progress")
        completion = page.get_by_role("region", name="Completion record")
        completion_date = completion.get_by_text("Recorded completion date", exact=True).locator("xpath=ancestor::dt/following-sibling::dd")
        expect(completion_date).to_have_text("Not recorded")
        provider = context.new_page()
        provider_href = page.get_by_role("link", name="Contact Priya Raman").get_attribute("href")
        provider.goto(base + provider_href)
        provider_record = provider.get_by_role("region", name="Your question")
        provider_date = provider_record.get_by_text("Recorded completion date", exact=True).locator("xpath=ancestor::dt/following-sibling::dd")
        expect(provider_date).to_have_text("Not recorded")
        expect(provider_record.locator("dd.status-accent")).to_have_text("In progress")
        expect(provider_record.locator(".learning-sync-time")).to_have_attribute("datetime", first_sync)
        expect(completion.locator(".learning-sync-time")).to_have_count(0)
        account = context.new_page()
        account.goto(base + "/me?from=reports")
        expect(account.locator(".learning-sync-time")).to_have_attribute("datetime", first_sync)
        page.screenshot(path=captures / "learner-before.png", animations="disabled")
        notice = completion.locator("[role=status]")
        page.get_by_role("link", name="Check for updates", exact=True).click()
        expect(notice).to_have_text("")
        if javascript:
            page.evaluate("""() => sessionStorage.setItem('portal-completion-check', JSON.stringify({
                url: location.href + '&other=1', expires: Date.now() + 15000
            }))""")
            page.reload()
            expect(notice).to_have_text("")
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None
            page.route(learner_url, lambda route: route.abort())
            try:
                page.get_by_role("link", name="Check for updates", exact=True).click(timeout=3000)
            except PlaywrightError:
                pass  # Browser engines differ in how an aborted navigation reports the failure.
            page.unroute(learner_url)
            page.goto(learner_url)
            expect(notice).to_have_text("")
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None

        admin = staff.new_page()
        admin.goto(base + "/admin/operations")
        admin.locator("form[action='/admin/simulate-change'] button").click()
        expect(admin.locator("[data-swap='sync-upstream']")).to_contain_text("2")
        admin.locator("form[action='/admin/sync'] button").click()
        expect(admin.locator("[data-swap='sync-applied']")).to_contain_text("2")

        with page.expect_response(lambda response: response.url == learner_url
                                  and response.request.is_navigation_request()) as refreshed:
            page.get_by_role("link", name="Check for updates", exact=True).press("Enter")
        assert refreshed.value.status == 200
        expect(page.locator(".learning-selected-enrolment .record-status")).to_have_text("Completed")
        expect(page.get_by_role("link", name="Check for updates", exact=True)).to_have_count(0)
        with connect(urls["owner"]) as conn, as_ops(conn):
            applied = conn.execute("SELECT synced_at FROM sync_status").fetchone()["synced_at"]
        applied_iso = applied.isoformat(timespec="seconds")
        assert applied_iso >= first_sync
        expect(page.locator(".learning-sync-time")).to_have_count(0)
        account.reload()
        expect(account.locator(".learning-sync-time")).to_have_attribute("datetime", applied_iso)
        expect(completion_date).to_have_text("26 Nov 2026")
        expect(notice).to_have_text("Completion now recorded" if javascript else "")
        if javascript:
            assert page.evaluate("sessionStorage.getItem('portal-completion-check')") is None
            page.screenshot(path=captures / "learner-confirmed.png", animations="disabled")
            page.reload()
            expect(notice).to_have_text("")
        provider.reload()
        expect(provider_date).to_have_text("26 Nov 2026")
        expect(provider_record.locator("dd.status-success")).to_have_text("Completed")
        expect(provider_record.locator(".learning-sync-time")).to_have_attribute("datetime", applied_iso)
        provider.close()
        account.close()
        page.screenshot(path=captures / "learner-after.png", animations="disabled")

        page.get_by_role("link", name="Return to Jack Jennings in Completed", exact=True).press("Enter")
        completed = page.locator(f'[aria-labelledby="roster-completed"] [id="{target}"]')
        expect(completed).to_be_focused()
        expect(completed.locator("time")).to_have_attribute("datetime", "2026-11-26")
        if width <= 390:
            # The group row stays in view on its own words, on an opaque ground nothing shows through.
            sticky = page.locator("#roster-completed")
            expect(sticky).to_contain_text("Completed")
            assert sticky.evaluate("el => getComputedStyle(el).position") == "sticky"
            assert sticky.evaluate("el => getComputedStyle(el).backgroundColor").startswith("rgb(")
        page.screenshot(path=captures / "completed-row.png", animations="disabled")
        page.goto(base + "/reports")
        expect(page.get_by_role("link", name="Review 6 learners in progress in Accounting Fundamentals 2026")).to_be_visible()
        expect(latest).to_contain_text("Jack Jennings")
        expect(latest.locator("time")).to_have_attribute("datetime", "2026-11-26")
        page.screenshot(path=captures / "reports-after.png", animations="disabled")
        latest.press("Enter")
        expect(completed).to_be_focused()
        programme_id = page.url.split("#", 1)[0].rsplit("/", 1)[-1]
        page.goto(base + "/")
        expect(page.get_by_role("link", name="Review 6 learners in progress in Accounting Fundamentals 2026")).to_be_visible()
        expect(overview_latest).to_contain_text("Jack Jennings")
        expect(page.locator(".overview-programme .sheet-foot time").first).to_have_attribute("datetime", "2026-11-26")
        expect(overview_latest).to_have_attribute("href", f"/programmes/{programme_id}?from=overview#{target}")
        page.screenshot(path=captures / "overview-after.png", animations="disabled")
        overview_latest.press("Enter")
        expect(completed).to_be_focused()
        with connect(urls["owner"]) as conn, as_ops(conn):
            conn.execute(
                """UPDATE enrolments SET status = 'completed', completed_on = '2026-11-27'
                   WHERE programme_id = %s AND status = 'in progress'""", [programme_id])
        page.goto(base + "/reports")
        closed = page.locator(".report-programme").filter(
            has=page.get_by_role("heading", name="Accounting Fundamentals 2026", exact=True))
        expect(closed.get_by_role("link", name=re.compile(r"^Review "))).to_have_count(0)
        closed_completion = closed.locator(".report-latest-link")
        expect(closed_completion.locator("time")).to_have_attribute("datetime", "2026-11-27")
        closed_target = closed_completion.get_attribute("href").split("#", 1)[-1]
        closed_completion.press("Enter")
        expect(page.locator(f'[aria-labelledby="roster-completed"] [id="{closed_target}"]')).to_be_focused()
    finally:
        staff.close()
        context.close()
        cli.reset(urls["owner"])


@pytest.mark.parametrize("engine,width", (("chromium", 1440), ("chromium", 955), ("webkit", 390), ("firefox", 320)))
def test_report_check_compares_recorded_completion(portal, browsers, urls, engine, width):
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion="reduce")
    staff, _ = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        check = page.get_by_role("link", name="Check for updates", exact=True)
        assert check.bounding_box()["height"] >= 44
        status = page.locator("[data-report-check-status]")
        role_changes = page.locator("[data-report-role-changes]")
        expect(role_changes).to_be_hidden()
        page.route("**/reports", lambda route: route.abort())
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        expect(page.get_by_role("link", name="Reload Reports")).to_be_visible()
        page.unroute("**/reports")
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(role_changes).to_be_hidden()
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html",
                                                             body="<main>Programme unavailable</main>"))
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        page.unroute("**/reports")
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        if engine == "chromium":
            redirects = []
            page.route("**/sign-in-test", lambda route: redirects.append(route.request.url) or route.abort())
            page.route("**/reports", lambda route: route.fulfill(status=302, headers={"Location": "/sign-in-test"}))
            check.press("Enter")
            expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
            assert redirects == []
            page.unroute("**/reports")
            page.unroute("**/sign-in-test")
            check.press("Enter")
            expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(page.get_by_role("link", name="Show updated report")).to_be_hidden()
        no_script, _ = new_context(browsers(engine), portal, "a", width, javascript=False)
        try:
            fallback = no_script.new_page()
            fallback.goto(base + "/reports")
            for _ in range(2):
                with fallback.expect_navigation():
                    fallback.get_by_role("link", name="Check for updates", exact=True).press("Enter")
                expect(fallback.get_by_role("heading", name="Accounting Fundamentals 2026", exact=True)).to_be_visible()
        finally:
            no_script.close()
        admin = staff.new_page()
        admin.goto(base + "/admin/operations")
        admin.locator("form[action='/admin/simulate-change'] button").click()
        expect(admin.locator("[data-swap='sync-upstream']")).to_contain_text("2")
        admin.locator("form[action='/admin/sync'] button").click()
        expect(admin.locator("[data-swap='sync-applied']")).to_contain_text("2")
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        table = page.get_by_role("table", name=re.compile(r"^Follow-up by role"))
        expect(table).to_be_visible()
        expect(table.get_by_role("columnheader")).to_have_text(["Role", "When opened", "Now"])
        expect(table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Finance Manager")).get_by_role("cell")).to_have_text(["1", "0"])
        recorded = page.get_by_role("link", name="Jack Jennings · completed 26 Nov 2026", exact=True)
        expect(recorded).to_be_visible()
        assert recorded.bounding_box()["height"] >= 44
        recorded_href = recorded.get_attribute("href")
        assert re.search(r"/programmes/[a-f0-9-]+#learner-[a-f0-9-]+$", recorded_href)
        result = context.new_page()
        result.goto(base + recorded_href)
        target = result.locator("#" + recorded_href.split("#", 1)[1])
        expect(target).to_be_focused()
        expect(target).to_contain_text("Jack Jennings")
        expect(target.locator("time")).to_have_attribute("datetime", "2026-11-26")
        result.close()
        previous = page.locator(".report-worklist-person").filter(has_text="Jack Jennings")
        previous_href = previous.get_attribute("href")
        previous.evaluate("link => link.setAttribute('href', '/people/00000000-0000-0000-0000-000000000000')")
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(recorded).to_have_count(0)
        previous.evaluate("(link, href) => link.setAttribute('href', href)", previous_href)
        check.press("Enter")
        expect(recorded).to_be_visible()
        fresh_html = page.request.get(base + "/reports").text()
        invalid_roles = page.evaluate("""html => {
            const document = new DOMParser().parseFromString(html, 'text/html');
            document.querySelector('.report-programme--priority')
              .setAttribute('data-report-role-counts', 'invalid');
            return '<!doctype html>' + document.documentElement.outerHTML;
        }""", fresh_html)
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html", body=invalid_roles))
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(role_changes).to_be_hidden()
        page.unroute("**/reports")
        check.press("Enter")
        expect(table).to_be_visible()

        forged_html = page.evaluate("""html => {
            const document = new DOMParser().parseFromString(html, 'text/html');
            document.querySelector('.report-programme--priority .report-latest-link')
              .setAttribute('href', 'https://example.invalid/record');
            return '<!doctype html>' + document.documentElement.outerHTML;
        }""", fresh_html)
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html", body=forged_html))
        check.press("Enter")
        expect(status).to_have_text("Since opening Reports, completion changed 7 of 14 → 8 of 14.")
        expect(recorded).to_have_count(0)
        page.unroute("**/reports")
        check.press("Enter")
        expect(recorded).to_be_visible()
        expect(page.locator(".report-programme--priority .report-latest-link")).to_contain_text("Isla Cole")
        updated = page.get_by_role("link", name="Show updated report")
        assert updated.bounding_box()["height"] >= 43.95
        assert updated.evaluate("link => link.scrollWidth <= link.clientWidth")
        assert page.evaluate("document.documentElement.scrollWidth") == width
        page.screenshot(path=SCREENSHOTS / f"report-check-{width}-{engine}.png", full_page=True)
        updated.press("Enter")
        expect(page.locator(".report-programme--priority .report-latest-link")).to_contain_text("Jack Jennings")
        expect(role_changes).to_be_hidden()
    finally:
        staff.close()
        context.close()
        cli.reset(urls["owner"])


def test_report_check_shows_role_changes_when_completion_total_is_unchanged(portal, browsers, urls):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce")
    programme_id = "a4c7b49e-8dbb-47a0-891b-424a4e0f7805"
    jack_id = "59bf1b6f-439a-4336-97c1-145dc71506f5"
    femi_id = "e7c99e14-703c-4848-8b7d-359c924db775"
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        check = page.get_by_role("link", name="Check for updates", exact=True)
        role_changes = page.locator("[data-report-role-changes]")
        expect(role_changes).to_be_hidden()

        # Jack finishes and Femi returns to training. The overall completion count stays seven.
        with connect(urls["owner"]) as conn, as_ops(conn):
            updated = conn.execute(
                """UPDATE enrolments SET
                     status = CASE WHEN person_id = %s THEN 'completed' ELSE 'in progress' END,
                     completed_on = CASE WHEN person_id = %s THEN DATE '2026-11-26' ELSE NULL END
                   WHERE programme_id = %s AND person_id IN (%s, %s)""",
                [jack_id, jack_id, programme_id, jack_id, femi_id],
            )
            assert updated.rowcount == 2

        check.press("Enter")
        status = page.locator("[data-report-check-status]")
        expect(status).to_have_text("Overall completion is unchanged. Follow-up changed by role.")
        table = page.get_by_role("table", name=re.compile(r"^Follow-up by role"))
        expect(table).to_be_visible()
        expect(table.get_by_role("columnheader")).to_have_text(["Role", "When opened", "Now"])
        manager = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Finance Manager"))
        trainee = table.get_by_role("row").filter(has=page.get_by_role("rowheader", name="Trainee Solicitor"))
        expect(manager.get_by_role("cell")).to_have_text(["1", "0"])
        expect(trainee.get_by_role("cell")).to_have_text(["0", "1"])
        expect(page.get_by_role("link", name="Show updated report")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == 390

        # A failed retry must not leave an earlier comparison on screen.
        page.route("**/reports", lambda route: route.abort())
        check.press("Enter")
        expect(status).to_have_text("Couldn’t check for updates. Reload Reports to try again.")
        expect(role_changes).to_be_hidden()
        expect(page.locator("[data-report-opened-roles]")).to_be_visible()
        page.unroute("**/reports")
        check.press("Enter")
        expect(table).to_be_visible()

        fresh_html = page.request.get(base + "/reports").text()
        incomplete_html = re.sub(r' data-report-role-counts="[^"]+"', "", fresh_html)
        assert incomplete_html != fresh_html
        page.route("**/reports", lambda route: route.fulfill(status=200, content_type="text/html",
                                                             body=incomplete_html))
        check.press("Enter")
        expect(status).to_have_text("Overall completion is unchanged. Current follow-up counts could not be checked.")
        expect(role_changes).to_be_hidden()
        expect(page.locator("[data-report-opened-roles]")).to_be_visible()
        expect(page.locator("[data-report-opened-figures]")).to_be_visible()
        page.unroute("**/reports")

        page.get_by_role("link", name="Show updated report").press("Enter")
        expect(role_changes).to_be_hidden()
        check.press("Enter")
        expect(status).to_have_text("Completion unchanged since you opened this report")
        expect(role_changes).to_be_hidden()
    finally:
        context.close()
        cli.reset(urls["owner"])


@pytest.mark.parametrize("engine,width,javascript", [(engine, 390, True) for engine in ENGINES] + [("chromium", 320, False)])
@pytest.mark.parametrize("group", ("in-progress", "completed", "direct"))
def test_point_of_contact_returns_to_the_learner(portal, browsers, engine, width, javascript, group):
    """From a learner's Point of contact to the contact page and back, by its back link and by browser Back: the
    learner page comes back at #provider-contact with that link focused (on screen, without JavaScript)."""
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion="reduce", javascript=javascript)
    try:
        page = context.new_page()
        if group == "direct":
            page.goto(base + portal["learner"] + "?view=learners")
        else:
            page.goto(base + "/reports")
            page.locator(f'a[href$="#roster-{group}"]').first.press("Enter")
            page.locator(f'[aria-labelledby="roster-{group}"] a.learning-roster-row').first.press("Enter")
        trigger = page.locator("#provider-contact")
        expect(page.get_by_role("region", name="Point of contact").locator("#provider-contact")).to_have_count(1)
        expect(trigger).to_have_attribute("aria-label", re.compile(r"^Contact \S"))
        return_url = page.url.split("#", 1)[0] + "#provider-contact"
        provider_url = base + trigger.get_attribute("href")
        trigger.press("Enter")
        expect(page).to_have_url(provider_url)
        page.locator("a.back-link").press("Enter")
        expect(page).to_have_url(return_url)
        expect(trigger).to_be_in_viewport()
        if javascript:
            expect(trigger).to_be_focused()

        trigger.press("Enter")
        expect(page).to_have_url(provider_url)
        page.go_back()
        expect(page).to_have_url(return_url)
        expect(trigger).to_be_in_viewport()
        if javascript:
            expect(trigger).to_be_focused()
    finally:
        context.close()
