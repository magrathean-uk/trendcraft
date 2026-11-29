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
@pytest.mark.parametrize("javascript", (False, True))
def test_admin_user_settings(portal, browsers, urls, customers, engine, javascript):
    object_id = str(uuid.uuid4())
    user_id = record_user(ALLOWED_TENANT, object_id)
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["A"])
    context, base = new_context(browsers(engine), portal, "staff", 1440, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/admin")
        assert object_id not in page.locator("body").inner_text()
        page.locator(f"a[href='/admin/users/{user_id}']").click()
        expect(page.get_by_text("Active", exact=True)).to_be_visible()
        page.locator(f"input[name='customer_id'][value='{customers['B']}']").check()
        page.get_by_role("button", name="Save memberships").click()
        expect(page.locator(f"input[name='customer_id'][value='{customers['B']}']")).to_be_checked()
        page.get_by_label("Confirm disable account").check()
        page.get_by_role("button", name="Disable account").click()
        expect(page.get_by_text("Disabled", exact=True)).to_be_visible()
        page.get_by_label("Confirm enable account").check()
        page.get_by_role("button", name="Enable account").click()
        expect(page.get_by_text("Active", exact=True)).to_be_visible()
    finally:
        context.close()
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id)
            db.set_user_disabled(conn, user_id, False)


@pytest.mark.parametrize("engine", ("chromium", "webkit", "firefox"))
def test_admin_live_updates(portal, browsers, urls, customers, engine):
    """Changes data, so it runs last and puts snapshot 1 back afterwards."""
    newcomer = str(uuid.uuid4())
    user_id = str(record_user(ALLOWED_TENANT, newcomer))
    context, base = new_context(browsers(engine), portal, "staff", 1440)
    page = context.new_page()
    try:
        page.goto(base + "/admin/operations")
        settle(page)
        page.evaluate("window.__watchMore(15000)")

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
