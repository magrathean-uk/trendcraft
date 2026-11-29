# What it is for: proves, against a real database, that a person with several memberships sees exactly one customer at a time, that only the database decides which customers they may choose, and that the upgrade keeps every existing membership.
# What uses it: pytest, through check.sh.
# What would break without it: a person with two customers could see both at once, or choose a customer they were never given, and every other test would still pass.

import shutil
import threading
import time
import uuid

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app import cli, db
from tests.conftest import as_ops, connect
from tests.db.test_db_isolation import customer_tables_from_catalogue


@pytest.fixture
def member_of_both(member_of, customers, urls):
    """A new user holding memberships of A (granted first) and B. Returns (tenant_id, object_id, user_id)."""
    tenant, object_id, user_id = member_of(customers["A"])
    with connect(urls["owner"]) as conn, as_ops(conn):
        assert db.assign_user_to_customer(conn, user_id, customers["B"]) is True
        held = {r["customer_id"] for r in conn.execute("SELECT customer_id FROM membership WHERE user_id = %s", [user_id])}
    assert held == {customers["A"], customers["B"]}, "the user must really hold both memberships"
    return tenant, object_id, user_id


def rows_by_customer(conn, table):
    return {r["customer_id"]: r["n"] for r in conn.execute(sql.SQL(
        "SELECT customer_id, count(*) AS n FROM {} GROUP BY customer_id").format(sql.Identifier(*table)))}


def owner_counts(owner_conn, table, customer_id):
    with as_ops(owner_conn):
        return owner_conn.execute(sql.SQL("SELECT count(*) AS n FROM {} WHERE customer_id = %s").format(
            sql.Identifier(*table)), [customer_id]).fetchone()["n"]


def choose(tenant, object_id, customer_id):
    with db.customer_request(tenant, object_id) as (conn, user):
        return db.store_chosen_customer(conn, user, customer_id)


def chosen_of(owner_conn, user_id):
    with as_ops(owner_conn):
        return owner_conn.execute("SELECT chosen_customer_id FROM app_users WHERE user_id = %s",
                                  [user_id]).fetchone()["chosen_customer_id"]


# ---------------------------------------------------------------------------
# One customer per transaction, whatever the person holds
# ---------------------------------------------------------------------------

def test_two_memberships_see_only_the_chosen_customer_on_every_customer_table(member_of_both, customers, owner_conn):
    tenant, object_id, _user_id = member_of_both
    tables = customer_tables_from_catalogue()
    assert len(tables) >= 8
    expected = {letter: {table: owner_counts(owner_conn, table, customers[letter]) for table in tables} for letter in "AB"}
    for table in tables:
        assert expected["A"][table] > 0 and expected["B"][table] > 0, f"{table}: both customers need rows to prove anything"

    with db.customer_request(tenant, object_id) as (conn, user):
        assert user.customer_id == customers["A"], "with no choice stored, the earliest membership is used"
        assert set(user.customer_ids) == {customers["A"], customers["B"]}
        seen_first = {table: rows_by_customer(conn, table) for table in tables}
    assert choose(tenant, object_id, customers["B"]) is True
    with db.customer_request(tenant, object_id) as (conn, user):
        assert user.customer_id == customers["B"]
        seen_after = {table: rows_by_customer(conn, table) for table in tables}

    for table in tables:
        assert seen_first[table] == {customers["A"]: expected["A"][table]}, f"{table} while A is chosen"
        assert seen_after[table] == {customers["B"]: expected["B"][table]}, f"{table} after switching to B"


def test_the_choice_cannot_name_a_customer_without_a_membership(member_of_both, customers, owner_conn, app_conn):
    tenant, object_id, user_id = member_of_both
    assert choose(tenant, object_id, customers["C"]) is False
    assert chosen_of(owner_conn, user_id) is None
    # The database refuses it even when the application's own check is skipped.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with app_conn.transaction():
            app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
            app_conn.execute("UPDATE app_users SET chosen_customer_id = %s", [customers["C"]])
    assert chosen_of(owner_conn, user_id) is None
    # A choice the user does hold goes through the same statement.
    with app_conn.transaction():
        app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
        assert app_conn.execute("UPDATE app_users SET chosen_customer_id = %s", [customers["B"]]).rowcount == 1
    assert chosen_of(owner_conn, user_id) == customers["B"]


def test_another_users_membership_is_not_a_valid_choice(member_of, member_of_both, customers, owner_conn, app_conn):
    """C is held by someone else: the foreign key pairs the choice with the same user's membership."""
    member_of(customers["C"])
    tenant, object_id, user_id = member_of_both
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with app_conn.transaction():
            app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
            app_conn.execute("UPDATE app_users SET chosen_customer_id = %s", [customers["C"]])
    assert chosen_of(owner_conn, user_id) is None


@pytest.mark.parametrize("statement", [
    "INSERT INTO membership (user_id, customer_id) SELECT user_id, %(c)s FROM app_users",
    "UPDATE membership SET customer_id = %(c)s",
    "UPDATE membership SET assigned_at = now()",
    "DELETE FROM membership",
    "UPDATE app_users SET is_staff = true",
    "UPDATE app_users SET user_id = gen_random_uuid()",
])
def test_portal_app_cannot_change_memberships_or_its_staff_flag(statement, member_of_both, customers, app_conn, owner_conn):
    tenant, object_id, user_id = member_of_both
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with app_conn.transaction():
            app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
            app_conn.execute(statement, {"c": customers["C"]})
    with as_ops(owner_conn):
        held = {r["customer_id"] for r in owner_conn.execute("SELECT customer_id FROM membership WHERE user_id = %s",
                                                             [user_id])}
    assert held == {customers["A"], customers["B"]}


def test_without_the_grant_the_membership_policy_still_refuses_writes(member_of_both, customers, admin_conn):
    """The write privileges are granted inside this transaction and rolled back, so what stops portal_app here
    is row-level security on membership: it has a policy to read its own rows and nothing else."""
    tenant, object_id, user_id = member_of_both
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute("GRANT INSERT, UPDATE, DELETE ON membership TO portal_app")
        admin_conn.execute("SET LOCAL ROLE portal_app")
        admin_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
        assert admin_conn.execute("UPDATE membership SET assigned_at = now()").rowcount == 0
        assert admin_conn.execute("DELETE FROM membership").rowcount == 0
        admin_conn.execute("SAVEPOINT before_insert")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            admin_conn.execute("INSERT INTO membership (user_id, customer_id) VALUES (%s, %s)", [user_id, customers["C"]])
    finally:
        admin_conn.execute("ROLLBACK")


def test_a_user_reads_only_their_own_memberships_and_choice(member_of, member_of_both, customers, app_conn):
    tenant, object_id, user_id = member_of_both
    assert choose(tenant, object_id, customers["B"]) is True
    other_tenant, other_object, other_user = member_of(customers["C"])
    with app_conn.transaction():
        app_conn.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(other_tenant, other_object)])
        memberships = app_conn.execute("SELECT user_id, customer_id FROM membership").fetchall()
        users = app_conn.execute("SELECT user_id, chosen_customer_id FROM app_users").fetchall()
        changed = app_conn.execute("UPDATE app_users SET chosen_customer_id = NULL WHERE user_id = %s",
                                   [user_id]).rowcount
    assert memberships == [{"user_id": other_user, "customer_id": customers["C"]}]
    assert users == [{"user_id": other_user, "chosen_customer_id": None}]
    assert changed == 0, "a user changed another user's choice"
    with db.customer_request(tenant, object_id) as (_conn, user):
        assert user.customer_id == customers["B"]


# ---------------------------------------------------------------------------
# Removing a membership never leaves the choice behind
# ---------------------------------------------------------------------------

def test_removing_the_chosen_membership_leaves_no_dangling_choice(member_of_both, customers, owner_conn):
    tenant, object_id, user_id = member_of_both
    assert choose(tenant, object_id, customers["B"]) is True
    assert chosen_of(owner_conn, user_id) == customers["B"]
    with as_ops(owner_conn):
        assert db.remove_membership(owner_conn, user_id, customers["B"]) == [customers["B"]]
    assert chosen_of(owner_conn, user_id) is None
    with db.customer_request(tenant, object_id) as (conn, user):
        assert user.customer_id == customers["A"], "falls back to the remaining membership"
        assert {r["customer_id"] for r in conn.execute("SELECT customer_id FROM orders")} == {customers["A"]}
    with as_ops(owner_conn):
        assert db.remove_membership(owner_conn, user_id) == [customers["A"]]
    with db.customer_request(tenant, object_id) as (conn, user):
        assert user.customer_id is None and user.customer_ids == ()
        assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 0


def test_the_database_clears_the_choice_even_when_staff_delete_directly(member_of_both, customers, owner_conn):
    tenant, object_id, user_id = member_of_both
    assert choose(tenant, object_id, customers["A"]) is True
    with as_ops(owner_conn):
        owner_conn.execute("DELETE FROM membership WHERE user_id = %s AND customer_id = %s", [user_id, customers["A"]])
    assert chosen_of(owner_conn, user_id) is None
    with db.customer_request(tenant, object_id) as (_conn, user):
        assert user.customer_id == customers["B"]


def test_staff_set_exactly_the_memberships_asked_for(member_of_both, customers, owner_conn):
    _tenant, _object, user_id = member_of_both
    with as_ops(owner_conn):
        granted, removed = db.set_user_access(owner_conn, user_id, [str(customers["B"]), str(customers["C"])])
        held = {r["customer_id"] for r in owner_conn.execute("SELECT customer_id FROM membership WHERE user_id = %s",
                                                             [user_id])}
    assert (granted, removed) == ([customers["C"]], [customers["A"]])
    assert held == {customers["B"], customers["C"]}


def test_organisation_names_are_read_one_customer_per_transaction(member_of_both, customers, owner_conn):
    tenant, object_id, _user_id = member_of_both
    with as_ops(owner_conn):
        names = {r["customer_id"]: r["name"] for r in owner_conn.execute("SELECT customer_id, name FROM customers")}
    found = db.read_organisation_names(tenant, object_id, [customers["A"], customers["B"], customers["C"]])
    assert found == [(customers["A"], names[customers["A"]]), (customers["B"], names[customers["B"]])], \
        "C is not one of the user's memberships, so its name must not be read"


# ---------------------------------------------------------------------------
# The upgrade from one membership per user
# ---------------------------------------------------------------------------

@pytest.fixture
def database_before_the_switcher(urls, tmp_path, monkeypatch):
    """A second throwaway database migrated with only the two migrations that came before this change, with
    snapshot 1 loaded. Yields its (app, owner) URLs; dropped afterwards."""
    name = conninfo_to_dict(urls["app"])["dbname"] + "_upgrade"
    app_url, owner_url = (make_conninfo(urls[kind], dbname=name) for kind in ("app", "owner"))
    with psycopg.connect(urls["admin"], autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER portal_owner").format(sql.Identifier(name)))
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO portal_app").format(sql.Identifier(name)))
    with psycopg.connect(make_conninfo(urls["admin"], dbname=name), autocommit=True) as conn:
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    earlier = tmp_path / "migrations"
    earlier.mkdir()
    for path in sorted(cli.MIGRATIONS_DIR.glob("*.sql"))[:2]:
        shutil.copy(path, earlier / path.name)
    monkeypatch.setattr(cli, "MIGRATIONS_DIR", earlier)
    assert cli.migrate(owner_url) == ["0001_tables.sql", "0002_isolation.sql"]
    cli.reset(owner_url)
    monkeypatch.undo()
    try:
        yield app_url, owner_url
    finally:
        with psycopg.connect(urls["admin"], autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def test_the_upgrade_keeps_every_membership_and_where_each_user_lands(database_before_the_switcher):
    app_url, owner_url = database_before_the_switcher
    with connect(owner_url) as conn, as_ops(conn):
        customer_ids = [r["customer_id"] for r in conn.execute("SELECT customer_id FROM customers ORDER BY name")]
        users = []
        for number, (tenant, object_id) in enumerate((uuid.uuid4(), uuid.uuid4()) for _ in range(4)):
            user_id = conn.execute("INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s) RETURNING user_id",
                                   [tenant, object_id]).fetchone()["user_id"]
            if number < 3:
                conn.execute("INSERT INTO membership (user_id, customer_id) VALUES (%s, %s)",
                             [user_id, customer_ids[number]])
            users.append((tenant, object_id))
        before = {(r["user_id"], r["customer_id"], r["assigned_at"])
                  for r in conn.execute("SELECT user_id, customer_id, assigned_at FROM membership")}
    assert len(before) == 3

    assert cli.migrate(owner_url) == ["0003_several_memberships.sql", "0004_contractor_mark.sql", "0005_directory_profiles.sql", "0006_user_status.sql"]

    with connect(owner_url) as conn, as_ops(conn):
        after = {(r["user_id"], r["customer_id"], r["assigned_at"])
                 for r in conn.execute("SELECT user_id, customer_id, assigned_at FROM membership")}
    assert after == before
    expected = customer_ids[:3] + [None]
    with connect(app_url) as conn:
        for (tenant, object_id), customer_id in zip(users, expected):
            with conn.transaction():
                user = db.identify_user_in_transaction(conn, tenant, object_id)
                seen = {r["customer_id"] for r in conn.execute("SELECT customer_id FROM customers")}
            assert user.customer_id == customer_id, "a user landed in a different customer after the upgrade"
            assert seen == ({customer_id} if customer_id else set())


# ---------------------------------------------------------------------------
# The upgrade against live traffic: the same lock order as a request, and a bounded wait
# ---------------------------------------------------------------------------

def superuser_url_for(urls, app_url):
    return make_conninfo(urls["superuser"], dbname=conninfo_to_dict(app_url)["dbname"])


def a_request_holding_its_user_row(app_url, owner_url):
    """A portal_app connection inside a request of the code before the switcher, stopped just after its first
    statement (the upsert that locks the person's own user row) and before it reads the membership table."""
    tenant, object_id = uuid.uuid4(), uuid.uuid4()
    with connect(owner_url) as conn, as_ops(conn):
        user_id = conn.execute("INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s) RETURNING user_id",
                               [tenant, object_id]).fetchone()["user_id"]
        customer_id = conn.execute("SELECT customer_id FROM customers ORDER BY name LIMIT 1").fetchone()["customer_id"]
        conn.execute("INSERT INTO membership (user_id, customer_id) VALUES (%s, %s)", [user_id, customer_id])
    request = connect(app_url)
    request.execute("BEGIN")
    request.execute("SELECT set_config('app.user_key', %s, true)", [db.user_key_for(tenant, object_id)])
    request.execute("""INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s)
                       ON CONFLICT (tenant_id, object_id) DO UPDATE SET last_seen = now() RETURNING user_id""",
                    [tenant, object_id])
    return request, user_id, customer_id


def migrate_in_background(owner_url):
    outcome = {}

    def run():
        try:
            outcome["applied"] = cli.migrate(owner_url)
        except Exception as problem:  # reported by the test
            outcome["error"] = problem

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def wait_for_the_migration_to_queue(watcher, thread, within=10.0):
    deadline = time.monotonic() + within
    while time.monotonic() < deadline and thread.is_alive():
        if watcher.execute("""SELECT 1 FROM pg_stat_activity WHERE datname = current_database()
                              AND usename = 'portal_owner' AND wait_event_type = 'Lock'""").fetchone():
            return
        time.sleep(0.02)
    raise AssertionError("the migration neither waited for the running request nor finished")


def test_the_upgrade_waits_for_a_running_request_and_neither_is_aborted(database_before_the_switcher, urls):
    app_url, owner_url = database_before_the_switcher
    request, user_id, customer_id = a_request_holding_its_user_row(app_url, owner_url)
    with request, connect(superuser_url_for(urls, app_url)) as watcher:
        thread, outcome = migrate_in_background(owner_url)
        wait_for_the_migration_to_queue(watcher, thread)
        # The request goes on to read its membership, as every request does next.
        held = request.execute("SELECT customer_id FROM membership WHERE user_id = %s", [user_id]).fetchall()
        request.execute("COMMIT")
        thread.join(30)
    assert held == [{"customer_id": customer_id}]
    assert "error" not in outcome, f"the migration failed: {outcome.get('error')!r}"
    assert outcome["applied"] == ["0003_several_memberships.sql", "0004_contractor_mark.sql", "0005_directory_profiles.sql", "0006_user_status.sql"]


def test_the_upgrade_gives_up_cleanly_when_a_request_holds_its_lock_too_long(database_before_the_switcher, urls):
    app_url, owner_url = database_before_the_switcher
    request, _user_id, _customer_id = a_request_holding_its_user_row(app_url, owner_url)
    with request:
        started = time.monotonic()
        thread, outcome = migrate_in_background(owner_url)
        thread.join(20)
        waited = time.monotonic() - started
        stuck = thread.is_alive()
        request.execute("ROLLBACK")
        thread.join(30)
    assert not stuck, "the migration waited without limit for a lock"
    assert isinstance(outcome.get("error"), psycopg.errors.LockNotAvailable), outcome
    assert waited < 15
    with connect(owner_url) as conn:
        applied = {r["filename"] for r in conn.execute("SELECT filename FROM schema_migrations")}
        column = conn.execute("""SELECT 1 FROM information_schema.columns
                                 WHERE table_name = 'app_users' AND column_name = 'chosen_customer_id'""").fetchone()
    assert applied == {"0001_tables.sql", "0002_isolation.sql"} and column is None, "a half-applied upgrade"
    assert cli.migrate(owner_url) == ["0003_several_memberships.sql", "0004_contractor_mark.sql", "0005_directory_profiles.sql", "0006_user_status.sql"]
