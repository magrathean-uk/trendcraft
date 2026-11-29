# What it is for: proves the staff Admin page in a browser: who sees it, the contractor word and customer ticks, saving access, and the live updates after a sync.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: the live staff page could break, a second save could overwrite the first, or a member could be shown Admin, and only the browser would show it.

"""What each test here proves, and what an engine cannot do:

- test_staff_see_admin_and_members_do_not.
- test_contractor_word: a contractor holding two customers reads "Contractor" on the line under their name in the
  account menu and on My account, a member does not, and staff see the plain word and a ticked Contractor box beside
  that person's two ticked customers on Admin, every identifier whole on one line (three engines at 1440px).
- test_admin_live_updates (last, because it changes data and resets it): assigning moves a row from "Waiting for
  access" to "With access", "Simulate a change" and "Update now" swap to the activity bar and bring the page up
  to date in place (the side panel's sync time with them), a new audit row slides in at the top
  on its own while the page is open, and the page after a sync (snapshot 2) still has no clipped or shortened text.
"""

import urllib.error
import urllib.request
import uuid

import pytest
from playwright.sync_api import expect

from app import cli, db, identity
from tests.browser.conftest import ALLOWED_TENANT, ENGINES, record_user, SCREENSHOTS
from tests.browser.probes import CLIPPED_TEXT, disallowed_animations, new_context, ONE_LINE_IDS, settle, SETTLED
from tests.conftest import as_ops, connect


@pytest.mark.parametrize("engine", ENGINES)
def test_staff_see_admin_and_members_do_not(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    page.goto(base + "/")
    assert page.locator(".sidebar a[href='/admin']").is_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator(".account-button-compact").click()
    page.wait_for_timeout(400)
    assert page.locator("#account-popover a[href='/admin']").is_visible()
    page.screenshot(path=SCREENSHOTS / f"popover-staff-390-light-{engine}.png")
    context.close()
    context, base = new_context(browsers(engine), portal, "a", 1440)
    page = context.new_page()
    page.goto(base + "/")
    assert page.locator(".sidebar a[href='/admin']").count() == 0
    assert page.goto(base + "/admin").status == 404
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_contractor_word(portal, browsers, engine, customers):
    for who, line in (("contractor", "Contractor"), ("a", "Customer member")):
        context, base = new_context(browsers(engine), portal, who, 1440)
        page = context.new_page()
        page.goto(base + "/")
        page.locator(".account-button-wide").click()
        name, role = page.locator("#account-popover .menu-name"), page.locator("#account-popover .menu-role")
        expect(role).to_have_text(line)
        name_box, role_box = name.bounding_box(), role.bounding_box()
        assert role_box["y"] > name_box["y"] + name_box["height"] / 2 and abs(role_box["x"] - name_box["x"]) < 1, \
            "the word sits on the line under the name, at its left edge"
        assert page.evaluate(CLIPPED_TEXT) == []
        page.goto(base + "/me")
        expect(page.get_by_role("heading", level=1)).to_have_text("My account")
        access = page.get_by_role("region", name="Account details").locator("dt:has(span:text-is('Access')) + dd")
        expect(access).to_have_text(line)
        assert ("Contractor" in page.locator("body").inner_text()) is (who == "contractor")
        context.close()
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    page.goto(base + "/admin")
    row = page.locator("#members .access-row", has_text=portal["object_ids"]["contractor"])
    expect(row.locator(".access-kind")).to_have_text("Contractor")
    assert row.locator(".access-kind").evaluate("el => getComputedStyle(el).color") == \
        page.locator("body").evaluate("el => getComputedStyle(el).color"), "the word is plain text, no colour"
    expect(row.locator("input[name='kind']")).to_be_checked()
    ticked = row.locator("input[name='customer_id']:checked")
    assert sorted(ticked.evaluate_all("els => els.map(e => e.value)")) == sorted([str(customers["A"]), str(customers["B"])])
    row.locator("details.access-details summary").click()
    expect(row.get_by_text(portal["object_ids"]["contractor"], exact=True)).to_be_visible()
    expect(row.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
    assert row.evaluate(ONE_LINE_IDS) == [1, 1], "the object and tenant IDs each stay whole on one line"
    member = page.locator("#members .access-row", has_text=portal["object_ids"]["a"])
    expect(member.locator(".access-kind")).to_have_count(0)
    expect(member.locator("input[name='kind']")).not_to_be_checked()
    assert page.evaluate(CLIPPED_TEXT) == []
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("javascript", (False, True))
def test_admin_access_details_are_independent_and_keyboard_accessible(portal, browsers, engine, javascript):
    context, base = new_context(browsers(engine), portal, "staff", 1440, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        waiting = page.locator("[data-live='pending'] > .access-row", has_text=portal["object_ids"]["newcomer"])
        member = page.locator("[data-live='members'] > .access-row", has_text=portal["object_ids"]["a"])
        for row, who in ((waiting, "newcomer"), (member, "a")):
            details = row.locator("details.access-details")
            summary = details.locator("summary")
            expect(summary).to_have_text("Details")
            expect(details).not_to_have_attribute("open", "")
            expect(row.get_by_text(portal["object_ids"][who], exact=True)).to_be_hidden()
            expect(row.get_by_text(ALLOWED_TENANT, exact=True)).to_be_hidden()

        waiting.locator("summary").focus()
        waiting.locator("summary").press("Enter")
        expect(waiting.locator("details.access-details")).to_have_attribute("open", "")
        expect(waiting.get_by_text(portal["object_ids"]["newcomer"], exact=True)).to_be_visible()
        expect(waiting.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
        expect(member.locator("details.access-details")).not_to_have_attribute("open", "")
        member.locator("summary").click()
        expect(member.get_by_text(portal["object_ids"]["a"], exact=True)).to_be_visible()
        expect(member.get_by_text(ALLOWED_TENANT, exact=True)).to_be_visible()
        waiting.locator("summary").press("Enter")
        expect(waiting.locator("details.access-details")).not_to_have_attribute("open", "")
        expect(member.locator("details.access-details")).to_have_attribute("open", "")
    finally:
        context.close()


@pytest.mark.parametrize("engine", ("chromium", "webkit", "firefox"))
def test_admin_live_updates(portal, browsers, urls, customers, engine):
    """Changes data, so it runs last and puts snapshot 1 back afterwards."""
    newcomer = str(uuid.uuid4())
    user_id = str(record_user(ALLOWED_TENANT, newcomer))
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    try:
        page.goto(base + "/admin")
        settle(page)
        page.evaluate("window.__watchMore(15000)")

        # Assign: the row leaves "Waiting for access" and arrives in "With access".
        row = f"[data-key='{user_id}']"
        assert page.locator(f"[data-live='pending'] > {row}").count() == 1
        page.locator(f"[data-live='pending'] > {row} select").select_option(str(customers["B"]))
        page.locator(f"[data-live='pending'] > {row} button").click()
        page.wait_for_selector(f"[data-live='members'] > {row}", timeout=5000)
        assert page.locator(f"[data-live='pending'] > {row}").count() == 0
        member = page.locator(f"[data-live='members'] > {row}")
        expect(member.locator("details.access-details")).not_to_have_attribute("open", "")
        member.locator("summary").click()
        member.locator("input[name='kind']").check()
        member.evaluate("el => window.__savedAccessRow = el")
        member.get_by_role("button", name=f"Save access for object ID {newcomer}").click()
        page.wait_for_function("key => document.querySelector(`[data-live='members'] > [data-key='${key}']`) !== window.__savedAccessRow", arg=user_id, timeout=5000)
        expect(member.locator("details.access-details")).to_have_attribute("open", "")
        expect(member.get_by_text(newcomer, exact=True)).to_be_visible()
        expect(member.locator("input[name='kind']")).to_be_checked()
        page.wait_for_timeout(500)
        travelled = [a for a in page.evaluate("window.__animations") if a["name"] == "transform" and "live" in a["target"]]
        assert travelled, "the assigned row did not travel to its new place"

        # Simulate, then Sync now: busy bar, then the page updates in place.
        page.locator("form[action='/admin/simulate-change'] button").click()
        page.wait_for_function("() => document.querySelector(\"[data-swap='sync-upstream']\").textContent.includes('2')")
        sync_button = page.locator("form[action='/admin/sync'] button")
        side_time = page.locator("[data-swap='sync-updated'] time.age")
        side_before = side_time.get_attribute("datetime")
        page.wait_for_timeout(1100)  # stamps are to the second: make sure the sync's is a later one
        sync_button.click()
        assert "is-busy" in sync_button.get_attribute("class")
        page.wait_for_function("() => document.querySelector(\"[data-swap='sync-applied']\").textContent.includes('2')",
                               timeout=8000)
        page.wait_for_timeout(200)
        assert "is-busy" not in sync_button.get_attribute("class")
        assert page.locator("[data-live='sync-counts'] > .live-flash").count() >= 1, "changed counts did not flash"
        assert page.locator("[data-live='sync-changes'] > .live-arrive").count() >= 1, "new changes did not slide in"
        assert page.locator("[data-swap='sync-updated'].swap-in").count() == 1, "the Updated stamp was not replaced"
        assert side_time.get_attribute("datetime") > side_before, "the sync time did not advance"
        assert page.locator("[data-live='audit'] > [data-key] .audit-event").first.inner_text() == "Data update"

        # The audit list fills itself: another visitor's refusal arrives at the top within a few seconds.
        refused = urllib.request.Request(portal["url"] + "/", headers={"Cookie": f"{identity.LOCAL_COOKIE}=outsider"})
        with pytest.raises(urllib.error.HTTPError) as reply:
            urllib.request.urlopen(refused)
        assert reply.value.code == 403
        page.wait_for_function("() => document.querySelector(\"[data-live='audit'] > [data-key]\").textContent.includes('Tenant refused')",
                               timeout=12000)
        assert "live-arrive" in page.locator("[data-live='audit'] > [data-key]").first.get_attribute("class")
        assert disallowed_animations(page.evaluate("window.__animations")) == []
        # The newest row is still sliding in when it is first seen; photograph the list at rest.
        page.wait_for_function(SETTLED, timeout=5000)
        page.screenshot(path=SCREENSHOTS / f"admin-after-sync-1440-light-{engine}.png", full_page=True)
        assert page.evaluate(CLIPPED_TEXT) == [], "text on the staff page after a sync is clipped or shortened"
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(200)
        page.screenshot(path=SCREENSHOTS / f"admin-after-sync-390-light-{engine}.png", full_page=True)
        assert page.evaluate(CLIPPED_TEXT) == [], "text on the staff page after a sync is clipped on a phone"
    finally:
        context.close()
        cli.reset(urls["owner"])


@pytest.mark.parametrize("engine", ENGINES)
def test_admin_waits_for_a_save_before_accepting_another(portal, browsers, urls, customers, engine):
    object_id = str(uuid.uuid4())
    user_id = record_user(ALLOWED_TENANT, object_id)
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    context.add_init_script("""(() => {
        const send = window.fetch.bind(window);
        window.adminPosts = 0;
        const held = new Promise(resolve => { window.releaseAdminSave = resolve; });
        window.fetch = (url, options) => {
            if (String(url).endsWith('/admin/access') && options?.method === 'POST') {
                window.adminPosts += 1;
                return held.then(() => send(url, options));
            }
            return send(url, options);
        };
    })();""")
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        row = page.locator("#members .access-row", has_text=object_id)
        choice = row.locator(f"input[name='customer_id'][value='{customers['B']}']")
        save = row.get_by_role("button", name=f"Save access for object ID {object_id}")
        choice.check()
        save.click()
        row.locator("form").evaluate("(form) => form.requestSubmit()")
        assert page.evaluate("window.adminPosts") == 1
        expect(choice).to_be_disabled()
        expect(save).to_be_disabled()
        page.evaluate("window.releaseAdminSave()")
        expect(save).to_be_enabled()
        page.reload()
        expect(choice).to_be_checked()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id)


@pytest.mark.parametrize("engine", ENGINES)
def test_an_admin_save_keeps_the_focus_and_other_rows_unsaved_ticks(portal, browsers, urls, customers, engine):
    """Saving one row from the keyboard leaves the focus on that row's Save button, even when the row is drawn again,
    and a tick not yet saved in another row is still there afterwards (and still unsaved)."""
    saved_object, other_object = str(uuid.uuid4()), str(uuid.uuid4())
    saved_user, other_user = record_user(ALLOWED_TENANT, saved_object), record_user(ALLOWED_TENANT, other_object)
    with connect(urls["owner"]) as conn, as_ops(conn):
        for user_id in (saved_user, other_user):
            db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        settle(page)
        saved = page.locator("#members .access-row", has_text=saved_object)
        other = page.locator("#members .access-row", has_text=other_object)
        unsaved = other.locator(f"input[name='customer_id'][value='{customers['B']}']")
        unsaved.check()
        saved.locator("input[name='kind']").check()  # the role line changes, so the saved row is drawn again
        save = saved.get_by_role("button", name=f"Save access for object ID {saved_object}")
        save.focus()
        page.keyboard.press("Enter")
        expect(saved.locator(".access-kind")).to_have_text("Contractor")
        expect(saved.locator("input[name='kind']")).to_be_enabled()
        focused = page.evaluate("""() => { const el = document.activeElement;
            return [el.tagName, el.getAttribute('type'), el.closest('[data-key]')?.getAttribute('data-key')]; }""")
        assert focused == ["BUTTON", "submit", str(saved_user)], focused
        expect(unsaved).to_be_checked()
        page.reload()
        expect(page.locator("#members .access-row", has_text=other_object)
               .locator(f"input[name='customer_id'][value='{customers['B']}']")).not_to_be_checked()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            for user_id in (saved_user, other_user):
                db.remove_membership(conn, user_id)
            db.set_user_kind(conn, saved_user, "member")


@pytest.mark.parametrize("engine", ENGINES)
def test_an_admin_save_with_an_unknown_outcome_is_never_sent_again(portal, browsers, urls, customers, engine):
    object_id = str(uuid.uuid4())
    user_id = record_user(ALLOWED_TENANT, object_id)
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    posts = []

    def committed_but_lost(route):
        # The first save reaches the server and commits, but the browser never hears back. Any later one goes through.
        posts.append(route.request.method)
        if len(posts) > 1:
            route.continue_()
            return
        route.fetch()
        route.abort()

    try:
        page = context.new_page()
        page.goto(base + "/admin")
        settle(page)
        page.route(base + "/admin/access", committed_but_lost)
        row = page.locator("#members .access-row", has_text=object_id)
        row.locator(f"input[name='customer_id'][value='{customers['B']}']").check()
        with page.expect_navigation(url=base + "/admin"):
            row.get_by_role("button", name=f"Save access for object ID {object_id}").click()
        settle(page)
        assert posts == ["POST"], "the save was sent again by itself"
        row = page.locator("#members .access-row", has_text=object_id)
        expect(row.locator(f"input[name='customer_id'][value='{customers['B']}']")).to_be_checked()
        expect(page.locator("[data-admin-unconfirmed]")).to_be_visible()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id)
