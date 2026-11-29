# What it is for: proves the account menu and the My account page: keyboard use, private identifiers, the copy button for support details and the photo fallback.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: the account menu could stop working from the keyboard, show an identifier it should hide, break when the photo does not load, or flash the initial before the photo on every page.

"""What each test here proves, and what an engine cannot do:

- test_account_menu: the account menu and account page support keyboard navigation and keep identifiers private.
- test_account_photo_lies_over_a_clean_initial: a loaded photo covers the initial; a missing one leaves exactly the
  initial, with no broken-image mark.
- test_account_photo_is_kept_and_painted_at_once_on_the_next_page: with the first photo answer held back, the next page
  (reached through the page transition) has the photo ready at its first frame and does not ask the server again.
"""

import http.client
import http.server
import threading
import time
import urllib.parse

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ALLOWED_TENANT, ENGINES, PEOPLE
from tests.browser.probes import CLIPPED_TEXT, RESTORE, SHOWN, disallowed_animations, new_context, settle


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
def test_account_photo_lies_over_a_clean_initial(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        # Use a solid shape so font antialiasing cannot affect the comparison.
        fallback = '<span class="account-avatar-fallback" style="width:8px;height:8px;background:currentColor"></span>'

        def avatar(name, photo):
            layer = f'<span class="account-avatar-photo" style="--photo: url({photo})"></span>' if photo else ""
            return f'<div><span class="avatar account-avatar" id="{name}">{fallback}{layer}</span></div>'

        avatars = (avatar("initial-only", None) + avatar("loaded", "/photo-fixture") + avatar("missing", "/missing-photo")
                   + avatar("see-through", "/see-through-photo") + avatar("see-through-alone", "/see-through-photo"))

        def add_avatars(route):
            response = route.fetch()
            route.fulfill(response=response, body=response.text().replace("</main>", avatars + "</main>", 1))

        page.route(base + "/me", add_avatars)
        page.route(base + "/photo-fixture", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><rect width="16" height="16" fill="#c05030"/></svg>',
        ))
        page.route(base + "/missing-photo", lambda route: route.fulfill(status=404))
        # Even a faint photo needs a fully opaque ground behind it.
        page.route(base + "/see-through-photo", lambda route: route.fulfill(
            content_type="image/svg+xml",
            body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"><circle cx="8" cy="8" r="2" fill="#c05030" opacity=".25"/></svg>',
        ))
        page.goto(base + "/me")
        page.wait_for_load_state("load")

        def centre(name):
            disc = page.locator(name)
            disc.scroll_into_view_if_needed()
            box = disc.bounding_box()
            return page.screenshot(clip={"x": round(box["x"]) + 8, "y": round(box["y"]) + 8, "width": 16, "height": 16})

        initial = centre("#initial-only")
        # A photo that never arrives paints nothing: the disc is exactly the initial, with no broken-image mark.
        assert centre("#missing") == initial
        assert centre("#loaded") != initial
        # The transparent part of a photo shows its solid ground, never the initial: the same photo over no initial
        # at all paints exactly the same.
        page.locator("#see-through-alone .account-avatar-fallback").evaluate("node => node.style.visibility = 'hidden'")
        assert centre("#see-through") == centre("#see-through-alone")
        assert centre("#see-through") != initial
        assert not errors
    finally:
        context.close()


def delaying_proxy(target):
    """A plain proxy in front of the portal that holds back the first /me/photo answer and lists every photo request
    that reaches the server (a browser reports its own cache hits as requests, so they are counted here instead)."""
    upstream = urllib.parse.urlsplit(target)
    photo_requests = []

    class Forward(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/me/photo"):
                photo_requests.append(self.path)
                if len(photo_requests) == 1:
                    time.sleep(1.5)
            connection = http.client.HTTPConnection(upstream.hostname, upstream.port, timeout=10)
            connection.request("GET", self.path, headers={name: value for name, value in self.headers.items()
                                                         if name.lower() != "host"})
            reply = connection.getresponse()
            body = reply.read()
            connection.close()
            self.send_response_only(reply.status)
            for name, value in reply.getheaders():
                if name.lower() not in ("connection", "transfer-encoding", "content-length"):
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Forward)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", photo_requests


# Just before the first frame of My account: whether the photo layer's picture is ready to paint.
PHOTO_AT_FIRST_FRAME = """
if (location.pathname === "/me") requestAnimationFrame(() => {
  const layer = document.querySelector(".account-avatar-photo");
  const address = layer ? getComputedStyle(layer).backgroundImage.replace(/^url\\("?|"?\\)$/g, "") : "";
  const probe = new Image();
  probe.src = address;
  window.photoAtFirstFrame = {address, width: probe.naturalWidth, ready: probe.complete && probe.naturalWidth > 0};
});
"""


@pytest.mark.parametrize("engine", ENGINES)
def test_account_photo_is_kept_and_painted_at_once_on_the_next_page(portal, browsers, engine):
    server, base, photo_requests = delaying_proxy(portal["url"])
    context, _ = new_context(browsers(engine), portal, "staff_only", 1440)
    try:
        context.add_init_script(PHOTO_AT_FIRST_FRAME)
        page = context.new_page()
        page.goto(base + "/admin")
        page.wait_for_load_state("load")
        assert len(photo_requests) == 1
        page.locator(".account-button-wide").click()
        page.locator("#account-popover").get_by_role("link", name="My account").click()
        page.wait_for_url(lambda url: urllib.parse.urlsplit(url).path == "/me")
        page.wait_for_function("() => window.photoAtFirstFrame !== undefined")
        first_frame = page.evaluate("window.photoAtFirstFrame")
        assert urllib.parse.urlsplit(first_frame["address"]).path == "/me/photo"
        assert first_frame["ready"], first_frame
        assert len(photo_requests) == 1, "the next page asked the server for the photo again"

        # A different session in the same browser must never paint the first person's cached photo.
        page.goto(base + "/local/switch/photo_peer")
        page.goto(base + "/me")
        page.wait_for_function("() => window.photoAtFirstFrame !== undefined")
        second_frame = page.evaluate("window.photoAtFirstFrame")
        assert second_frame["width"] != first_frame["width"], photo_requests
        assert second_frame["address"] != first_frame["address"]
        second_width = page.evaluate("""async () => {
            const photo = new Image();
            photo.src = window.photoAtFirstFrame.address;
            await photo.decode();
            return photo.naturalWidth;
        }""")
        assert second_width == 180
        assert len(photo_requests) == 2
    finally:
        context.close()
        server.shutdown()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("old_user", ("photo_peer", "staff_only"))
def test_a_restored_page_cannot_show_the_previous_accounts_photo(portal, browsers, engine, old_user):
    context, base = new_context(browsers(engine), portal, old_user, 1440)
    try:
        page = context.new_page()
        page.goto(base + "/me")
        expect(page.locator(".account-name .account-avatar-photo")).to_be_visible()
        if old_user == "photo_peer":
            assert page.locator("body").get_attribute("data-customer")
        page.evaluate(RESTORE, False)
        assert not page.evaluate(SHOWN), "a cached photo-bearing page must stay hidden until confirmed"
        context.add_cookies([{"name": "portal_local_user", "value": "a", "url": base}])
        with page.expect_navigation(timeout=5000):
            page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        expect(page.locator(".account-name")).to_contain_text(PEOPLE["a"])
        expect(page.locator(".account-avatar-photo")).to_have_count(0)
        assert page.evaluate(SHOWN)
    finally:
        context.close()
