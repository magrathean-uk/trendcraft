# What it is for: proves the account menu and the My account page: keyboard use, private identifiers, the copy button for support details and the photo fallback.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: the account menu could stop working from the keyboard, show an identifier it should hide, or break when the photo does not load.

"""What each test here proves, and what an engine cannot do:

- test_account_menu: the account menu and account page support keyboard navigation and keep identifiers private.
"""

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ALLOWED_TENANT, ENGINES, PEOPLE
from tests.browser.probes import CLIPPED_TEXT, disallowed_animations, new_context, settle


@pytest.mark.parametrize("width", (390, 1440))
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("who", ("a", "staff", "staff_only", "newcomer"))
def test_account_menu(portal, browsers, engine, width, who):
    context, base = new_context(browsers(engine), portal, who, width, cookies={"theme": "dark"})
    page = context.new_page()
    page.goto(base + ("/admin" if who in ("staff", "staff_only") else "/orders"))
    if who == "newcomer":
        page.get_by_role("link", name="My account").click()
        page.wait_for_url("**/me")
    settle(page)
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"  # the stored choice, read by the server
    assert page.locator("footer").count() == 0
    button = page.locator(".account-button-compact" if width < 768 else ".account-button-wide")
    button.focus()
    page.keyboard.press("Enter")
    menu = page.locator("#account-popover")
    account = menu.get_by_role("link", name="My account", exact=False)
    assert menu.get_attribute("inert") is None
    assert button.get_attribute("aria-expanded") == "true"
    assert account.evaluate("el => document.activeElement === el")
    facts = menu.inner_text()
    assert ALLOWED_TENANT not in facts and portal["object_ids"][who] not in facts
    assert "Appearance" not in facts and "Who am I" not in facts
    assert page.evaluate(CLIPPED_TEXT) == []
    page.keyboard.press("Escape")
    assert menu.get_attribute("inert") == ""
    assert button.evaluate("el => document.activeElement === el")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    # Opened from a section, My account keeps it; the newcomer opened it from the not-assigned page, which is in none.
    section = "admin" if who in ("staff", "staff_only") else None if who == "newcomer" else "orders"
    from_section = "?from=" + section if section else ""
    page.wait_for_url("**/me" + from_section)
    expect(page.get_by_role("heading", level=1)).to_have_text("My account")
    if who in ("newcomer", "staff_only"):
        assert page.locator(".tabbar, .sidebar-list a[href='/orders']").count() == 0
    assert page.get_by_role("region", name="Account details").get_by_text(PEOPLE[who], exact=True).is_visible()
    support = page.locator(".service-account-identifiers")
    tenant = support.get_by_text(ALLOWED_TENANT)
    expect(tenant).to_have_count(1)
    expect(tenant).to_be_hidden()
    support.locator("summary").click()
    expect(support).to_have_attribute("open", "")
    expect(tenant).to_be_visible()
    for label, path in (("Privacy", "/privacy"), ("FAQ", "/faq")):
        page.get_by_role("link", name=label).click()
        page.wait_for_url("**" + path + "?from=account" + ("&section=" + section if section else ""))
        page.get_by_role("link", name="My account").click()
        page.wait_for_url("**/me" + from_section)
        expect(page.get_by_role("heading", level=1)).to_have_text("My account")
    assert disallowed_animations(page.evaluate("window.__animations")) == []
    context.close()


def test_account_support_details_copy_and_fallback(portal, browsers):
    context, base = new_context(browsers("chromium"), portal, "a", 390)
    try:
        page = context.new_page()
        page.add_init_script("""Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
          writeText: text => { window.copiedSupport = text; return Promise.resolve(); }
        }});""")
        page.goto(base + "/me")
        support = page.locator(".service-account-identifiers")
        copy = support.get_by_role("button", name="Copy support details", include_hidden=True)
        expect(copy).to_be_hidden()
        assert page.evaluate("window.copiedSupport") is None
        support.locator("summary").click()
        copy.click()
        expect(support.get_by_role("status")).to_have_text("Support details copied.")
        assert page.evaluate("window.copiedSupport") == (
            f"Organisation ID: {ALLOWED_TENANT}\nAccount ID: {portal['object_ids']['a']}"
        )
        page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('denied')); }")
        copy.click()
        expect(support.get_by_role("status")).to_contain_text("Select the details above")
        page.evaluate("Object.defineProperty(navigator, 'clipboard', { value: undefined })")
        copy.click()
        expect(support.get_by_role("status")).to_contain_text("Select the details above")
        support.locator("summary").click()
        expect(copy).to_be_hidden()
    finally:
        context.close()

    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce", javascript=False)
    try:
        page = context.new_page()
        page.goto(base + "/me")
        support = page.locator(".service-account-identifiers")
        support.locator("summary").click()
        expect(support.get_by_text(ALLOWED_TENANT)).to_be_visible()
        expect(support.locator("[data-copy-support]")).to_be_hidden()
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_account_photo_load_keeps_the_fallback_safe(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        photo = '<img class="account-avatar-photo" src="/photo-fixture" alt="" hidden>'
        fallback = '<span class="account-avatar-fallback">M</span>'
        missing_photo = photo.replace("/photo-fixture", "/missing-photo-fixture")
        avatars = (
            f'<div id="loaded-avatar">{fallback}{photo}</div>'
            f'<div id="broken-avatar">{fallback}{missing_photo}</div>'
            f'<div id="standalone-avatar">{photo}</div>'
        )

        def add_avatars(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace("</main>", avatars + "</main>", 1))

        page.route(base + "/me", add_avatars)
        page.route(base + "/photo-fixture", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>',
        ))
        page.route(base + "/missing-photo-fixture", lambda route: route.fulfill(status=404))
        page.goto(base + "/me")
        expect(page.locator("#loaded-avatar img")).to_be_visible()
        expect(page.locator("#loaded-avatar .account-avatar-fallback")).to_be_hidden()
        expect(page.locator("#broken-avatar img")).to_be_hidden()
        expect(page.locator("#broken-avatar .account-avatar-fallback")).to_be_visible()
        expect(page.locator("#standalone-avatar img")).to_be_visible()
        assert not errors
    finally:
        context.close()
