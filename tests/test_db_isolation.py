# What it is for: proves, against a real database, that one customer can never read or change another customer's rows (acceptance check 2).
# What uses it: pytest, through check.sh and the pipeline.
# What would break without it: a policy mistake could leak one firm's orders to another and every other test would still pass.

import os
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import PoolTimeout

from app import db
from checks.build_check import customer_tables, rows
from tests.conftest import as_ops, connect


def customer_tables_from_catalogue():
    with connect(os.environ["OWNER_DATABASE_URL"]) as conn:
        oids = [oid for oid, _ in customer_tables(conn)]
        return rows(conn, """SELECT n.nspname, c.relname
                             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                             WHERE c.oid = ANY(%s::oid[]) ORDER BY 1, 2""", [oids])


def pytest_generate_tests(metafunc):
    if "customer_table" in metafunc.fixturenames and not metafunc.config.option.collectonly:
        metafunc.parametrize("customer_table", customer_tables_from_catalogue(), ids=".".join)


# ---------------------------------------------------------------------------
# First: the login really is an ordinary, unprivileged role
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def portal_app_is_unprivileged(urls):
    """Asserted from the live catalogue before any isolation test runs."""
    with connect(urls["app"]) as conn:
        me = conn.execute("""SELECT current_user AS name, rolsuper, rolbypassrls FROM pg_roles
                             WHERE rolname = current_user""").fetchone()
        owned = conn.execute("""SELECT count(*) AS n FROM pg_shdepend
                                WHERE deptype = 'o' AND refobjid = (SELECT oid FROM pg_roles WHERE rolname = current_user)
                                  AND dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))""").fetchone()
        owned_tables = conn.execute("""SELECT count(*) AS n FROM pg_class
                                       WHERE relowner = (SELECT oid FROM pg_roles WHERE rolname = current_user)""").fetchone()
        ops_grant = conn.execute("""SELECT m.inherit_option, m.set_option FROM pg_auth_members m
                                    WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = current_user)
                                      AND m.roleid = (SELECT oid FROM pg_roles WHERE rolname = 'portal_ops')""").fetchall()
    assert me["name"] == "portal_app"
    assert me["rolsuper"] is False, "portal_app is a superuser"
    assert me["rolbypassrls"] is False, "portal_app has BYPASSRLS"
    assert owned["n"] == 0 and owned_tables["n"] == 0, "portal_app owns something"
    assert ops_grant and all(not g["inherit_option"] for g in ops_grant), "portal_app inherits portal_ops"
    assert all(g["set_option"] for g in ops_grant), "portal_app cannot set portal_ops"
    return True


def test_portal_app_is_not_superuser_has_no_bypassrls_and_owns_nothing(portal_app_is_unprivileged):
    assert portal_app_is_unprivileged


def test_the_catalogue_lists_customer_tables_and_each_has_customer_id(owner_conn):
    tables = customer_tables_from_catalogue()
    assert len(tables) >= 8, tables
    for table in tables:
        column = owner_conn.execute("""SELECT 1 FROM information_schema.columns
                                       WHERE table_schema = %s AND table_name = %s AND column_name = 'customer_id'""",
                                    table).fetchone()
        assert column, f"{table} is not on the allow-list and has no customer_id"


# ---------------------------------------------------------------------------
# Per customer table, discovered at run time
# ---------------------------------------------------------------------------

def count_rows_for(owner_conn, table, customer_id):
    with as_ops(owner_conn):
        return owner_conn.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE customer_id = %s").format(
            sql.Identifier(*table)), [customer_id]).fetchone()["n"]


def fingerprint(conn, table, customer_id):
    """A hash of every row of one customer in one table, to prove nothing changed."""
    return conn.execute(sql.SQL(
        "SELECT count(*) AS n, md5(coalesce(string_agg(t::text, ',' ORDER BY t::text), '')) AS h "
        "FROM {} AS t WHERE customer_id = %s").format(sql.Identifier(*table)), [customer_id]).fetchone()


def set_customer(conn, customer_id):
    conn.execute("SELECT set_config('app.customer_id', %s, true)", [str(customer_id)])


@pytest.fixture
def b_has_rows(customer_table, owner_conn, customers, portal_app_is_unprivileged):
    """Before every per-table test: the owner connection proves B (and A) have
    rows there, so "A sees none of B's rows" can never pass on an empty table."""
    b_rows = count_rows_for(owner_conn, customer_table, customers["B"])
    a_rows = count_rows_for(owner_conn, customer_table, customers["A"])
    assert b_rows > 0, f"customer B has no rows in {customer_table}; the test would prove nothing"
    assert a_rows > 0, f"customer A has no rows in {customer_table}"
    return {"A": a_rows, "B": b_rows}


def test_customer_a_reads_none_of_customer_bs_rows(customer_table, b_has_rows, app_conn, customers):
    table = sql.Identifier(*customer_table)
    with app_conn.transaction():
        set_customer(app_conn, customers["A"])
        b_seen = app_conn.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE customer_id = %s").format(table),
                                  [customers["B"]]).fetchone()["n"]
        not_a = app_conn.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE customer_id <> %s").format(table),
                                 [customers["A"]]).fetchone()["n"]
        everything = app_conn.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(table)).fetchone()["n"]
    assert b_seen == 0
    assert not_a == 0
    assert everything == b_has_rows["A"], "A should see exactly its own rows"


def test_customer_a_cannot_insert_update_or_delete_customer_bs_rows(customer_table, b_has_rows, admin_conn, customers):
    """The write privileges are granted inside this transaction and rolled back
    at the end, so what stops A is the policy, not a missing grant."""
    table = sql.Identifier(*customer_table)
    key = db_primary_key(admin_conn, customer_table)
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute(sql.SQL("GRANT INSERT, UPDATE, DELETE ON {} TO portal_app").format(table))
        before = fingerprint(admin_conn, customer_table, customers["B"])
        b_row = admin_conn.execute(sql.SQL("SELECT * FROM {} WHERE customer_id = %s LIMIT 1").format(table),
                                   [customers["B"]]).fetchone()
        admin_conn.execute("SET LOCAL ROLE portal_app")
        who = admin_conn.execute("SELECT current_user AS u").fetchone()["u"]
        assert who == "portal_app"
        set_customer(admin_conn, customers["A"])

        updated = admin_conn.execute(sql.SQL("UPDATE {} SET customer_id = customer_id WHERE customer_id = %s").format(table),
                                     [customers["B"]]).rowcount
        deleted = admin_conn.execute(sql.SQL("DELETE FROM {} WHERE customer_id = %s").format(table),
                                     [customers["B"]]).rowcount
        assert updated == 0, f"A updated {updated} of B's rows in {customer_table}"
        assert deleted == 0, f"A deleted {deleted} of B's rows in {customer_table}"

        copy = dict(b_row)
        copy[key] = uuid.uuid4()
        if "reference" in copy:
            copy["reference"] = "TEST-" + uuid.uuid4().hex[:8]
        insert = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            table, sql.SQL(", ").join(map(sql.Identifier, copy)), sql.SQL(", ").join(sql.Placeholder() * len(copy)))
        assert_refused_by_policy(admin_conn, insert, list(copy.values()))

        admin_conn.execute("RESET ROLE")
        after = fingerprint(admin_conn, customer_table, customers["B"])
        assert after == before, f"B's rows in {customer_table} changed"
    finally:
        admin_conn.execute("ROLLBACK")
    granted = admin_conn.execute("SELECT has_table_privilege('portal_app', %s, 'INSERT') AS g",
                                 [table.as_string(admin_conn)]).fetchone()["g"]
    assert granted is False, "the temporary grant outlived its transaction"


def test_unqualified_update_and_delete_by_a_touch_only_as_own_rows(customer_table, b_has_rows, admin_conn, customers):
    """An UPDATE or DELETE with no WHERE clause is filtered only by the policies
    for that command. A WHERE on customer_id would also apply the SELECT policy
    and hide a too-open UPDATE or DELETE policy, so this test has none. The SET
    uses a constant, not a column, for the same reason. Foreign-key checks are
    paused (session_replication_role) so that deleting A's own parent rows
    cannot stop the statement before it would reach B's rows. All rolled back."""
    table = sql.Identifier(*customer_table)
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute(sql.SQL("GRANT UPDATE, DELETE ON {} TO portal_app").format(table))
        before = fingerprint(admin_conn, customer_table, customers["B"])
        admin_conn.execute("SET LOCAL session_replication_role = replica")
        admin_conn.execute("SET LOCAL ROLE portal_app")
        set_customer(admin_conn, customers["A"])
        move = sql.SQL("UPDATE {} SET customer_id = %s").format(table)
        assert_refused_by_policy(admin_conn, move, [customers["B"]])
        updated = admin_conn.execute(move, [customers["A"]]).rowcount
        deleted = admin_conn.execute(sql.SQL("DELETE FROM {}").format(table)).rowcount
        admin_conn.execute("RESET ROLE")
        after = fingerprint(admin_conn, customer_table, customers["B"])
    finally:
        admin_conn.execute("ROLLBACK")
    assert updated == b_has_rows["A"], f"an unqualified UPDATE by A touched {updated} rows in {customer_table}, not only A's"
    assert deleted == b_has_rows["A"], f"an unqualified DELETE by A removed {deleted} rows in {customer_table}, not only A's"
    assert after == before, f"B's rows in {customer_table} changed"


def assert_refused_by_policy(conn, statement, params):
    conn.execute("SAVEPOINT attempt")
    try:
        conn.execute(statement, params)
    except psycopg.errors.InsufficientPrivilege as error:
        assert "row-level security" in str(error), f"refused, but not by the policy: {error}"
        conn.execute("ROLLBACK TO SAVEPOINT attempt")
        return
    raise AssertionError(f"the policy let this through: {statement.as_string(conn)}")


def db_primary_key(conn, table):
    return conn.execute("""SELECT a.attname FROM pg_index i
                           JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0]
                           WHERE i.indrelid = %s::regclass AND i.indisprimary""", [sql.Identifier(*table).as_string(conn)]).fetchone()["attname"]


def test_the_table_owner_sees_nothing_without_portal_ops(customer_table, b_has_rows, owner_conn):
    """FORCE in action: even portal_owner, which owns the table, reads no rows
    unless it explicitly acts as portal_ops."""
    rows = owner_conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(*customer_table))).fetchall()
    assert rows == [], f"{customer_table}: the owner reads rows directly, so row-level security is not forced"


def test_no_customer_set_returns_zero_rows_and_no_error(customer_table, b_has_rows, app_conn):
    rows = app_conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(*customer_table))).fetchall()
    assert rows == []


def test_customer_then_nothing_on_the_same_backend_returns_zero_rows_and_no_error(customer_table, b_has_rows, app_conn, customers):
    table = sql.Identifier(*customer_table)
    with app_conn.transaction():
        first_pid = app_conn.execute("SELECT pg_backend_pid() AS p").fetchone()["p"]
        set_customer(app_conn, customers["A"])
        own = app_conn.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(table)).fetchone()["n"]
    assert own == b_has_rows["A"]
    with app_conn.transaction():
        second_pid = app_conn.execute("SELECT pg_backend_pid() AS p").fetchone()["p"]
        leftover = app_conn.execute("SELECT current_setting('app.customer_id', true) AS v").fetchone()["v"]
        rows = app_conn.execute(sql.SQL("SELECT * FROM {}").format(table)).fetchall()
    assert first_pid == second_pid, "the second transaction ran on a different backend"
    assert leftover == "", "expected the emptied setting that makes the bare cast fail"
    assert rows == []


# ---------------------------------------------------------------------------
# The four tables not keyed on customer
# ---------------------------------------------------------------------------

def test_a_user_sees_only_their_own_user_and_membership_rows(member_of, customers, app_conn, portal_app_is_unprivileged):
    shared_object_id = uuid.uuid4()
    identities = {letter: member_of(customers[letter], object_id=shared_object_id) for letter in ("A", "B")}
    assert identities["A"][0] != identities["B"][0]
    for letter, (tenant, _, user_id) in identities.items():
        with app_conn.transaction():
            app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, shared_object_id)])
            users = app_conn.execute("SELECT user_id FROM app_users").fetchall()
            memberships = app_conn.execute("SELECT user_id, customer_id FROM membership").fetchall()
        assert [u["user_id"] for u in users] == [user_id]
        assert memberships == [{"user_id": user_id, "customer_id": customers[letter]}]
    assert app_conn.execute("SELECT * FROM app_users").fetchall() == []
    assert app_conn.execute("SELECT * FROM membership").fetchall() == []


def test_portal_app_cannot_set_its_own_staff_flag_or_membership(member_of, customers, app_conn):
    tenant, object_id, _user = member_of(None)
    for statement in ("UPDATE app_users SET is_staff = true",
                      f"INSERT INTO membership (user_id, customer_id) SELECT user_id, '{customers['A']}' FROM app_users"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            with app_conn.transaction():
                app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
                app_conn.execute(statement)


def test_portal_app_reads_the_sync_stamp_but_not_the_counts_or_changes(app_conn):
    """The counts and the list of changes name other customers' records, so
    only staff (as portal_ops) may read them."""
    stamp = app_conn.execute("SELECT upstream_snapshot, applied_snapshot, synced_at FROM sync_status").fetchone()
    assert stamp["applied_snapshot"] in (1, 2) and stamp["synced_at"] is not None
    for column in ("counts", "diff"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            app_conn.execute(f"SELECT {column} FROM sync_status")


def test_sync_status_is_readable_but_not_writable(app_conn):
    assert app_conn.execute("SELECT applied_snapshot FROM sync_status").fetchone()["applied_snapshot"] in (1, 2)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app_conn.execute("UPDATE sync_status SET synced_at = now()")


# ---------------------------------------------------------------------------
# The request flow in app/db.py
# ---------------------------------------------------------------------------

def test_request_transaction_sets_the_customer_from_membership_only(member_of, customers):
    tenant, object_id, user_id = member_of(customers["A"])
    with db.customer_request(tenant, object_id) as (conn, user):
        seen = {r["customer_id"] for r in conn.execute("SELECT customer_id FROM orders")}
    assert user.user_id == user_id and user.customer_id == customers["A"] and user.is_staff is False
    assert seen == {customers["A"]}


def test_unassigned_user_after_a_member_on_the_same_pooled_connection_sees_nothing(member_of, customers, urls):
    """A pool of one connection: customer A's request, then an unassigned
    user's request, on the same backend. Zero rows, no error."""
    tenant_a, object_a, _ = member_of(customers["A"])
    tenant_u, object_u, _ = member_of(None)
    db.close_pool()
    db.open_pool(urls["app"], max_size=1)
    try:
        with db.customer_request(tenant_a, object_a) as (conn, _user):
            pid_a = conn.execute("SELECT pg_backend_pid() AS p").fetchone()["p"]
            assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] > 0
        with db.customer_request(tenant_u, object_u) as (conn, user):
            pid_u = conn.execute("SELECT pg_backend_pid() AS p").fetchone()["p"]
            orders = conn.execute("SELECT * FROM orders").fetchall()
        assert pid_a == pid_u
        assert user.customer_id is None
        assert orders == []
    finally:
        db.close_pool()


def test_the_request_settings_end_with_the_transaction(member_of, customers, app_conn):
    """The customer and user settings are made with set_config(..., true), so
    they vanish when the request transaction ends, before any pool reset."""
    tenant, object_id, _ = member_of(customers["A"])
    with app_conn.transaction():
        user = db.identify_user_in_transaction(app_conn, tenant, object_id)
        assert user.customer_id == customers["A"]
    leftover = app_conn.execute("""SELECT current_setting('app.customer_id', true) AS customer,
                                          current_setting('app.user_key', true) AS user_key""").fetchone()
    assert leftover == {"customer": "", "user_key": ""}, "a request setting outlived its transaction"


@pytest.mark.parametrize("roll_back", [False, True])
def test_ops_role_ends_with_the_transaction_before_pool_reset(app_conn, roll_back):
    with app_conn.transaction(force_rollback=roll_back):
        db.switch_to_ops_role(app_conn)
        assert app_conn.execute("SELECT current_user AS who").fetchone()["who"] == "portal_ops"
    assert app_conn.execute("SELECT current_user AS who").fetchone()["who"] == "portal_app"


def connection_state(conn):
    return conn.execute("""SELECT pg_backend_pid() AS pid, current_user AS role, session_user AS login,
                                  current_setting('app.customer_id', true) AS customer,
                                  current_setting('app.user_key', true) AS user_key""").fetchone()


def test_the_pool_hands_back_plain_portal_app_connections(urls):
    """Dirty a whole session, then check the pool cleaned the very same backend."""
    customer = str(uuid.uuid4())
    user_key = db.user_key_for(uuid.uuid4(), uuid.uuid4())
    db.close_pool()
    db.open_pool(urls["app"], max_size=1)
    try:
        with db.get_pool().connection() as conn:
            initial = connection_state(conn)
            conn.execute("SET ROLE portal_ops")
            conn.execute("SELECT set_config('app.customer_id', %s, false)", [customer])
            conn.execute("SELECT set_config('app.user_key', %s, false)", [user_key])
            assert connection_state(conn) == {**initial, "role": "portal_ops", "customer": customer, "user_key": user_key}
        with db.get_pool().connection() as conn:
            after = connection_state(conn)
    finally:
        db.close_pool()
    assert initial == {"pid": initial["pid"], "role": "portal_app", "login": "portal_app",
                       "customer": None, "user_key": None}
    assert after == {**initial, "customer": "", "user_key": ""}


def test_pool_reset_rejects_the_wrong_login(owner_conn):
    with pytest.raises(RuntimeError, match="portal_app"):
        db.reset_connection_on_return(owner_conn)


def test_pool_never_lends_a_connection_with_the_wrong_login(urls):
    db.close_pool()
    try:
        pool = db.open_pool(urls["owner"], max_size=1)
        with pytest.raises(PoolTimeout), pool.connection(timeout=0.5):
            pytest.fail("the pool lent a connection logged in as the owner")
    finally:
        db.close_pool()
