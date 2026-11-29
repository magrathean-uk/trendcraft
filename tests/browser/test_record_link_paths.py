# What it is for: proves that record links keep the path they were opened from and bring back the selected row on Back, with and without JavaScript.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a record link could drop the person's place in a list, or Back could land on the wrong row.

import pytest
from playwright.sync_api import expect

from tests.browser.probes import new_context, settle


@pytest.mark.parametrize(("engine", "width", "javascript"), (
    ("chromium", 320, False), ("chromium", 390, True), ("chromium", 1440, True), ("firefox", 1440, True),
    ("firefox", 390, False),
))
def test_customer_record_links_keep_the_path_and_restore_the_selected_row(portal, browsers, engine, width, javascript):
    motion = "no-preference" if engine == "firefox" else "reduce"
    context, base = new_context(browsers(engine), portal, "a", width, reduced_motion=motion, javascript=javascript)
    try:
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(base + "/people")
        views = page.get_by_role("navigation", name="People views")
        expect(views.locator('[aria-current="page"]')).to_contain_text("All people")
        assert page.evaluate("document.documentElement.scrollWidth") == width
        assert len({round(link.bounding_box()["y"]) for link in views.get_by_role("link").all()}) == 1
        views.get_by_role("link", name="Learners").click(no_wait_after=True)
        page.wait_for_url("**/people?view=learners", wait_until="commit")
        expect(views.locator('[aria-current="page"]')).to_contain_text("Learners")
        assert page.locator(".people-group-title").count() == 0

        for root, first, deep in (
            ("/orders", "a.catalogue-order-row", "a.catalogue-receipt-line"),
            ("/reports", ".report-programme a.report-programme-link",
             '[aria-labelledby="roster-in-progress"] a.learning-roster-row'),
        ):
            page.goto(base + root)
            if root == "/reports":
                # Each running programme's View programme ends on one edge (finished ones are register rows).
                arrow_edges = page.locator(first).evaluate_all(
                    "links => links.map(link => link.getBoundingClientRect().right)"
                )
                assert arrow_edges and max(arrow_edges) - min(arrow_edges) < 1
            parent = page.locator(first).first
            parent_url = base + parent.get_attribute("href")
            parent.click()
            page.wait_for_url(parent_url)
            row = page.locator(deep).last
            target = row.get_attribute("id")
            name = row.locator("[data-vt-title]").inner_text()
            record_url = base + row.get_attribute("href")
            parent_name = page.locator("h1 [data-vt-title]").inner_text()
            if javascript:
                settle(page)
                row.evaluate("link => link.scrollIntoView({block: 'center'})")
                row.focus()
                row.press("Enter")
            else:
                row.press("Enter")
            page.wait_for_url(record_url)
            back = page.locator("[data-page-header] .back-link")
            expect(page.locator("h1 [data-vt-title]")).to_have_text(name)
            if not javascript and root == "/reports":
                effects = page.locator(".head, .learning-selected-enrolment .record-status")
                assert effects.count() >= 2
                assert set(effects.evaluate_all("elements => elements.map(el => getComputedStyle(el).animationName)")) == {"none"}
            expect(back).to_have_text(parent_name)
            expect(back).to_have_count(1)
            main_nav = page.get_by_role("navigation", name="Main", exact=True)
            expect(main_nav.locator(f'a[href="{root}"]')).to_have_attribute("aria-current", "page")

            page.go_back()
            assert page.url == parent_url
            if javascript:
                expect(page.locator(f'[id="{target}"]')).to_be_focused()
            page.go_forward()
            assert page.url == record_url
            back.press("Enter")
            return_url = parent_url + "#" + target
            page.wait_for_url(return_url)
            selected = page.locator(":target")
            expect(selected).to_have_attribute("id", target)
            expect(selected).to_be_focused()
            expect(selected).to_be_in_viewport()

            page.go_back()
            assert page.url == record_url
            page.go_forward()
            assert page.url == return_url
            expect(selected).to_have_attribute("id", target)
            expect(selected).to_be_in_viewport()
            # The explicit return link focuses the row in both modes. On history replay, pageshow
            # restores focus with JavaScript; native history still restores the fragment and scroll.
            if javascript:
                expect(selected).to_be_focused()
                if root == "/reports":
                    another_learner = page.locator(deep).first
                    assert another_learner.get_attribute("id") != target
                    next_url = base + another_learner.get_attribute("href")
                    another_learner.press("Enter")
                    page.wait_for_url(next_url)
                    page.go_back()
                    assert page.url == return_url
                    expect(another_learner).to_be_focused()
                    expect(another_learner).to_be_in_viewport()
            elif page.evaluate("document.activeElement === document.body"):
                page.keyboard.press("Tab")
                expect(page.locator("a[href]:focus, button:focus")).to_be_in_viewport()
    finally:
        context.close()
