# What it is for: proves the order pages' hover space, recorded prices and price toggle, and that every course colour is readable on the worksheet.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: an order row could shift under the pointer, a recorded price could vanish, or a course colour could fall below 3:1 contrast.

"""What each test here proves, and what an engine cannot do:

- test_course_colours_reach_three_to_one: every course colour reaches 3:1 on the worksheet in both themes.
"""

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ENGINES, THEMES
from tests.browser.probes import LATTICE, new_context, settle


@pytest.mark.parametrize("theme", THEMES)
def test_order_hover_has_space_and_soft_corners_without_moving_content(portal, browsers, theme):
    """The hover tint stops 12px short of the lattice lines yet is wider than the words, with the 10px corners, and
    moves nothing; the row's hairline still reaches the lines."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        row = page.locator(".catalogue-order-row").first
        settle(page)
        title = row.locator(".catalogue-order-course")
        original_box = title.bounding_box()

        row.hover()
        settle(page)
        hover = row.evaluate("""row => {
            const paint = getComputedStyle(row, '::after');
            return { opacity: paint.opacity, radius: parseFloat(paint.borderTopLeftRadius),
                     left: parseFloat(paint.left), right: parseFloat(paint.right), top: parseFloat(paint.top) };
        }""")
        assert hover["opacity"] == "1"
        # The tint stops 12px short of the lines on both sides, and is still 12px wider than the words.
        assert hover["radius"] == 10 and hover["left"] == hover["right"] == 12 and hover["top"] == 0
        row_box = row.bounding_box()
        sheet = page.evaluate(LATTICE)
        assert abs(row_box["x"] - sheet["sheetLeft"]) < 1 and abs(row_box["x"] + row_box["width"] - (sheet["divider"] - 1)) < 1
        text_left = title.evaluate("cell => cell.getBoundingClientRect().left + parseFloat(getComputedStyle(cell).paddingLeft)")
        assert abs(text_left - (row_box["x"] + 12) - 12) < 1
        assert title.bounding_box() == original_box

        page.mouse.move(0, 0)
        settle(page)
        assert row.evaluate("row => getComputedStyle(row, '::after').opacity") == "0"
        assert page.evaluate("document.documentElement.scrollWidth") == 1440
    finally:
        context.close()


@pytest.mark.parametrize("engine,javascript", [(engine, True) for engine in ENGINES] + [("chromium", False)])
def test_paid_order_recorded_prices_and_return(portal, browsers, engine, javascript):
    context, base = new_context(browsers(engine), portal, "a", 390, reduced_motion="reduce", javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        toggle = page.get_by_role("checkbox", name="Show recorded unit prices")
        expect(toggle).not_to_be_checked()
        paid_order = page.locator(".catalogue-order-row").filter(has_text="SO-AAYVVX")
        values = paid_order.locator(".catalogue-purchase-unit-price")
        expect(values).to_have_count(2)
        assert all(not value.is_visible() for value in values.all())
        toggle.focus()
        page.keyboard.press("Space")
        expect(toggle).to_be_checked()
        assert sorted(value.inner_text() for value in values.all()) == ["£725 each", "£96 each · £1,728 line total"]
        order_url = base + paid_order.get_attribute("href")
        paid_order.focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(order_url)
        page.go_back()
        expect(page).to_have_url(base + "/orders")
        if javascript:
            expect(toggle).to_be_checked()
            expect(paid_order).to_be_focused()
        toggle.focus()
        if toggle.is_checked():
            page.keyboard.press("Space")
        assert all(not value.is_visible() for value in values.all())
    finally:
        context.close()


def test_paid_order_price_toggle_when_storage_is_unavailable(portal, browsers):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion="reduce")
    context.add_init_script("""Object.defineProperty(window, 'sessionStorage', {
        get() { throw new DOMException('Storage unavailable', 'SecurityError'); }
    });""")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        toggle = page.get_by_role("checkbox", name="Show recorded unit prices")
        toggle.focus()
        page.keyboard.press("Space")
        expect(toggle).to_be_checked()
        paid_order = page.locator(".catalogue-order-row").filter(has_text="SO-AAYVVX")
        prices = paid_order.locator(".catalogue-purchase-unit-price")
        assert sorted(price.inner_text() for price in prices.all()) == ["£725 each", "£96 each · £1,728 line total"]
        assert all(price.is_visible() for price in prices.all())
        page.keyboard.press("Space")
        assert all(not price.is_visible() for price in prices.all())
    finally:
        context.close()


COURSE_TOKENS = [f"--course-{n}" for n in range(1, 7)] + ["--course-other"]


@pytest.mark.parametrize("theme", THEMES)
def test_course_colours_reach_three_to_one(portal, browsers, theme):
    """Each course colour (a chart mark, never text) reaches 3:1 against the worksheet in both themes."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/")
        ratios = page.evaluate("""tokens => {
          const canvas = document.createElement('canvas');
          canvas.width = canvas.height = 1;
          const context = canvas.getContext('2d', { willReadFrequently: true });
          const rgb = colour => { context.clearRect(0, 0, 1, 1); context.fillStyle = colour; context.fillRect(0, 0, 1, 1);
                                  return [...context.getImageData(0, 0, 1, 1).data].slice(0, 3); };
          const luminance = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
                                   return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
          const probe = document.createElement('span');
          document.body.append(probe);
          const read = name => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
          const sheet = luminance(rgb(read('--worksheet')));
          return Object.fromEntries(tokens.map(name => {
            const [hi, lo] = [luminance(rgb(read(name))), sheet].sort((a, b) => b - a);
            return [name, (hi + 0.05) / (lo + 0.05)];
          }));
        }""", COURSE_TOKENS)
        assert len(set(page.evaluate("tokens => tokens.map(n => getComputedStyle(document.documentElement).getPropertyValue(n))",
                                     COURSE_TOKENS))) == len(COURSE_TOKENS), "course colours must differ"
        assert all(ratio >= 3 for ratio in ratios.values()), (theme, ratios)
    finally:
        context.close()
