# What it is for: proves the light and dark themes (first paint, the stored choice, text under the tab bar), the page-to-page fade, the square tick boxes and the shared hover feedback.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a dark-mode flash, a theme that is not remembered, a page change without its fade or a control without hover feedback would go unnoticed.

"""What each test here proves, and what an engine cannot do:

- test_first_paint_follows_the_stored_theme: with the stylesheets held back, a stored dark choice paints dark at
  once, and with nothing stored the page is light even when the system is dark.
- test_theme_control_switches_and_is_remembered: the Dark mode setting in My account is remembered.
- test_page_transitions_run_both_ways: tab switches, record links and Back use the same cross-document fade.
  Firefox 142 has no cross-document view transitions, so it navigates plainly and is skipped.
- test_every_choice_is_a_square_tick_box: each checkbox is square, inside a 44px label, and the exercise shows one
  selected answer at a time (three engines).
"""

import base64
import json

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ENGINES, REPO, THEMES
from tests.browser.probes import disallowed_animations, HOVER_SURFACE, new_context, settle, TICK_BOXES


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("case", ("cookie-dark", "nothing-stored"))
def test_first_paint_follows_the_stored_theme(portal, browsers, engine, case):
    """Light is the default even when the system is dark; a stored dark choice paints dark before any stylesheet."""
    if case == "cookie-dark":
        context, base = new_context(browsers(engine), portal, "a", 390, "light", cookies={"theme": "dark"})
    else:
        context, base = new_context(browsers(engine), portal, "a", 390, "dark", cookies={"theme": "unset"})
    try:
        page = context.new_page()

        def is_stylesheet(url):
            return url.split("?", 1)[0].endswith(".css")

        def withhold_stylesheet(route):
            route.fulfill(content_type="text/css", body="")

        # An empty response lets every engine capture the page without waiting for CSS or fonts.
        page.route(is_stylesheet, withhold_stylesheet)
        page.goto(base + "/")
        # Sample the viewport canvas above the unstyled body, inside the device-resolution edge.
        # Device-scaled WebKit captures can lighten the outermost pixel.
        shot = page.screenshot(clip={"x": 16, "y": 4, "width": 4, "height": 4}, timeout=5000)
        assert first_pixel_is_dark(shot) == (case == "cookie-dark"), "first paint did not follow the stored theme"

        page.unroute(is_stylesheet, withhold_stylesheet)
        page.reload()
        assert is_dark(page.evaluate("getComputedStyle(document.documentElement).backgroundColor")) == (case == "cookie-dark")
        expected = "dark" if case == "cookie-dark" else "light"
        assert page.evaluate("document.documentElement.dataset.theme") == expected
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_theme_control_switches_and_is_remembered(portal, browsers, engine):
    """My account is the only place to change the theme, and the choice follows navigation."""
    context, base = new_context(browsers(engine), portal, "a", 1440, "light", reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
        page.locator(".account-button-wide").click()
        page.locator("#account-popover .menu-head").click()
        page.wait_for_url("**/me?from=orders")
        appearance = page.get_by_role("region", name="Appearance", exact=True)
        expect(appearance.get_by_text("Dark mode", exact=True)).to_be_visible()
        switch = appearance.get_by_role("switch", name="Dark mode")
        expect(page.locator("[data-theme-toggle]")).to_have_count(1)
        assert switch.bounding_box()["height"] >= 43.95
        expect(switch).to_have_attribute("aria-checked", "false")
        # Delay a transition callback until two clicks have selected dark, then light again.
        # The delayed callback must apply the latest selection rather than the old one.
        rapid = page.evaluate("""() => {
          const original = document.startViewTransition;
          const callbacks = [];
          document.startViewTransition = callback => { callbacks.push(callback); };
          const button = document.querySelector('main [data-theme-toggle]');
          button.click();
          button.click();
          callbacks.forEach(callback => callback());
          document.startViewTransition = original;
          return {
            callbacks: callbacks.length,
            theme: document.documentElement.dataset.theme,
            controls: [...document.querySelectorAll('[data-theme-toggle]')].map(item => item.getAttribute('aria-checked')),
            cookie: document.cookie.split('; ').find(item => item.startsWith('theme=')),
            scheme: document.querySelector('meta[name="color-scheme"]').content,
            colour: document.querySelector('meta[name="theme-color"]').content,
            expectedColour: getComputedStyle(document.documentElement).getPropertyValue('--chrome-light').trim(),
          };
        }""")
        assert rapid["callbacks"] == 1
        assert rapid["theme"] == rapid["scheme"] == "light"
        assert rapid["controls"] and all(value == "false" for value in rapid["controls"])
        assert rapid["cookie"] == "theme=light"
        assert rapid["colour"] == rapid["expectedColour"]
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        expect(page.locator("html")).to_have_attribute("data-theme", "dark")  # applied as the crossfade runs
        page.goto(base + "/")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert is_dark(page.evaluate("getComputedStyle(document.querySelector('.worksheet')).backgroundColor"))
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
        page.goto(base + "/me")
        expect(switch).to_have_attribute("aria-checked", "true")
        switch.focus()
        page.keyboard.press("Space")
        expect(switch).to_have_attribute("aria-checked", "false")
        page.goto(base + "/me")
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
    finally:
        context.close()
    phone, base = new_context(browsers(engine), portal, "a", 390, "light", reduced_motion="reduce")
    try:
        page = phone.new_page()
        page.goto(base + "/me")
        appearance = page.get_by_role("region", name="Appearance", exact=True)
        switch = appearance.get_by_role("switch", name="Dark mode")
        expect(switch).to_be_visible()
        expect(page.locator("[data-theme-toggle]")).to_have_count(1)
        assert switch.bounding_box()["height"] >= 43.95
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        page.goto(base + "/orders")
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        expect(page.locator("[data-theme-toggle]")).to_have_count(0)
    finally:
        phone.close()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("engine", ENGINES)
def test_text_under_the_tab_bar_cannot_be_read(portal, browsers, engine, theme):
    """The frosted bar should hide high-contrast detail scrolling under it in either appearance."""
    # The page's Content-Security-Policy allows images from the site only; the test decodes its own data: screenshots in the page.
    context, base = new_context(browsers(engine), portal, "a", 390, theme, reduced_motion="reduce", bypass_csp=True)
    try:
        page = context.new_page()
        page.goto(base + "/")
        settle(page)
        tabbar = page.locator(".tabbar")
        tabbar.evaluate('''bar => {
            const backing = document.createElement('div');
            backing.id = 'tabbar-detail-sample';
            backing.style.cssText = 'position:fixed; inset:auto 0 0; height:180px; pointer-events:none';
            bar.before(backing);
        }''')
        box = tabbar.bounding_box()
        clip = dict(x=32, y=box["y"] + 8, width=326, height=box["height"] - 16)
        samples = []
        for backing in (
            "repeating-linear-gradient(90deg, black 0 3px, white 3px 6px)",
            "repeating-linear-gradient(90deg, white 0 3px, black 3px 6px)",
        ):
            page.locator("#tabbar-detail-sample").evaluate("(element, colour) => element.style.background = colour", backing)
            samples.append(base64.b64encode(page.screenshot(clip=clip)).decode())
        largest_difference = page.evaluate('''async samples => {
            async function pixels(sample) {
                const image = new Image();
                image.src = 'data:image/png;base64,' + sample;
                await image.decode();
                const canvas = document.createElement('canvas');
                canvas.width = image.width;
                canvas.height = image.height;
                const context = canvas.getContext('2d');
                context.drawImage(image, 0, 0);
                return context.getImageData(0, 0, image.width, image.height).data;
            }
            const [first, shifted] = await Promise.all(samples.map(pixels));
            return first.reduce((peak, channel, index) => Math.max(peak, Math.abs(channel - shifted[index])), 0);
        }''', samples)
        assert largest_difference <= 12, f"detail shows through the navigation: {largest_difference}/255"
    finally:
        context.close()


def first_pixel_is_dark(png_bytes):
    import struct
    import zlib
    width, height = struct.unpack(">II", png_bytes[16:24])
    data, offset = b"", 8
    while offset < len(png_bytes):
        length = struct.unpack(">I", png_bytes[offset:offset + 4])[0]
        kind = png_bytes[offset + 4:offset + 8]
        if kind == b"IDAT":
            data += png_bytes[offset + 8:offset + 8 + length]
        offset += 12 + length
    raw = zlib.decompress(data)
    channels = (len(raw) // height - 1) // width
    row = raw[1:1 + width * channels]  # first row, filter byte skipped; filter type 0 or 1 keeps pixel 0 exact
    red, green, blue = row[0], row[1], row[2]
    return (red + green + blue) / 3 < 60


def is_dark(css_colour):
    numbers = [float(part) for part in css_colour.replace("rgba(", "").replace("rgb(", "").replace(")", "").split(",")[:3]]
    return sum(numbers) / 3 < 60


@pytest.mark.parametrize("engine", ENGINES)
def test_page_transitions_run_both_ways(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 390)
    page = context.new_page()
    page.add_init_script("""(() => {
      window.__rollingOccurred = false;
      new MutationObserver(() => {
        if (document.querySelector('.roll-strip')) window.__rollingOccurred = true;
      }).observe(document, {childList: true, subtree: true});
    })();""")
    page.goto(base + "/")
    settle(page)
    page.get_by_role("link", name="Orders", exact=True).first.click()
    page.wait_for_url(base + "/orders")
    settle(page)
    assert not page.evaluate("window.__rollingOccurred"), "Orders metrics rolled after arriving from Overview"

    def fade_signature():
        animations = page.evaluate("window.__animations")
        page_fades = {
            (entry["pseudo"], entry["name"], entry["duration"])
            for entry in animations
            if entry["pseudo"] in ("::view-transition-old(root)", "::view-transition-new(root)")
        }
        shared = {
            entry["pseudo"] for entry in animations
            if entry["pseudo"] in {
                "::view-transition-group(hero-title)", "::view-transition-group(course-cover)",
                "::view-transition-group(order-cover)", "::view-transition-group(learner-attendance)",
                "::view-transition-group(completion-result)",
            }
        }
        assert not shared
        geometry_layers = {"::view-transition-group(root)", "::view-transition-group(page)"}
        assert not any(entry["pseudo"] in geometry_layers for entry in animations)
        arrival_effects = {"rise", "settle-detail", "settle-course-preview", "progress-fill", "register-mark-in"}
        assert not any(not entry["pseudo"] and entry["name"] in arrival_effects for entry in animations)
        expected_layers = set() if engine == "firefox" else {
            "::view-transition-old(root)", "::view-transition-new(root)",
        }
        assert {pseudo for pseudo, _, _ in page_fades} == expected_layers
        return page_fades

    standard_fade = fade_signature()
    order = page.locator("a.catalogue-order-row").first
    order_id = order.get_attribute("id")
    order.click()
    page.wait_for_url("**/orders/*")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").click()
    page.wait_for_url(f"**/orders#{order_id}")
    settle(page)
    assert fade_signature() == standard_fade
    expect(order).to_be_focused()
    page.locator(".tab").first.click()
    page.wait_for_url(base + "/")
    settle(page)
    assert fade_signature() == standard_fade
    assert not any(each["name"] == "rise" for each in page.evaluate("window.__animations"))
    page.locator(".overview-contact a.sheet-list-link").click()
    page.wait_for_url("**/contact")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").click()
    page.wait_for_url(base + "/")
    settle(page)
    assert fade_signature() == standard_fade
    assert disallowed_animations(page.evaluate("window.__animations")) == []

    page.goto(base + "/products")
    source = page.locator(".register-products a.register-row").first
    title = source.locator(".sheet-row-title").inner_text()
    settle(page)
    source.press("Enter")
    page.wait_for_url("**/products/*")
    settle(page)
    expect(page.get_by_role("heading", level=1)).to_have_text(title)
    assert fade_signature() == standard_fade
    page.go_back()
    page.wait_for_url(base + "/products")
    settle(page)
    assert fade_signature() == standard_fade
    expect(source).to_be_focused()

    page.goto(base + "/reports")
    page.get_by_role("link", name="Review 7 learners in progress in Accounting Fundamentals 2026").click()
    page.wait_for_url("**#roster-in-progress")
    settle(page)
    expect(page.locator("#roster-in-progress")).to_be_focused()
    assert page.evaluate("scrollY") > 0
    assert fade_signature() == standard_fade
    row = page.locator('[aria-labelledby="roster-in-progress"] .learning-roster-row:has(.meter-fill)').first
    row_id = row.get_attribute("id")
    attendance_style = row.locator(".meter-fill").evaluate("mark => mark.style.getPropertyValue('--meter').trim()")
    row.press("Enter")
    page.wait_for_url("**/people/*")
    mark = page.locator(".learning-selected-enrolment .meter-fill")
    assert mark.evaluate("mark => mark.style.getPropertyValue('--meter').trim()") == attendance_style
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").press("Enter")
    page.wait_for_url(f"**#{row_id}")
    expect(row).to_be_focused()
    settle(page)
    assert fade_signature() == standard_fade

    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(base + "/orders")
    settle(page)
    order.press("Enter")
    page.wait_for_url("**/orders/*")
    settle(page)
    assert fade_signature() == standard_fade
    page.locator("a.back-link").press("Enter")
    page.wait_for_url(f"**/orders#{order_id}")
    expect(order).to_be_focused()
    settle(page)
    assert fade_signature() == standard_fade
    context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_every_choice_is_a_square_tick_box(portal, browsers, engine):
    """Choices are square tick boxes in 44px labels, and the exercise shows one selected answer at a time."""
    sample = next(item for item in json.loads((REPO / "app" / "content" / "course_sample_exercises.json").read_text())["samples"]
                  if (item.get("worked") or {}).get("choices"))
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")

    def boxes(page, path):
        drawn = page.evaluate(TICK_BOXES)
        for box in drawn:
            assert box["appearance"] == "none" and box["corners"] == ["0px"] * 4, (path, box)
            assert box["width"] == box["height"] == 16 and box["target"] >= 44, (path, box)
            assert box["tick"] == ("visible" if box["checked"] else "hidden"), (path, box)
        return drawn

    try:
        page = context.new_page()
        page.goto(base + f"/products/{sample['product_id']}")
        assert [box["type"] for box in boxes(page, "course")] == ["checkbox", "checkbox"]
        page.locator(".course-decision-choice").first.click()
        assert [box["checked"] for box in boxes(page, "course")] == [True, False]
        expect(page.locator("#handoff-result-1")).to_be_visible()
        expect(page.locator("#handoff-result-2")).to_be_hidden()
        page.locator(".course-decision-choice").nth(1).click()
        assert [box["checked"] for box in boxes(page, "course")] == [False, True]
        expect(page.locator("#handoff-result-2")).to_be_visible()
        page.goto(base + "/orders")
        assert [box["type"] for box in boxes(page, "orders")] == ["checkbox"]
        page.locator(".catalogue-price-control").click()
        assert [box["checked"] for box in boxes(page, "orders")] == [True]
    finally:
        context.close()


@pytest.mark.parametrize("engine", ("chromium", "webkit"))
def test_browser_back_during_order_transition_keeps_the_page_usable(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        order = page.locator("a.catalogue-order-row").first
        order_id = order.get_attribute("id")
        settle(page)
        order.press("Enter")
        page.wait_for_url("**/orders/*")
        page.wait_for_function(
            "() => window.__viewTransitionPending && "
            "window.__animations.some(entry => entry.pseudo === '::view-transition-new(root)')"
        )
        page.go_back()
        page.wait_for_url(base + "/orders")
        expect(page.locator(f"#{order_id}")).to_be_focused()
        settle(page)
        expect(page.locator(f"#{order_id}")).to_be_visible()
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_interactive_surfaces_share_the_hover_feedback(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "staff", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        probes = {
            "/admin": ('.nav-item[href="/orders"]', ".access-details > summary", ".access-choice", ".sheet-button"),
            "/people": (".people-view", ".register-people .register-row"),
            "/products": (".register-products a.register-row",),
            portal["programme"]: (".roster-views a",),
            "/faq": (".faq-question > summary",),
            "/": (".sheet-link",),
        }
        for path, selectors in probes.items():
            page.goto(base + path)
            for selector in selectors:
                control = page.locator(selector).first
                control.scroll_into_view_if_needed()
                page.mouse.move(1, 1)
                bounds = control.bounding_box()
                resting = control.evaluate(HOVER_SURFACE)
                control.hover()
                page.wait_for_function(
                    f"([target, resting]) => JSON.stringify(({HOVER_SURFACE})(target)) !== JSON.stringify(resting)",
                    arg=[control.element_handle(), resting],
                    timeout=1200,
                )
                assert control.bounding_box() == bounds, (path, selector)
                if selector == ".roster-views a":
                    spacing = control.evaluate("""link => {
                        const bounds = link.getBoundingClientRect();
                        const range = document.createRange();
                        range.selectNodeContents(link);
                        const label = range.getBoundingClientRect();
                        const wash = getComputedStyle(link, "::after");
                        const outline = parseFloat(wash.outlineWidth);
                        return {
                            left: label.left - bounds.left - parseFloat(wash.left) + outline,
                            right: bounds.right - parseFloat(wash.right) + outline - label.right,
                            top: label.top - bounds.top - parseFloat(wash.top) + outline,
                            bottom: bounds.bottom - parseFloat(wash.bottom) + outline - label.bottom,
                            trimmed: parseFloat(wash.top) > outline && parseFloat(wash.bottom) > outline,
                        };
                    }""")
                    assert spacing.pop("trimmed") and min(spacing.values()) >= 4, spacing

        page.goto(base + "/people")
        search = page.locator("#people-search")
        page.mouse.move(1, 1)
        resting = search.evaluate(HOVER_SURFACE)
        search.hover()
        assert search.evaluate(HOVER_SURFACE) == resting
        search.focus()
        assert search.evaluate("""field => {
            const neutral = document.createElement('span');
            neutral.style.color = 'var(--text-2)';
            field.parentElement.append(neutral);
            const outline = getComputedStyle(field);
            const result = [outline.outlineColor === getComputedStyle(neutral).color, outline.outlineWidth];
            neutral.remove();
            return result;
        }""") == [True, "1px"]
    finally:
        context.close()
