# What it is for: proves the organisation switcher in a browser, and that nothing of one customer stays on a page after a switch in another tab or a restored page.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a person with two customers could be left looking at the first customer's records after switching, and the route tests could not see it.

"""What each test here proves, and what an engine cannot do:

- test_organisation_switcher: a person with two customers switches from the rail with the keyboard alone (three
  engines at 1440px, with and without JavaScript) and from the phone's account menu (three engines at 390px); the
  switcher sits above the account button at the account button's height, the current
  current organisation is bold, Escape closes it, and after the switch the organisation picker and
  the records are the other customer's, with nothing of the first left on the page. One customer: no switcher.
"""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from tests.browser.conftest import ENGINES, SCREENSHOTS
from tests.browser.probes import CLIPPED_TEXT, new_context, RESTORE, REVEAL_OUTCOME, settle, SHOWN
from tests.conftest import as_ops, connect


def dual_starts_in_customer_a(urls, portal):
    with connect(urls["owner"]) as conn, as_ops(conn):
        conn.execute("UPDATE app_users SET chosen_customer_id = NULL WHERE object_id = %s", [portal["object_ids"]["dual"]])


def tab_key(engine, back=False):
    """WebKit on macOS tabs only to text fields unless full keyboard access is on; Option+Tab reaches every control."""
    return ("Alt+" if engine == "webkit" else "") + ("Shift+Tab" if back else "Tab")


def focus_option_named(page, name, step):
    """Move the keyboard focus among the open list's options with the given key until it is on the named one."""
    for _ in range(6):
        if page.evaluate("n => (document.activeElement.textContent || '').trim() === n", name):
            return
        page.keyboard.press(step)
    raise AssertionError(f"the keyboard never reached {name}")


@pytest.mark.parametrize(("engine", "width", "javascript"),
                         [(engine, 1440, True) for engine in ENGINES] + [(engine, 1440, False) for engine in ENGINES]
                         + [(engine, 390, True) for engine in ENGINES])
def test_organisation_switcher(portal, browsers, urls, customers, engine, width, javascript):
    dual_starts_in_customer_a(urls, portal)
    with connect(urls["owner"]) as conn, as_ops(conn):
        names = {letter: conn.execute("SELECT name FROM customers WHERE customer_id = %s",
                                      [customers[letter]]).fetchone()["name"] for letter in "AB"}
        refs = {letter: [r["reference"] for r in conn.execute("SELECT reference FROM orders WHERE customer_id = %s",
                                                              [customers[letter]])] for letter in "AB"}
    context, base = new_context(browsers(engine), portal, "dual", width, cookies={"theme": "dark"}, javascript=javascript)
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        if javascript:
            settle(page)
        main = page.locator("main")
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        assert any(ref in main.text_content() for ref in refs["A"])
        if width >= 768:
            switcher = page.locator(".org-switch-rail")
            summary = switcher.locator("summary")
            account = page.locator(".account-button-wide")
            boxes = [each.bounding_box() for each in (summary, account)]
            assert boxes[0]["y"] < boxes[1]["y"], "the switcher sits above the account"
            # The account button's row: the same minimum height and type; a name too long for one line wraps to two,
            # as the account button's own name does.
            row = "el => getComputedStyle(el).minHeight"
            text = "el => { const s = getComputedStyle(el); return [s.fontSize, s.fontWeight, s.lineHeight]; }"
            assert summary.evaluate(row) == account.evaluate(row), "the switcher is one rail row, as the account button is"
            assert summary.locator(".org-text").evaluate(text) == account.locator(".account-text").evaluate(text)
            line = float(summary.evaluate("el => getComputedStyle(el.querySelector('.org-text')).lineHeight").removesuffix("px"))
            assert boxes[0]["height"] >= boxes[1]["height"] - 0.5 and boxes[0]["height"] <= boxes[1]["height"] + 2 * line
            assert abs(boxes[0]["x"] - boxes[1]["x"]) < 1 and abs(boxes[0]["width"] - boxes[1]["width"]) < 1
            assert summary.get_attribute("aria-label") == f"Organisation: {names['A']}"
            summary.focus()
            page.keyboard.press("Enter")
            expect(switcher).to_have_attribute("open", "")
            if javascript:
                expect(switcher.locator(".org-option[aria-current='true']")).to_be_focused()
                page.keyboard.press("Escape")
                expect(switcher).not_to_have_attribute("open", "")
                expect(summary).to_be_focused()
                page.keyboard.press("Enter")
                expect(switcher).to_have_attribute("open", "")
        else:
            page.locator(".account-button-compact").focus()
            page.keyboard.press("Enter")
            menu = page.locator("#account-popover")
            assert menu.get_attribute("inert") is None
            switcher = menu.locator(".org-switch-menu")
            assert menu.locator(".menu-facts").is_hidden(), "on a phone the switcher stands in for the customer fact"
            # The menu lists the organisations directly; no second button repeats the current one.
            summary = switcher.locator("summary")
            expect(summary).to_be_hidden()
            expect(switcher.locator(".org-option").first).to_be_visible()
            assert switcher.locator(".org-option").first.evaluate("el => el.offsetHeight") >= 44
            if javascript:  # the arrow keys start from the current organisation
                switcher.locator(".org-option[aria-current='true']").focus()
        options = switcher.locator(".org-option")
        expect(options).to_have_count(2)
        for index in range(2):
            option = options.nth(index)
            current = option.get_attribute("aria-current") == "true"
            # One square tick box per row, ticked on the current organisation only; the name is not bold as well.
            tick = option.locator(".org-tick")
            assert tick.evaluate("el => el.offsetWidth") == 16
            assert tick.evaluate("el => getComputedStyle(el, '::before').visibility") == ("visible" if current else "hidden")
            assert int(option.locator(".org-option-name").evaluate("el => getComputedStyle(el).fontWeight")) < 600
            assert option.evaluate("el => el.offsetHeight") >= (44 if width < 768 else 36)
            assert (option.text_content().strip() == names["A"]) == current
        if javascript:
            assert page.evaluate(CLIPPED_TEXT) == []
        # The other organisation, chosen with the keyboard alone.
        if javascript:  # the arrow keys move within the open list
            focus_option_named(page, names["B"], "ArrowUp" if names["B"] < names["A"] else "ArrowDown")
        else:  # without JavaScript the focus is still on the summary, and Tab walks the list in order
            focus_option_named(page, names["B"], tab_key(engine))
        with page.expect_navigation():
            page.keyboard.press("Enter")
        assert page.url == base + "/orders"
        if javascript:
            settle(page)
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["B"]
        shown = main.text_content()
        assert any(ref in shown for ref in refs["B"]), "the other customer's orders"
        assert not any(ref in shown for ref in refs["A"]), "an order of the first customer is still on the page"
        assert names["A"] not in shown, "the first customer's name is still on the page"
        assert summary.get_attribute("aria-label") == f"Organisation: {names['B']}"
        page.screenshot(path=SCREENSHOTS / f"switched-{width}-dark-{engine}{'' if javascript else '-no-js'}.png")
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_one_customer_has_no_switcher(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440)
    try:
        page = context.new_page()
        page.goto(base + "/")
        assert page.locator("[data-org-switch]").count() == 0
        foot = page.locator(".sidebar .rail-foot")
        expect(foot.locator(":scope > *")).to_have_count(1)
        expect(foot.locator(".account-button-wide")).to_be_visible()
    finally:
        context.close()


# ---------------------------------------------------------------------------
# One customer per page: nothing a background request or a restored page brings may belong to another customer
# ---------------------------------------------------------------------------

def customer_names(urls, customers):
    with connect(urls["owner"]) as conn, as_ops(conn):
        return {letter: conn.execute("SELECT name FROM customers WHERE customer_id = %s",
                                     [customers[letter]]).fetchone()["name"] for letter in "AB"}


def switch_elsewhere(context, base, customer_id):
    """The same person switches in another tab: the same sign-in, a same-origin form post."""
    reply = context.request.post(base + "/switch", form={"customer_id": str(customer_id), "return_to": "/"},
                                 headers={"Origin": base}, max_redirects=0)
    assert reply.status == 303


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_status_counts_the_rows_left(portal, browsers, engine):
    """The status read to screen readers counts the rows the live search left, not the rows it moved out of its
    reply (which always came to none)."""
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        page.locator("#people-search").press_sequentially("an")
        status = page.locator("[data-people-search-status]")
        expect(status).to_have_text(re.compile(r"^[1-9][0-9]* results?$"))
        shown = page.locator(".learning-person-row").count()
        expect(status).to_have_text(f"{shown} result" + ("" if shown == 1 else "s"))
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_focus_and_empty_results_keep_their_context(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        # The figures are a definition list; its visible scope remains on the page during search.
        expect(page.get_by_text("Organisation totals")).to_be_visible()
        search = page.locator("#people-search")
        page.get_by_role("link", name="Learners", exact=True).focus()
        page.keyboard.press("Tab")
        expect(search).to_be_focused()
        expect(search).to_have_css("outline-width", "1px")
        keyboard_outline = search.evaluate("field => getComputedStyle(field).outlineColor")
        assert keyboard_outline != "rgba(0, 0, 0, 0)"
        search.click()
        expect(search).to_have_css("outline-color", "rgba(0, 0, 0, 0)")
        page.get_by_role("button", name="Search", exact=True).focus()
        page.keyboard.press("Shift+Tab")
        expect(search).to_be_focused()
        expect(search).to_have_css("outline-color", keyboard_outline)
        search.fill("no matching person xyz")
        expect(page.get_by_text("No matching people.")).to_be_visible()
        expect(page.locator(".learning-people-count")).to_have_count(0)
        expect(page.get_by_role("link", name="Clear", exact=True)).to_be_visible()
        expect(page.get_by_text("Organisation totals")).to_be_visible()
        expect(search).to_be_focused()
    finally:
        context.close()


PEOPLE_ROWS = """() => [...document.querySelectorAll('.learning-person-row')].map(row => {
    const role = row.querySelector('.people-role, .visually-hidden');
    const text = role ? role.textContent.trim().replace(/^Role\\s+/, '') : '';
    return { name: row.querySelector('.sheet-row-title').textContent.trim(),
             role: text === 'No role recorded' ? '' : text, href: row.getAttribute('href') };
})"""


PEOPLE_GROUPS = """() => [...document.querySelectorAll('.people-group')].map(group => [
    group.dataset.peopleKey, group.querySelector('.sheet-count')?.textContent ?? null,
    group.querySelectorAll('.learning-person-row').length])"""


def matching_people(rows, query):
    """The rows the server's own rule keeps: every word of the search in the name and role, ignoring case."""
    terms = query.casefold().split()
    return [row for row in rows if all(term in f"{row['name']} {row['role']}".casefold() for term in terms)]


def shown_people(page):
    return [{key: row[key] for key in ("name", "role")} for row in page.evaluate(PEOPLE_ROWS)]


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_narrows_and_restores_rows_before_the_server_replies(portal, browsers, engine):
    """Typing narrows the rows already on the page by name and role, and emptying the box brings them back, while
    every search request is held unanswered and while the browser is offline."""
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        settle(page)
        everyone = shown_people(page)
        groups_at_first = page.evaluate(PEOPLE_GROUPS)
        with_role = next(row for row in everyone if row["role"])
        name_search = everyone[-1]["name"]
        role_search = with_role["role"]
        both_search = f"{with_role['name'].split()[0]} {with_role['role']}"
        searches = [name_search, role_search, both_search]
        for query in searches:
            assert 0 < len(matching_people(everyone, query)) < len(everyone), query
        held = []
        page.route(re.compile(r"/people\?.*\bq="), lambda route: held.append(route))
        search = page.locator("#people-search")
        rows = page.locator(".learning-person-row")
        status = page.locator("[data-people-search-status]")
        search.click()
        for query in searches:
            expected = matching_people(everyone, query)
            search.press_sequentially(query)
            expect(rows).to_have_count(len(expected), timeout=1500)
            assert shown_people(page) == [{"name": r["name"], "role": r["role"]} for r in expected]
            page.wait_for_timeout(400)  # past the 180 ms wait: the request is out, and still unanswered
            assert held, "the search never asked the server"
            assert len(rows.all()) == len(expected)
            expect(status).to_have_text(f"{len(expected)} result" + ("" if len(expected) == 1 else "s"))
            assert f"q={query.replace(' ', '+')}" in page.url
            assert all(parse_qs(urlsplit(row["href"]).query)["q"] == [query] for row in page.evaluate(PEOPLE_ROWS))
            clear = page.get_by_role("link", name="Clear", exact=True)
            expect(clear).to_be_visible()
            page.route(re.compile(r"/people$"), lambda route: held.append(route))
            clear.click(no_wait_after=True)
            expect(search).to_have_value("")
            expect(search).to_be_focused()
            expect(rows).to_have_count(len(everyone), timeout=1500)
            assert shown_people(page) == everyone
            expect(page.get_by_role("link", name="Clear", exact=True)).to_be_hidden()
            expect(page).not_to_have_url(re.compile(r"[?&]q="))  # the address follows the pause in typing
            page.unroute(re.compile(r"/people$"))
        nobody = "no matching person xyz"
        search.press_sequentially(nobody)
        expect(page.get_by_text("No matching people.")).to_be_visible(timeout=1500)
        expect(rows).to_have_count(0)
        for _ in nobody:  # backspace, key by key
            search.press("Backspace")
        expect(rows).to_have_count(len(everyone), timeout=1500)
        expect(search).to_be_focused()
        # The last answer still wins: the server's rows replace the quick ones.
        search.fill(role_search)
        expected = matching_people(everyone, role_search)
        expect(rows).to_have_count(len(expected), timeout=1500)
        page.wait_for_timeout(400)
        try:
            held[-1].continue_()
        except Exception:
            pass  # a request the search had already given up on
        expect(status).to_have_text(f"{len(expected)} result" + ("" if len(expected) == 1 else "s"))
        assert shown_people(page) == [{"name": r["name"], "role": r["role"]} for r in expected]
        # After two completed refreshes the quick rows are still drawn once: each group once, its count its rows.
        page.unroute_all(behavior="ignoreErrors")
        search.fill("")
        expect(page.locator(".learning-people-count")).to_have_count(0)
        for query in (name_search, role_search):
            search.fill(query)
            expect(page.locator(".learning-people-count").first).to_be_visible()  # the server's reply is drawn
            search.fill("")
            expect(page.locator(".learning-people-count")).to_have_count(0)  # and its reply to no search
            assert page.evaluate(PEOPLE_GROUPS) == groups_at_first
        for query in (role_search, both_search):
            search.fill(query)
            groups = page.evaluate(PEOPLE_GROUPS)
            assert len({group[0] for group in groups}) == len(groups), groups
            assert all(count in (None, str(rows)) and rows for _, count, rows in groups), groups
        search.fill("")
        expect(page.locator(".learning-people-count")).to_have_count(0)
        # Offline: the quick rows still narrow and restore; the status says the live search is down.
        context.set_offline(True)
        search.fill(name_search)
        expect(rows).to_have_count(len(matching_people(everyone, name_search)), timeout=1500)
        expect(status).to_contain_text("Live search is unavailable")
        search.fill("")
        expect(rows).to_have_count(len(everyone), timeout=1500)
        context.set_offline(False)
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_leaves_rows_alone_until_an_input_method_composition_ends(portal, browsers, engine):
    context, base = new_context(browsers(engine), portal, "a", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        settle(page)
        everyone = shown_people(page)
        query = everyone[-1]["name"]
        page.route(re.compile(r"/people\?.*\bq="), lambda route: None)
        rows = page.locator(".learning-person-row")
        page.locator("#people-search").evaluate("""(field, text) => {
            field.focus();
            field.dispatchEvent(new CompositionEvent('compositionstart'));
            field.value = text;
            field.dispatchEvent(new InputEvent('input', { bubbles: true, isComposing: true, data: text, inputType: 'insertCompositionText' }));
        }""", query)
        page.wait_for_timeout(400)
        assert len(rows.all()) == len(everyone), "half-typed composition text filtered the rows"
        page.locator("#people-search").evaluate("field => field.dispatchEvent(new CompositionEvent('compositionend', { data: field.value }))")
        expected = matching_people(everyone, query)
        expect(rows).to_have_count(len(expected), timeout=1500)
        assert shown_people(page) == [{"name": r["name"], "role": r["role"]} for r in expected]
    finally:
        context.close()


@pytest.mark.parametrize("engine", ENGINES)
def test_people_search_after_a_switch_in_another_tab_reloads_the_whole_page(portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        settle(page)
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        switch_elsewhere(context, base, customers["B"])
        page.locator("#people-search").press_sequentially("a")
        # The results now come from B, so the heading, the figures and everything else must be B's too.
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"], timeout=8000)
        assert names["A"] not in page.locator("main").text_content()
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_reports_check_for_updates_after_a_switch_in_another_tab_reloads_the_whole_page(
        portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/reports")
        settle(page)
        check = page.locator("[data-report-check]")
        if check.count() == 0:
            pytest.skip("customer A has no running programme to check")
        switch_elsewhere(context, base, customers["B"])
        check.click()
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"], timeout=8000)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_a_page_restored_from_the_back_forward_cache_shows_nothing_until_confirmed(
        portal, browsers, urls, customers, engine):
    """The browser's own back/forward cache cannot be forced in every engine, so its two events are sent by hand:
    the page as the cache keeps it after pagehide, then as it comes back with pageshow."""
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/orders")
        settle(page)
        # Still A's: hidden while it is in the cache, shown again once a fresh request confirms A, with no reload.
        page.evaluate("window.__sameDocument = true")
        page.evaluate(RESTORE, False)
        assert not page.evaluate(SHOWN), "a page put into the cache keeps its customer's records visible"
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        page.wait_for_function(SHOWN, timeout=8000)
        assert page.evaluate("window.__sameDocument === true"), "an unchanged customer must not reload the page"
        assert page.locator(".org-switch-rail .org-text").text_content().strip() == names["A"]
        # Switched to B in another tab while the page was cached: it reloads and shows B, never A's orders.
        page.evaluate(RESTORE, False)
        switch_elsewhere(context, base, customers["B"])
        with page.expect_navigation():
            page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"])
        assert page.evaluate(SHOWN)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)


@pytest.mark.parametrize("engine", ENGINES)
def test_no_view_transition_runs_across_a_switch(portal, browsers, urls, customers, engine):
    dual_starts_in_customer_a(urls, portal)
    names = customer_names(urls, customers)
    context, base = new_context(browsers(engine), portal, "dual", 1440)
    context.add_init_script(REVEAL_OUTCOME)
    try:
        page = context.new_page()
        page.goto(base + "/")
        settle(page)
        page.get_by_role("link", name="Orders", exact=True).first.click()
        page.wait_for_url(base + "/orders")
        settle(page)
        native_transition = page.evaluate("window.__reveal") == "ran"
        fallback_class = re.compile(r"\borders-fade-in\b")
        if not native_transition:
            expect(page.locator("html")).to_have_class(fallback_class)
        switcher = page.locator(".org-switch-rail")
        switcher.locator("summary").click()
        if native_transition:
            # While the list is open, CSS prevents the capture even without scripting.
            assert page.evaluate("""() => [document.documentElement, document.querySelector('.sidebar')]
                .map(el => getComputedStyle(el).viewTransitionName)""") == ["none", "none"]
        with page.expect_navigation():
            switcher.locator(".org-option", has_text=names["B"]).click()
        expect(page.locator(".org-switch-rail .org-text")).to_have_text(names["B"])
        if native_transition:
            page.wait_for_function("() => window.__reveal !== 'pending'")
            assert page.evaluate("window.__reveal") in ("none", "skipped"), "A's page crossfaded into B's"
        else:
            expect(page.locator("html")).not_to_have_class(fallback_class)
            page.locator(".sidebar").get_by_role("link", name="Overview", exact=True).click()
            page.wait_for_url(base + "/")
            page.locator(".sidebar").get_by_role("link", name="Orders", exact=True).click()
            page.wait_for_url(base + "/orders")
            expect(page.locator("html")).to_have_class(fallback_class)
    finally:
        context.close()
        dual_starts_in_customer_a(urls, portal)
