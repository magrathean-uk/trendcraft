# What it is for: proves the contractor mark is a label and nothing more: the database holds only member or contractor, only staff (portal_ops) can change it, it changes no row anyone can read, and the portal shows the word where it shows who someone is.
# What uses it: pytest, through ./check.sh.
# What would break without it: a person could mark themselves, a stray value could be stored, the mark could quietly start to grant access, or a staff change could go unrecorded, and every other test would still pass.
import re
import shutil
import uuid
from html import unescape

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app import cli, db
from tests.conftest import as_ops, connect
from tests.db.test_db_isolation import customer_tables_from_catalogue
from tests.web.test_request_flow import (SAME_SITE, audit_rows_for, client, make_member, make_staff,  # noqa: F401
                                     new_caller, user_id_of)


def kind_of(owner_conn, user_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT kind FROM app_users WHERE user_id = %s", [user_id]).fetchone()["kind"]


def mark(owner_conn, user_id, kind="contractor"):
    with as_ops(owner_conn):
        db.set_user_kind(owner_conn, user_id, kind)


def as_user(conn, tenant, object_id):
    conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])


# ---------------------------------------------------------------------------
# The database
# ---------------------------------------------------------------------------

def test_portal_app_reads_its_own_mark_but_can_never_change_it(member_of, customers, app_conn, owner_conn):
    tenant, object_id, user_id = member_of(customers["A"])
    other_tenant, other_object, other_id = member_of(customers["B"])
    mark(owner_conn, other_id)
    with app_conn.transaction():
        as_user(app_conn, tenant, object_id)
        assert app_conn.execute("SELECT kind FROM app_users").fetchall() == [{"kind": "member"}]
        # The same connection may write the columns it is granted, so the refusals below are about kind alone.
        assert app_conn.execute("UPDATE app_users SET last_seen = now() RETURNING user_id").fetchone() == {"user_id": user_id}
    for statement in ("UPDATE app_users SET kind = 'contractor'",
                      f"UPDATE app_users SET kind = 'member' WHERE user_id = '{other_id}'",
                      "UPDATE app_users SET kind = DEFAULT",
                      f"""INSERT INTO app_users (tenant_id, object_id) VALUES ('{tenant}', '{object_id}')
                          ON CONFLICT (tenant_id, object_id) DO UPDATE SET kind = 'contractor'"""):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with app_conn.transaction():
                as_user(app_conn, tenant, object_id)
                app_conn.execute(statement)
    new_tenant, new_object = uuid.uuid4(), uuid.uuid4()
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with app_conn.transaction():
            as_user(app_conn, new_tenant, new_object)
            app_conn.execute("INSERT INTO app_users (tenant_id, object_id, kind) VALUES (%s, %s, 'contractor')",
                             [new_tenant, new_object])
    assert (kind_of(owner_conn, user_id), kind_of(owner_conn, other_id)) == ("member", "contractor")
    # Another person's mark is not even readable: the own-row policy hides their row.
    with app_conn.transaction():
        as_user(app_conn, tenant, object_id)
        assert app_conn.execute("SELECT kind FROM app_users WHERE user_id = %s", [other_id]).fetchall() == []


def test_the_request_reads_the_mark_from_the_users_own_row(member_of, customers, owner_conn):
    tenant, object_id, user_id = member_of(customers["A"])
    with db.customer_request(tenant, object_id) as (_conn, user):
        assert user.is_contractor is False
    mark(owner_conn, user_id)
    with db.customer_request(tenant, object_id) as (_conn, user):
        assert user.is_contractor is True and user.customer_id == customers["A"]


@pytest.mark.parametrize("value", ["staff", "Contractor", "", "member ", None])
def test_the_database_refuses_any_third_value(value, member_of, owner_conn):
    _tenant, _object, user_id = member_of(None)
    with as_ops(owner_conn):  # the two allowed values go through, so the refusal below is about the value
        owner_conn.execute("UPDATE app_users SET kind = 'contractor' WHERE user_id = %s", [user_id])
        owner_conn.execute("UPDATE app_users SET kind = 'member' WHERE user_id = %s", [user_id])
    refused = psycopg.errors.NotNullViolation if value is None else psycopg.errors.CheckViolation
    with pytest.raises(refused):
        with as_ops(owner_conn):
            owner_conn.execute("UPDATE app_users SET kind = %s WHERE user_id = %s", [value, user_id])
    with pytest.raises(ValueError):
        db.set_user_kind(owner_conn, user_id, value)
    assert kind_of(owner_conn, user_id) == "member"


def readable_rows(tenant, object_id, tables):
    """Everything the person's own request transaction reads on every customer table, unfiltered: the customer it
    landed in, and per table (row count, hash of every row)."""
    with db.customer_request(tenant, object_id) as (conn, user):
        return user.customer_id, {table: tuple(conn.execute(sql.SQL(
            "SELECT count(*) AS n, md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) AS h FROM {} AS t"
        ).format(sql.Identifier(*table))).fetchone().values()) for table in tables}


def test_marking_someone_a_contractor_changes_no_row_they_can_read(member_of, customers, owner_conn):
    tables = customer_tables_from_catalogue()
    assert len(tables) >= 8
    member = member_of(customers["A"])
    waiting = member_of(None)
    before = {who: readable_rows(*person[:2], tables) for who, person in (("member", member), ("waiting", waiting))}
    assert before["member"][0] == customers["A"] and all(n for n, _ in before["member"][1].values()), \
        "the member must read rows on every table, or the comparison proves nothing"
    assert before["waiting"][0] is None and all(n == 0 for n, _ in before["waiting"][1].values())
    for person in (member, waiting):
        mark(owner_conn, person[2])
        assert kind_of(owner_conn, person[2]) == "contractor"
    after = {who: readable_rows(*person[:2], tables) for who, person in (("member", member), ("waiting", waiting))}
    assert after == before, "the mark must neither add nor take away a single readable row"


def test_the_mark_appears_in_no_policy(owner_conn):
    found = owner_conn.execute("""SELECT schemaname, tablename, policyname FROM pg_policies
                                  WHERE coalesce(qual, '') ~ '\\mkind\\M' OR coalesce(with_check, '') ~ '\\mkind\\M'""").fetchall()
    assert found == []
    count = owner_conn.execute("SELECT count(*) AS n FROM pg_policies WHERE tablename = 'app_users'").fetchone()["n"]
    assert count >= 3, "the query must see the app_users policies, or it proves nothing"


@pytest.fixture
def database_before_the_mark(urls, tmp_path, monkeypatch):
    """A second throwaway database migrated with the three migrations before this change, snapshot 1 loaded."""
    name = conninfo_to_dict(urls["app"])["dbname"] + "_before_mark"
    owner_url = make_conninfo(urls["owner"], dbname=name)
    with psycopg.connect(urls["admin"], autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER portal_owner").format(sql.Identifier(name)))
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for path in sorted(cli.MIGRATIONS_DIR.glob("*.sql"))[:3]:
        shutil.copy(path, earlier / path.name)
    monkeypatch.setattr(cli, "MIGRATIONS_DIR", earlier)
    assert cli.migrate(owner_url) == ["0001_tables.sql", "0002_isolation.sql", "0003_several_memberships.sql"]
    monkeypatch.undo()
    try:
        yield owner_url
    finally:
        with psycopg.connect(urls["admin"], autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def test_every_existing_user_becomes_a_member(database_before_the_mark):
    owner_url = database_before_the_mark
    with connect(owner_url) as conn, as_ops(conn):
        for staff in (False, True, False):
            conn.execute("INSERT INTO app_users (tenant_id, object_id, is_staff) VALUES (%s, %s, %s)",
                         [uuid.uuid4(), uuid.uuid4(), staff])
    assert cli.migrate(owner_url) == ["0004_contractor_mark.sql", "0005_directory_profiles.sql", "0006_user_status.sql"]
    with connect(owner_url) as conn, as_ops(conn):
        kinds = [r["kind"] for r in conn.execute("SELECT kind FROM app_users")]
    assert kinds == ["member"] * 3


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------

@pytest.fixture
def staff_and_person(new_caller, owner_conn, customers):
    """Staff headers and object ID, then a person holding A: headers, object ID, user ID."""
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    return staff, staff_object, person, person_object, user_id_of(owner_conn, person_object)


def save_access(client, headers, user_id, letters, customers, contractor, extra=SAME_SITE):
    form = {"user_id": str(user_id), "customer_id": [str(customers[letter]) for letter in letters]}
    if contractor:
        form["kind"] = contractor if isinstance(contractor, str) else "contractor"
    return client.post("/admin/access", data=form, headers={**headers, **extra}, follow_redirects=False)


def held_by(owner_conn, user_id):
    with as_ops(owner_conn):
        return {r["customer_id"] for r in owner_conn.execute("SELECT customer_id FROM membership WHERE user_id = %s",
                                                             [user_id])}


def mark_rows(owner_conn, object_id):
    return [(r["outcome"], r["customer_id"], r["target_id"]) for r in audit_rows_for(owner_conn, object_id)
            if r["event"] == "contractor mark"]


def test_staff_set_and_clear_the_mark_each_with_an_audit_row(client, staff_and_person, owner_conn, customers):
    staff, staff_object, _person, _object, user_id = staff_and_person
    for contractor, expected in ((True, "contractor"), (True, "contractor"), (False, "member"), (False, "member")):
        reply = save_access(client, staff, user_id, "A", customers, contractor)
        assert (reply.status_code, reply.headers["location"]) == (303, "/admin")
        assert kind_of(owner_conn, user_id) == expected
        assert held_by(owner_conn, user_id) == {customers["A"]}, "the mark alone changes no membership"
    u = str(user_id)
    assert mark_rows(owner_conn, staff_object) == [("marked as contractor", None, u), ("contractor mark cleared", None, u)]
    assert not [r for r in audit_rows_for(owner_conn, staff_object) if r["event"] == "staff assign"]
    # Saved together with the customers: one Save gives B and marks, each change its own row.
    assert save_access(client, staff, user_id, "AB", customers, True).status_code == 303
    assert (kind_of(owner_conn, user_id), held_by(owner_conn, user_id)) == ("contractor", {customers["A"], customers["B"]})
    rows = [(r["event"], r["outcome"]) for r in audit_rows_for(owner_conn, staff_object)][-2:]
    assert rows == [("staff assign", "membership assigned"), ("contractor mark", "marked as contractor")]


@pytest.mark.parametrize("value", ["staff", "Contractor", "member\n", "1"])
def test_an_unknown_kind_changes_nothing(value, client, staff_and_person, owner_conn, customers):
    staff, staff_object, _person, _object, user_id = staff_and_person
    reply = save_access(client, staff, user_id, "AB", customers, value)
    assert reply.status_code == 404
    assert (kind_of(owner_conn, user_id), held_by(owner_conn, user_id)) == ("member", {customers["A"]})
    assert mark_rows(owner_conn, staff_object) == []


def test_a_non_staff_caller_cannot_mark_anyone(client, staff_and_person, owner_conn, customers):
    _staff, _staff_object, person, person_object, user_id = staff_and_person
    not_found = client.get("/unknown-address", headers=person)
    reply = save_access(client, person, user_id, "A", customers, True)
    assert (reply.status_code, reply.content) == (404, not_found.content)
    assert kind_of(owner_conn, user_id) == "member"
    assert [r["outcome"] for r in audit_rows_for(owner_conn, person_object)
            if r["event"] in ("staff assign", "contractor mark")] == ["staff access refused"]


@pytest.mark.parametrize("extra", [{}, {"Origin": "https://elsewhere.example.invalid"}, {"Sec-Fetch-Site": "cross-site"}])
def test_a_cross_site_mark_is_refused_audited_and_changes_nothing(extra, client, staff_and_person, owner_conn, customers):
    staff, staff_object, _person, _object, user_id = staff_and_person
    mark(owner_conn, user_id)
    for contractor in (True, False):
        reply = save_access(client, staff, user_id, "A", customers, contractor, extra=extra)
        assert reply.status_code == 403
    assert kind_of(owner_conn, user_id) == "contractor"
    assert mark_rows(owner_conn, staff_object) == []
    assert [r["outcome"] for r in audit_rows_for(owner_conn, staff_object)] == ["cross-site form refused"] * 2


def register_row(page, user_id):
    rows = re.findall(rf'<a class="sheet-list-link" href="/admin/users/{user_id}">.*?</a>', page, re.S)
    assert len(rows) == 1
    return rows[0]


def test_admin_shows_the_word_for_contractors_and_a_tick_box_for_everyone(client, staff_and_person, new_caller,
                                                                           owner_conn, customers):
    staff, _staff_object, _person, _object, member_id = staff_and_person
    _headers, contractor_object = new_caller()
    make_member(owner_conn, contractor_object, customers["A"])
    make_member(owner_conn, contractor_object, customers["B"])
    contractor_id = user_id_of(owner_conn, contractor_object)
    mark(owner_conn, contractor_id)
    _headers, waiting_object = new_caller()
    mark(owner_conn, user_id_of(owner_conn, waiting_object))
    page = client.get("/admin", headers=staff).text
    tick = r'<input type="checkbox" name="kind" value="contractor"( checked)?>'
    contractor_detail = client.get(f"/admin/users/{contractor_id}", headers=staff).text
    member_detail = client.get(f"/admin/users/{member_id}", headers=staff).text
    assert "Contractor" in register_row(page, contractor_id) and 'action="/admin/access"' not in page
    assert re.findall(tick, contractor_detail) == [" checked"]
    assert "Contractor" not in register_row(page, member_id) and re.findall(tick, member_detail) == [""]
    ticked = set(re.findall(r'<input type="checkbox" name="customer_id" value="([^"]+)" checked>', contractor_detail))
    assert ticked == {str(customers["A"]), str(customers["B"])}
    waiting_row = register_row(page, user_id_of(owner_conn, waiting_object))
    assert "Contractor" in waiting_row and "No organisations" in waiting_row
    with as_ops(owner_conn):
        contractors = owner_conn.execute("""SELECT count(*) AS n FROM app_users u WHERE kind = 'contractor'
                                            AND EXISTS (SELECT 1 FROM membership m WHERE m.user_id = u.user_id)""").fetchone()["n"]
    assert contractors >= 1
    note = f"Including {contractors:,} contractor" + ("" if contractors == 1 else "s")
    page = client.get("/admin/operations", headers=staff).text
    assert re.search(r'<dt class="figure-label"><svg[^>]*><use[^>]*/></svg><span>With access</span></dt>.*?' + re.escape(note), page, re.S)
    assert page.count('class="figure-label"') == 4, "the count fits the four figures; no fifth"


# ---------------------------------------------------------------------------
# The person's own view
# ---------------------------------------------------------------------------

def menu_role(page):
    return unescape(re.search(r'<span class="menu-role">([^<]*)</span>', page).group(1))


def account_page_lines(page):
    head = unescape(re.search(r'<p class="head-meta">([^<]*)</p>', page).group(1))
    access = unescape(re.search(r'<span>Access</span></dt><dd>([^<]*)</dd>', page).group(1))
    return head, access


@pytest.mark.parametrize("contractor", [False, True])
def test_the_word_shows_under_a_contractors_name_and_not_a_members(contractor, client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    make_member(owner_conn, object_id, customers["A"])
    make_member(owner_conn, object_id, customers["B"])
    if contractor:
        mark(owner_conn, user_id_of(owner_conn, object_id))
    expected = "Contractor" if contractor else "Customer member"
    for path in ("/", "/orders", "/me"):
        page = client.get(path, headers=headers).text
        assert menu_role(page) == expected, path
        assert ("Contractor" in page) is contractor, path
    # My account's head names the organisation; the role is the Access line.
    assert account_page_lines(client.get("/me", headers=headers).text)[1] == expected


def test_staff_and_waiting_contractors_keep_the_rest_of_their_line(client, new_caller, owner_conn, customers):
    staff, staff_object = new_caller()
    make_staff(owner_conn, staff_object)
    make_member(owner_conn, staff_object, customers["A"])
    waiting, waiting_object = new_caller()
    for object_id in (staff_object, waiting_object):
        mark(owner_conn, user_id_of(owner_conn, object_id))
    assert menu_role(client.get("/admin", headers=staff).text) == "Staff and contractor"
    assert account_page_lines(client.get("/me", headers=waiting).text) == ("Not assigned", "Contractor, awaiting access")
    assert "not yet assigned" in client.get("/", headers=waiting).text, "the mark grants no access"


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def run_cli(monkeypatch, command, tenant, object_id):
    monkeypatch.setenv("PORTAL_ACCESS_TENANT_ID", str(tenant))
    monkeypatch.setenv("PORTAL_ACCESS_OBJECT_ID", str(object_id))
    cli.main(["cli", command])


def test_the_command_line_marks_and_unmarks_by_tenant_and_object_id(monkeypatch, capsys, owner_conn):
    tenant, object_id = uuid.uuid4(), uuid.uuid4()
    run_cli(monkeypatch, "mark-contractor", tenant, object_id)  # before their first sign-in: the user is made
    with as_ops(owner_conn):
        user = owner_conn.execute("SELECT user_id, kind, is_staff FROM app_users WHERE tenant_id = %s AND object_id = %s",
                                  [tenant, object_id]).fetchone()
        held = owner_conn.execute("SELECT count(*) AS n FROM membership WHERE user_id = %s", [user["user_id"]]).fetchone()["n"]
    assert (user["kind"], user["is_staff"], held) == ("contractor", False, 0)
    run_cli(monkeypatch, "mark-contractor", tenant, object_id)
    run_cli(monkeypatch, "unmark-contractor", tenant, object_id)
    assert kind_of(owner_conn, user["user_id"]) == "member"
    assert capsys.readouterr().out.splitlines() == ["mark-contractor: contractor", "mark-contractor: contractor already",
                                                    "unmark-contractor: member"]
    with as_ops(owner_conn):
        rows = [(r["event"], r["outcome"], r["route"]) for r in owner_conn.execute(
            "SELECT * FROM audit WHERE target_id = %s ORDER BY at", [str(user["user_id"])])]
    assert rows == [("contractor mark", "marked as contractor", "command line"),
                    ("contractor mark", "contractor mark cleared", "command line")]
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, "unmark-contractor", uuid.uuid4(), uuid.uuid4())
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, "mark-contractor", "not-an-id", object_id)
