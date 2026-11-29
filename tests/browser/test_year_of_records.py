# What it is for: proves the pages still hold their shape with a full year of demo records, on their own app and a database reset with PORTAL_DEMO_HISTORY=1.
# What uses it: pytest, through ./check.sh (the full run, not --quick).
# What would break without it: a long list, a wide chart or a long money figure could break a page that looks fine on the small seeded data.

"""What each test here proves, and what an engine cannot do:

- test_a_year_of_records_holds_its_shape (its own app on a database reset with PORTAL_DEMO_HISTORY=1, Chromium at
  1440 and 390px): no sideways scroll, twelve-month charts in one row, money never wraps, side and main heading
  lines level, each stacked bar's parts add up to its printed total, one colour per course on every page.
- test_people_with_a_year_of_records (the same app, 1440 and 390px): no sideways scroll, learners grouped by role in
  alphabetical order, column labels on one line, every row one height whatever its Latest cell holds, a contact's
  role never runs into their portrait, and live search hides a role group whose rows all drop out.
"""

import os
import pathlib
import tempfile
import urllib.error
import urllib.request
import uuid

import pytest

from app import cli, db, identity
from tests.browser.conftest import ALLOWED_TENANT, principal_header, start_app
from tests.browser.probes import new_context, PEOPLE_SHAPE, YEAR_SHAPE
from tests.conftest import as_ops, connect

PORTRAIT = pathlib.Path(__file__).resolve().parents[2] / "app" / "static" / "favicon.png"


@pytest.fixture(scope="module")
def history_portal(urls, customers):
    """A second app on its own database, reset with PORTAL_DEMO_HISTORY=1 (a year of programmes, learners and
    orders on top of snapshot 1), with Maren as a member of customer A and the first of its contacts given a
    directory portrait. Dropped afterwards."""
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    name = conninfo_to_dict(urls["app"])["dbname"] + "_year"
    app_url = make_conninfo(urls["app"], dbname=name)
    owner_url = make_conninfo(urls["owner"], dbname=name)

    def drop():
        with connect(urls["admin"]) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))

    drop()
    cli.bootstrap(urls["admin"], app_url, owner_url)
    cli.migrate(owner_url)
    before = os.environ.get("PORTAL_DEMO_HISTORY")
    os.environ["PORTAL_DEMO_HISTORY"] = "1"
    try:
        cli.reset(owner_url)
    finally:
        if before is None:
            os.environ.pop("PORTAL_DEMO_HISTORY")
        else:
            os.environ["PORTAL_DEMO_HISTORY"] = before
    object_id = str(uuid.uuid4())
    logs = pathlib.Path(tempfile.mkdtemp(prefix="design-year-"))
    server, url = start_app({"PORTAL_LOCAL_IDENTITY": f"a={ALLOWED_TENANT}:{object_id}:Maren",
                             "DATABASE_URL": app_url, "OWNER_DATABASE_URL": owner_url,
                             "PORTAL_DEMO_HISTORY": "1"}, logs / "portal.log")  # its own sync keeps the year
    try:
        request = urllib.request.Request(url + "/me", headers={"Cookie": f"{identity.LOCAL_COOKIE}=a"})
        try:
            urllib.request.urlopen(request, timeout=10)
        except urllib.error.HTTPError:
            pass  # not assigned yet: the visit has recorded the user, which is all it is for
        with connect(owner_url) as conn, as_ops(conn):
            customer = conn.execute("SELECT customer_id FROM customers WHERE name = %s",
                                    ["Larkspur & Vane LLP"]).fetchone()["customer_id"]
            user_id = conn.execute("SELECT user_id FROM app_users WHERE object_id = %s", [object_id]).fetchone()["user_id"]
            db.assign_user_to_customer(conn, user_id, customer)
            conn.execute("UPDATE people SET directory_tenant_id = %s, directory_object_id = %s, directory_display_name = full_name, "
                         "directory_photo = %s, directory_photo_type = 'image/png' WHERE person_id = (SELECT person_id FROM people "
                         "WHERE customer_id = %s AND kind = 'contact' ORDER BY full_name LIMIT 1)",
                         [ALLOWED_TENANT, uuid.uuid4(), PORTRAIT.read_bytes(), customer])
        yield {"url": url, "header": principal_header(ALLOWED_TENANT, str(uuid.uuid4()), "Robin")}
    finally:
        server.terminate()
        server.wait(timeout=10)
        drop()


@pytest.mark.parametrize("width", (1440, 390))
def test_a_year_of_records_holds_its_shape(history_portal, browsers, width):
    """With a year of records the pages keep their shape: no sideways scroll, every twelve-month chart is one row,
    no amount of money wraps, the side and main heading lines are level (desktop) and every heading is one line,
    each stacked bar's parts add up to the total printed over it, and a course has one colour on every page."""
    context, base = new_context(browsers("chromium"), history_portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        colours = {}
        for path in ("/", "/orders", "/products", "/reports"):
            page.goto(base + path)
            shape = page.evaluate(YEAR_SHAPE)
            assert shape["scroll"] <= 0, (path, width, shape["scroll"])
            # The completions chart lives on Reports only; Overview and Courses draw none.
            assert all(c["months"] == 12 and c["rows"] == 1 for c in shape["charts"]), (path, shape["charts"])
            assert shape["charts"] or path in ("/", "/products"), (path, shape["charts"])
            assert all(m["lines"] == 1 for m in shape["money"]), (path, width, shape["money"])
            assert all(s["printed"] == s["parts"] for s in shape["stacks"]), (path, shape["stacks"])
            if path not in ("/", "/products"):
                assert len(shape["stacks"]) >= 6, (path, "the year should fill the chart", shape["stacks"])
            if width >= 1024:
                assert shape["main"] is not None and shape["aside"] is not None, path
                assert abs(shape["main"] - shape["aside"]) < 1, (path, shape["main"], shape["aside"])
                assert all(height == 48 for height in shape["heads"]), (path, shape["heads"])
            for name, tokens in shape["courses"].items():
                colours.setdefault(name, {})[path] = tokens
        assert colours, "no course colours found"
        for name, by_page in colours.items():
            assert len({token for tokens in by_page.values() for token in tokens}) == 1, (name, by_page)
        shared = [name for name, by_page in colours.items() if len(by_page) == 3]  # Overview draws no course colours
        assert len(shared) >= 3, colours
    finally:
        context.close()


@pytest.mark.parametrize("width", (1440, 390))
def test_people_with_a_year_of_records(history_portal, browsers, width):
    """People with a year of records: learners split by role, alphabetical, under the contacts; nothing scrolls
    sideways; column labels stay on one line; a status in Latest does not make its row taller than a date does; live
    search leaves only the groups that still have rows; a role on the line under a name keeps clear of the portrait."""
    context, base = new_context(browsers("chromium"), history_portal, "a", width, reduced_motion="reduce")
    try:
        page = context.new_page()
        page.goto(base + "/people")
        shape = page.evaluate(PEOPLE_SHAPE)
        assert shape["scroll"] <= 0, shape["scroll"]
        assert shape["groups"][0] == "Organisation contacts", shape["groups"]
        contact_name = page.locator("[data-people-key=contacts] .people-name .sheet-row-title").first.inner_text()
        roles = shape["groups"][1:]
        assert len(roles) >= 5 and roles == sorted(roles, key=str.casefold), roles
        assert all(shape["heads"]), shape["heads"]
        assert len(set(shape["heights"])) == 1 and len(shape["heights"]) > 20, (len(shape["heights"]), sorted(set(shape["heights"])))
        assert shape["portraits"] >= 1 and shape["role_over_portrait"] == [], shape["role_over_portrait"]
        page.fill("#people-search", roles[0])
        page.wait_for_function("name => [...document.querySelectorAll('.people-group-title')]"
                               ".map(n => n.firstChild.textContent.trim()).join('|') === name",
                               arg=roles[0])  # the contacts group has no row for a role, so it goes too
        assert page.evaluate(PEOPLE_SHAPE)["rows"] >= 1
        search = page.locator("#people-search")
        search.fill(contact_name)
        page.locator(".register-people:not(.register-people-grouped) .people-group-title").wait_for()
        assert page.locator(".people-group-title").all_text_contents()[0].startswith("Organisation contacts")
        search.fill("")
        assert page.locator(".register-people-grouped").count() == 1
    finally:
        context.close()
