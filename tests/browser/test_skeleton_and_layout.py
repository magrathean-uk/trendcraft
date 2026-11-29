# What it is for: proves the shared page skeleton: every page on one ruled grid, the narrow stacking, small capitals that can be read, and aligned columns.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a page could drift off the shared grid, a column could misalign, or small labels could become unreadable, and nothing would say so.

"""What each test here proves, and what an engine cannot do:

- test_skeleton_holds_every_page_on_one_grid and test_narrow_skeleton_stacks_the_same_zones: the ruled sheet holds
  (outer lines and column divider at one x on every page and reaching the foot, figures ending on the band's edge,
  heading lines level, text 24px inside its line, the twelve-month chart in one row);
  test_small_capitals_are_readable: the small-capital labels reach 4.5:1 in both themes.
"""

import json
import re

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import PAGES, THEMES
from tests.browser.probes import CLIPPED_TEXT, KICKER_CONTRAST, LATTICE, new_context, open_page, settle


@pytest.mark.parametrize("width", (390, 806, 1440))
def test_order_references_and_dates_share_columns(portal, browsers, width):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        for path in ("/", "/orders"):
            page.goto(base + path)
            rows = page.locator(".catalogue-order-row")
            assert rows.count() >= 3
            for field in ("reference", "date"):
                positions = rows.locator(f".catalogue-order-{field}").evaluate_all(
                    """fields => fields.map(field => {
                        const content = [...field.childNodes].findLast(
                            node => node.nodeType === Node.TEXT_NODE && node.textContent.trim() ||
                                    node.nodeType === Node.ELEMENT_NODE && !node.matches('.visually-hidden')
                        );
                        const range = document.createRange();
                        range.selectNodeContents(content);
                        return range.getClientRects()[0].left;
                    })"""
                )
                assert len(positions) == rows.count()
                assert max(positions) - min(positions) < 1, (path, width, field, positions)
            assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()


@pytest.mark.parametrize("width", (1440, 1920))
def test_skeleton_holds_every_page_on_one_grid(portal, browsers, width):
    """The page is one ruled sheet. No page head carries a data stamp. The band is one height on the five root pages and on every record page (order,
    programme, learner); an organisation contact's profile has the head alone in its band, as a service page does. The two outer lines are at the same x on every page, run from the top
    of the page through the band to its foot, and sit 12px outside the 1128px grid; the column divider is at the same
    x on every page on the skeleton and reaches the foot; the four figures end on the band's edge with their rule
    from line to line; main and side heading lines start directly under the band at one y; every text edge is 24px
    inside its line; every twelve-month chart is one row; the sheet is centred beside the rail."""
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + portal["programme"])
        programme_learner = page.locator(".learning-roster-row").first.get_attribute("href")
        bands, lines, dividers = set(), set(), set()
        paths = ("/", "/orders", "/products", "/people", "/reports", portal["order"], portal["programme"],
                 programme_learner, portal["learner"], portal["contact"], portal["course"])
        skeleton_pages = ("/", "/orders", "/products", "/people", "/reports", portal["order"], portal["programme"],
                          programme_learner, portal["learner"], portal["contact"], portal["course"])
        left_text = lambda selector: page.locator(selector).evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().left)")
        for path in paths:
            page.goto(base + path)
            assert page.evaluate(CLIPPED_TEXT) == [], path
            # The head has no data stamp beside or under the title.
            assert page.locator(".head > :not(.head-text)").count() == 0, path
            assert not re.search(r"Connected|synced|last updated|out of date", page.locator(".head").inner_text()), path
            if path in ("/", "/orders", "/products", "/people", "/reports"):
                expect(page.locator(".head-parent")).to_have_count(0)
            sheet = page.evaluate(LATTICE)
            head_alone = path == portal["contact"]
            if head_alone:
                # A contact is not in training: the band holds the head alone, its edge 20px under the head.
                assert sheet["figureCount"] == 0 and sheet["headAlone"], path
                assert abs(sheet["bandWrapBottom"] - sheet["headBottom"] - 20) < 1, (path, sheet)
            else:
                bands.add(round(page.locator(".band").bounding_box()["height"], 1))
                assert sheet["figureCount"] == 4 and not sheet["headAlone"], path
            # The outer lines: one x through band and worksheet, drawn from the top of the page to its foot.
            assert abs(sheet["bandLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["bandRight"] - sheet["sheetRight"]) < 1, path
            assert sheet["bandLines"] != "none" and sheet["sheetLines"] != "none", path
            assert abs(sheet["bandTop"]) < 1 and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, (path, sheet)
            lines.add((round(sheet["sheetLeft"], 1), round(sheet["sheetRight"], 1)))
            # The figures: their rule runs from line to line and the row ends on the band's edge.
            if not head_alone:
                assert abs(sheet["figuresLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["figuresRight"] - sheet["sheetRight"]) < 1, path
                assert abs(sheet["figuresBottom"] - sheet["bandWrapBottom"]) < 1, (path, sheet)
            # Text 24px inside the line: page head and every figure's label.
            for selector in (".head-parent", ".head-title", ".figure:first-child .figure-label"):
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in left_text(selector)), (path, selector)
            figure_labels = left_text(".figure .figure-label")
            figure_cells = page.locator(".figure").evaluate_all("nodes => nodes.map(node => node.getBoundingClientRect().left)")
            assert all(abs(label - cell - 24) < 1 for label, cell in zip(figure_labels, figure_cells)), path
            if path in skeleton_pages:
                # The divider: one x, reaching the foot; the side column starts on its far side.
                assert sheet["dividerWidth"] == 1 and abs(sheet["mainBottom"] - sheet["sheetBottom"]) < 1, path
                dividers.add(round(sheet["divider"], 1))
                assert abs(sheet["asideLeft"] - sheet["divider"]) < 1, path
                # Heading lines start directly under the band, at one y in both columns.
                (main_top, main_bottom), (aside_top, aside_bottom) = sheet["heads"]
                assert abs(main_top - sheet["sheetTop"]) < 1 and abs(main_top - aside_top) < 1, (path, sheet["heads"])
                assert abs(main_bottom - aside_bottom) < 1, (path, sheet["heads"])
                # Section rules run from line to line; every heading is 24px inside its line.
                assert all(abs(x - sheet["sheetLeft"]) < 1 for x in left_text(".sheet-main > .sheet-section")), path
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in left_text(".sheet-main .sheet-title")), path
                aside_titles = left_text(".sheet-aside > .sheet-section .sheet-title")
                assert aside_titles and all(abs(x - sheet["divider"] - 24) < 1 for x in aside_titles), (path, aside_titles)
                # Register cells: the first column's text (inside the cell's own padding) is on the same edge.
                cells = page.locator(".sheet-main :is(.register-head, .register a.register-row) > :first-child").evaluate_all(
                    "nodes => nodes.filter(node => node.getBoundingClientRect().width)"
                    ".map(node => node.getBoundingClientRect().left + parseFloat(getComputedStyle(node).paddingLeft))")
                # A role's learners sit one step (24px) further in, under the role's own row.
                assert all(abs(x - sheet["sheetLeft"] - 24) < 1 or abs(x - sheet["sheetLeft"] - 48) < 1 for x in cells), (path, cells)
            for chart in page.locator(".activity-months").all():
                assert chart.locator(".activity-month").count() == 12, path
                assert len({round(y) for y in chart.locator(".activity-month").evaluate_all(
                    "nodes => nodes.map(node => node.getBoundingClientRect().top)")}) == 1, path
            if path == "/reports":
                programme = page.locator("a.report-programme-link").first
                expect(programme).to_have_accessible_name("View programme")
                expect(programme).to_have_accessible_description(re.compile(r"\S"))
                assert page.locator(".activity-months").count() == 2
            if path == "/":
                assert page.locator(".figure-link").count() == 0  # no figure carries a lone chevron
        assert len(bands) == 1, bands
        assert len(lines) == 1, lines
        assert len(dividers) == 1, dividers
        left, right = lines.pop()
        # The grid's columns do not move: the main cell is eight columns plus half a gutter and the 12px to the line.
        assert abs(dividers.pop() - left - (8 * 72 + 7 * 24 + 12 + 12)) < 1
        rail_right = page.locator(".sidebar").bounding_box()["width"]
        assert abs((left - rail_right) - (width - right)) < 1
        assert right - left <= 1128 + 24
    finally:
        context.close()


# The two band forms. Data pages carry the head and four figures; service pages carry the head alone.
# An organisation contact's profile is the person page without figures: a contact is not in training.
DATA_PAGES = ("overview", "overview-two-customers", "orders", "order-detail", "learner-detail", "programme-detail",
              "course-detail", "products", "people", "reports", "admin")
SERVICE_PAGES = tuple(name for name in PAGES if name not in DATA_PAGES)


@pytest.mark.parametrize("width", (1440,))
def test_every_page_is_one_ruled_sheet(portal, browsers, width):
    """Every page on the site, signed in or not, with the rail or without it, is the same ruled sheet: two outer lines
    1152px apart that run from the top of the page to its foot through the band, one head height, the column divider
    eight columns in and reaching the foot, text 24px inside its line, and exactly one of the two band forms (head and
    four figures ending on the band's edge, or the head alone with the band's edge 20px under it)."""
    heights, widths, rail_lines, public_lines = set(), set(), set(), set()
    for name, (who, path, _status) in PAGES.items():
        context, base = new_context(browsers("chromium"), portal, who, width, reduced_motion="reduce")
        try:
            page, _response = open_page(context, base, portal, path)
            settle(page)
            sheet = page.evaluate(LATTICE)
            # A status page is one narrow column, sheet and band, centred; it has no side column and no divider.
            narrow = page.locator(".sheet-grid-single").count() > 0
            # The outer lines: drawn on band and worksheet at one x, from the top of the page to its foot.
            assert sheet["bandLines"] != "none" and sheet["sheetLines"] != "none", name
            assert abs(sheet["bandLeft"] - sheet["sheetLeft"]) < 1 and abs(sheet["bandRight"] - sheet["sheetRight"]) < 1, name
            assert abs(sheet["bandTop"]) < 1 and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, (name, sheet)
            if narrow and page.locator(".sidebar").count():
                # Beside the rail a status page keeps the full sheet width, so the rail never sits next to a gap.
                assert abs(sheet["sheetRight"] - sheet["sheetLeft"] - 1152) < 1, name
            elif narrow:
                assert sheet["sheetRight"] - sheet["sheetLeft"] < 1152 - 24, name
                assert abs(sheet["sheetLeft"] - (width - sheet["sheetRight"])) < 1, name
            else:
                widths.add(round(sheet["sheetRight"] - sheet["sheetLeft"], 1))
                (rail_lines if page.locator(".sidebar").count() else public_lines).add((round(sheet["sheetLeft"], 1), round(sheet["sheetRight"], 1)))
            heights.add(round(sheet["headHeight"], 1))
            # The band form.
            if name in DATA_PAGES:
                assert sheet["figureCount"] == 4 and not sheet["headAlone"], name
                assert abs(sheet["figuresBottom"] - sheet["bandWrapBottom"]) < 1, (name, sheet)
            else:
                assert sheet["figureCount"] == 0 and sheet["headAlone"], name
                assert abs(sheet["bandWrapBottom"] - sheet["headBottom"] - 20) < 1, (name, sheet)
            # The divider: eight columns plus half a gutter and the 12px to the line, reaching the foot.
            assert (narrow or sheet["dividerWidth"] == 1) and abs(sheet["mainBottom"] - sheet["sheetBottom"]) < 1, name
            assert narrow or abs(sheet["divider"] - sheet["sheetLeft"] - (8 * 72 + 7 * 24 + 12 + 12)) < 1, name
            # Text 24px inside its line: the head, every main heading, every side heading inside the divider.
            lefts = lambda selector: page.locator(selector).evaluate_all(
                "nodes => nodes.filter(node => node.getBoundingClientRect().width).map(node => node.getBoundingClientRect().left)")
            for selector in (".head-parent", ".head-title", ".sheet-main > .sheet-section .sheet-title"):
                found = lefts(selector)
                assert (found or selector == ".head-parent" or narrow or name == "people") and all(abs(x - sheet["sheetLeft"] - 24) < 1 for x in found), (name, selector, found)
            assert all(abs(x - sheet["divider"] - 24) < 1 for x in lefts(".sheet-aside > .sheet-section .sheet-title")), name
            # Main and side heading lines start directly under the band.
            main_head, aside_head = sheet["heads"]
            assert narrow or abs(main_head[0] - sheet["sheetTop"]) < 1, name  # a status page opens with prose, not a heading
            if aside_head:
                assert abs(aside_head[0] - main_head[0]) < 1 and abs(aside_head[1] - main_head[1]) < 1, name
            assert sheet["scrollWidth"] == width, name
            # Images are limited to the assigned People portraits (the account photo is a background).
            assert page.locator("img:not(.people-portrait-photo), picture, video").count() == 0, name
            assert page.evaluate(CLIPPED_TEXT) == [], name
        finally:
            context.close()
    assert len(heights) == 1, heights
    assert len(widths) == 1 and widths.pop() <= 1128 + 24 + 1
    assert len(rail_lines) == 1 and len(public_lines) == 1, (rail_lines, public_lines)
    left, right = public_lines.pop()
    assert abs(left - (width - right)) < 1  # without the rail the sheet is centred


@pytest.mark.parametrize("width", (390, 320))
def test_every_page_fits_a_phone(portal, browsers, width):
    """On a phone every page is one column with no sideways scrolling, its text 16px from the screen edge, and the
    service pages keep the head alone in the band."""
    for name, (who, path, _status) in PAGES.items():
        context, base = new_context(browsers("chromium"), portal, who, width, reduced_motion="reduce")
        try:
            page, _response = open_page(context, base, portal, path)
            settle(page)
            sheet = page.evaluate(LATTICE)
            assert sheet["scrollWidth"] == width, name
            assert abs(page.locator(".head-title").bounding_box()["x"] - 16) < 1, name
            titles = page.locator(".sheet-title").evaluate_all(
                "nodes => nodes.filter(node => node.getBoundingClientRect().width).map(node => node.getBoundingClientRect().left)")
            # A status page is a short prose section with no heading of its own.
            assert (titles or name in SERVICE_PAGES) and all(abs(x - 16) < 1 for x in titles), (name, titles)
            assert (sheet["figureCount"] == 4) == (name in DATA_PAGES) and sheet["headAlone"] == (name in SERVICE_PAGES), name
            assert page.evaluate(CLIPPED_TEXT) == [], name
        finally:
            context.close()


@pytest.mark.parametrize("theme", THEMES)
def test_small_capitals_are_readable(portal, browsers, theme):
    """Small capitals use the body font at 12px, upper case, and reach 4.5:1 in both themes."""
    context, base = new_context(browsers("chromium"), portal, "a", 1440, theme, reduced_motion="reduce")
    try:
        page = context.new_page()
        selector = ".head-parent, .register-head > span, .register-group, .month-bars .activity-month-name"
        seen = set()
        for path in ("/", "/orders", "/people", portal["order"], portal["programme"]):
            page.goto(base + path)
            styles = page.evaluate("""() => {
              const family = getComputedStyle(document.body).fontFamily;
              const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
              const mismatches = [];
              const combinations = new Set();
              for (let node = walker.nextNode(); node; node = walker.nextNode()) {
                if (!node.textContent.trim()) continue;
                const element = node.parentElement;
                if (!element || element.closest('script, style, svg, [hidden], [inert], .visually-hidden, .skip-link')) continue;
                if (!element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) continue;
                const range = document.createRange();
                range.selectNode(node);
                if (![...range.getClientRects()].some(rect => rect.width > 0 && rect.height > 0)) continue;
                const style = getComputedStyle(element);
                const size = parseFloat(style.fontSize);
                const weight = Number(style.fontWeight);
                combinations.add(`${size}/${weight}`);
                if (style.fontFamily !== family || ![400, 600].includes(weight)
                    || ![12, 14, 22, 28].includes(size)) {
                  mismatches.push({text: node.textContent.trim().slice(0, 40),
                    family: style.fontFamily, size: style.fontSize, weight: style.fontWeight});
                }
              }
              return {mismatches, combinations: [...combinations]};
            }""")
            assert not styles["mismatches"], (path, styles["mismatches"])
            if path == "/":
                assert set(styles["combinations"]) == {"12/400", "12/600", "14/400", "14/600", "22/600", "28/600"}
            for kicker in page.evaluate(KICKER_CONTRAST + f"({json.dumps(selector)})"):
                if not kicker["text"]:
                    continue
                assert kicker["caps"] == "uppercase" and kicker["size"] == 12, (path, kicker)
                assert kicker["family"] == kicker["bodyFamily"], (path, kicker)
                assert kicker["ratio"] >= 4.5, (path, theme, kicker)
                seen.add(kicker["text"][:6])
        assert len(seen) >= 6, seen
    finally:
        context.close()


@pytest.mark.parametrize("width", (390, 768, 820))
def test_narrow_skeleton_stacks_the_same_zones(portal, browsers, width):
    """Below 1024px one column, the side column opened by its own rule; below 768px the figures go two by two, there
    are no outer lines (the screen edges are the lines) and text sits 16px in."""
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        for path in ("/", "/orders", portal["order"], "/reports", "/people", portal["programme"], portal["learner"],
                     portal["contact"]):
            page.goto(base + path)
            figures = page.locator(".figures .figure").evaluate_all(
                "nodes => nodes.map(node => [node.getBoundingClientRect().left, node.getBoundingClientRect().top])")
            rows = {round(top) for _left, top in figures}
            head_alone = path == portal["contact"]  # a contact is not in training: the head alone, no figures
            assert len(rows) == (0 if head_alone else 2 if width < 768 else 1), (path, figures)
            assert page.evaluate(LATTICE)["headAlone"] == head_alone, path
            assert page.locator(".figure-label").evaluate_all(
                "labels => labels.every(label => label.scrollWidth <= label.clientWidth + 1)"
            ), path
            main = page.locator(".sheet-main").bounding_box()
            aside = page.locator(".sheet-aside").bounding_box()
            assert abs(main["x"] - aside["x"]) < 1 and aside["y"] > main["y"], path
            assert page.locator(".sheet-aside").evaluate("node => parseFloat(getComputedStyle(node).borderTopWidth)") == 1, path
            sheet = page.evaluate(LATTICE)
            if width < 768:
                assert (head_alone or abs(sheet["figuresLeft"]) < 1) and sheet["sheetLines"] == "none", path
                assert abs(page.locator(".head-title").bounding_box()["x"] - 16) < 1, path
            else:
                assert sheet["sheetLines"] != "none" and abs(sheet["sheetBottom"] - sheet["pageBottom"]) < 1, path
                assert abs(page.locator(".head-title").bounding_box()["x"] - sheet["sheetLeft"] - 24) < 1, path
            for chart in page.locator(".activity-months").all():
                assert len({round(y) for y in chart.locator(".activity-month").evaluate_all(
                    "nodes => nodes.map(node => node.getBoundingClientRect().top)")}) == 1, path
            assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()


@pytest.mark.parametrize("preference", ("no-preference", "reduce"))
def test_support_details_keyboard_fold_respects_motion_preference(portal, browsers, preference):
    context, base = new_context(browsers("chromium"), portal, "a", 390, reduced_motion=preference)
    try:
        page = context.new_page()
        page.goto(base + "/me")
        disclosure = page.locator(".service-account-identifiers")
        summary = disclosure.locator("summary")
        settle(page)
        summary.focus()
        closed = disclosure.bounding_box()["height"]

        def sample_toggle():
            disclosure.evaluate("""details => {
                window.foldHeights = new Promise(resolve => {
                    details.querySelector('summary').addEventListener('click', () => {
                        const end = performance.now() + 380;
                        const heights = [];
                        function frame() {
                            heights.push(details.getBoundingClientRect().height);
                            if (performance.now() < end) requestAnimationFrame(frame);
                            else resolve(heights);
                        }
                        requestAnimationFrame(frame);
                    }, {once: true});
                });
            }""")
            summary.press("Enter")
            return page.evaluate("window.foldHeights")

        opening = sample_toggle()
        opened = opening[-1]
        assert opened > closed
        expect(disclosure.locator("dl")).to_be_visible()
        expect(summary).to_be_focused()
        closing = sample_toggle()
        assert closing[-1] == closed
        assert not disclosure.evaluate("details => details.open")
        if preference == "reduce":
            assert set(opening) == {opened} and set(closing) == {closed}
        else:
            assert any(closed < height < opened for height in opening)
            assert any(closed < height < opened for height in closing)
    finally:
        context.close()


@pytest.mark.parametrize("width", (320, 390, 1024, 1280, 1440))
@pytest.mark.parametrize("view", ("By status", "By role"))
def test_roster_columns_align_across_groups(portal, browsers, width, view):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        programme = page.locator("a.report-programme-link").first.get_attribute("href")
        page.goto(base + programme)
        page.get_by_role("link", name=view, exact=True).click()
        groups = page.locator(".roster-group")
        assert groups.count() >= 2
        name = groups.locator(".learning-roster-row", has_text="Jack Jennings").locator(".roster-learner .sheet-row-title")
        assert name.count() == 1
        assert name.evaluate(r"""cell => {
            const text = cell.firstChild;
            const value = text.textContent;
            return value.trim().split(/\s+/).every(word => {
                const start = value.indexOf(word);
                const range = document.createRange();
                range.setStart(text, start);
                range.setEnd(text, start + word.length);
                return range.getClientRects().length === 1;
            });
        }""")
        rows = groups.locator(".learning-roster-row").count()
        header_visible = page.locator(".roster-head").is_visible()
        if not header_visible:
            attendance_label = groups.locator(".roster-attendance .roster-label").first
            expect(attendance_label).to_have_css("position", "static")
        # Attendance and Score keep one right edge on every row of every group (and under visible labels).
        for cell, label in ((".roster-attendance", 4), (".roster-score", 5)):
            positions = groups.locator(cell).evaluate_all(
                "cells => cells.map(cell => cell.getBoundingClientRect().right)"
            )
            if header_visible:
                positions += page.locator(f".roster-head > span:nth-child({label})").evaluate_all(
                    "cells => cells.map(cell => cell.getBoundingClientRect().right)")
            assert len(positions) == rows + (1 if header_visible else 0)
            assert max(positions) - min(positions) < 1, (width, cell, positions)
        arrows = groups.locator(".learning-roster-row .record-chevron").evaluate_all(
            "icons => icons.map(icon => icon.getBoundingClientRect().right)"
        )
        assert len(arrows) == rows and max(arrows) - min(arrows) < 1
        assert page.evaluate("document.documentElement.scrollWidth") == width
        if width == 320:
            scroll, shift = groups.locator(".learning-roster-row").first.evaluate("""async row => {
                const offset = () => row.getBoundingClientRect().top + window.scrollY;
                const before = offset();
                window.scrollTo(0, before - 100);
                await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                return [window.scrollY, offset() - before];
            }""")
            assert scroll > 0 and abs(shift) < 1, (scroll, shift)
    finally:
        context.close()


@pytest.mark.parametrize("width", (320, 955, 1440))
def test_detail_values_follow_fixed_columns(portal, browsers, width):
    context, base = new_context(browsers("chromium"), portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + portal["order"])
        # The line amounts share one right edge at every width (the fixture order has two lines), and a long amount
        # stays on one line at the edge the other line's amount keeps.
        amounts = page.locator(".catalogue-line-amount")
        amount_edges = amounts.evaluate_all("cells => cells.map(cell => cell.getBoundingClientRect().right)")
        assert len(amount_edges) >= 2
        assert max(amount_edges) - min(amount_edges) < 1, (width, amount_edges)
        long_amount = amounts.first.evaluate(
            """value => {
                value.textContent = '£1,234,567';
                const range = document.createRange();
                range.selectNodeContents(value);
                return { lines: range.getClientRects().length, right: value.getBoundingClientRect().right };
            }"""
        )
        assert long_amount["lines"] == 1
        assert abs(long_amount["right"] - amount_edges[-1]) < 1
        assert page.evaluate("document.documentElement.scrollWidth") == width

        page.goto(base + "/me")
        page.get_by_text("Support details", exact=True).click()
        # The account's facts and its support details share one value column, and the disclosure's chevron sits on
        # the section's right text edge like every action row's.
        identity = page.get_by_role("region", name="Account details")
        values = identity.locator(".sheet-facts dd")
        value_edges = values.evaluate_all("cells => cells.map(cell => cell.getBoundingClientRect().left)")
        assert len(value_edges) == 4  # name, access and the two IDs: the organisation is named in the page head
        assert max(value_edges) - min(value_edges) < 1, (width, value_edges)
        section = identity.bounding_box()
        disclosure = page.locator(".service-account-identifiers summary .record-chevron").bounding_box()
        pad = 16 if width < 768 else 24
        assert abs(section["x"] + section["width"] - pad - disclosure["x"] - disclosure["width"]) < 1
        expect(identity.locator(".account-photo")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth") == width
    finally:
        context.close()
