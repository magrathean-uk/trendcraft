# What it is for: proves, with two real database connections in a fixed order, that a staff change to someone's access and that person's own request never interleave, that two Admin saves never merge, and that each access change commits with its audit row.
# What uses it: pytest, through check.sh.
# What would break without it: a removal could commit while a request was still showing the removed customer's records, two staff saves could leave access nobody chose, or a change could go missing from the audit log.

import threading
import time
import uuid
from contextlib import contextmanager

import pytest
from psycopg import sql

from app import db
from tests.conftest import as_ops, connect
from tests.test_request_flow import (SAME_SITE, audit_rows_for, client, make_member, make_staff,  # noqa: F401
                                     new_caller, user_id_of)


class StaffChange(threading.Thread):
    """Runs work(conn) as portal_ops in one transaction on its own owner connection, in the background. Its
    backend's process ID is known before the work starts, so the test can see when it waits for a lock."""

    def __init__(self, owner_url, work):
        super().__init__(daemon=True)
        self.owner_url, self.work = owner_url, work
        self.pid = None
        self.started_work = threading.Event()
        self.error = None
        self.result = None

    def run(self):
        try:
            with connect(self.owner_url) as conn:
                self.pid = conn.info.backend_pid
                with as_ops(conn):
                    self.started_work.set()
                    self.result = self.work(conn)
        except Exception as problem:  # reported by the test
            self.error = problem
        finally:
            self.started_work.set()


def waits_for_a_lock(watcher, pid):
    """watcher is a superuser connection: only it may read another login's wait state."""
    row = watcher.execute("SELECT wait_event_type FROM pg_stat_activity WHERE pid = %s", [pid]).fetchone()
    return row is not None and row["wait_event_type"] == "Lock"


def blocked_or_finished(watcher, change, within=10.0):
    """Wait until the background change is either waiting for a lock or finished. True when it is blocked."""
    assert change.started_work.wait(within)
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        if not change.is_alive():
            return False
        if change.pid is not None and waits_for_a_lock(watcher, change.pid):
            return True
        time.sleep(0.02)
    raise AssertionError("the staff change neither finished nor waited for a lock")


def memberships_of(conn, user_id):
    with as_ops(conn):
        return {r["customer_id"] for r in conn.execute("SELECT customer_id FROM membership WHERE user_id = %s",
                                                        [user_id])}


# ---------------------------------------------------------------------------
# Finding 1: a removal and the person's own request never interleave
# ---------------------------------------------------------------------------

def test_a_removal_waits_until_a_request_that_read_the_customer_has_finished(member_of, customers, urls):
    tenant, object_id, user_id = member_of(customers["A"])
    with connect(urls["superuser"]) as watcher:
        with db.customer_request(tenant, object_id) as (conn, user):
            assert user.customer_id == customers["A"], "the request starts in A, with no stored choice"
            removal = StaffChange(urls["owner"], lambda staff: db.set_user_access(staff, user_id, []))
            removal.start()
            blocked = blocked_or_finished(watcher, removal)
            still_a_member = customers["A"] in memberships_of(watcher, user_id)
            orders = conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"]
            assert still_a_member or orders == 0, \
                "the request read A's orders after A's removal had committed"
            assert blocked, "the removal must wait for the request that is using A"
        removal.join(10)
    assert removal.error is None and removal.result == ([], [customers["A"]])
    with db.customer_request(tenant, object_id) as (conn, user):
        assert user.customer_id is None
        assert conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"] == 0


def test_a_request_that_starts_during_a_removal_waits_and_then_sees_no_customer(member_of, customers, urls):
    tenant, object_id, user_id = member_of(customers["A"])
    with connect(urls["owner"]) as staff, connect(urls["superuser"]) as watcher:
        staff.execute("BEGIN")
        staff.execute("SET LOCAL ROLE portal_ops")
        assert db.set_user_access(staff, user_id, []) == ([], [customers["A"]])
        seen = {}

        def visit():
            with db.customer_request(tenant, object_id) as (conn, user):
                seen["pid"] = conn.info.backend_pid
                seen["customer"] = user.customer_id
                seen["orders"] = conn.execute("SELECT count(*) AS n FROM orders").fetchone()["n"]

        request = threading.Thread(target=visit, daemon=True)
        request.start()
        deadline = time.monotonic() + 10
        blocked = False
        while time.monotonic() < deadline and request.is_alive() and not blocked:
            blocked = any(r["wait_event_type"] == "Lock" for r in watcher.execute(
                "SELECT wait_event_type FROM pg_stat_activity WHERE datname = current_database() AND usename = 'portal_app'"))
            time.sleep(0.02)
        assert blocked, "the request must wait for the staff change on the same person"
        staff.execute("COMMIT")
        request.join(10)
    assert seen == {"pid": seen["pid"], "customer": None, "orders": 0}


class PausingConnection:
    """A pooled connection that runs before_customers() once, just before the first statement that reads the
    customers table: the moment a staff removal could commit in the middle of the names read."""

    def __init__(self, conn, before_customers):
        self._conn, self._before = conn, before_customers

    def execute(self, query, params=None):
        if self._before and "customers" in query:
            hook, self._before = self._before, None
            hook()
        return self._conn.execute(query, params)

    def transaction(self):
        return self._conn.transaction()


class PausingPool:
    def __init__(self, pool, before_customers):
        self._pool, self._before = pool, before_customers

    @contextmanager
    def connection(self, *args, **kwargs):
        with self._pool.connection(*args, **kwargs) as conn:
            yield PausingConnection(conn, self._before)


def test_the_switcher_never_reads_the_name_of_a_customer_removed_mid_read(member_of, customers, urls, monkeypatch):
    tenant, object_id, user_id = member_of(customers["A"])
    with connect(urls["owner"]) as conn, as_ops(conn):
        db.assign_user_to_customer(conn, user_id, customers["B"])

    def remove_b():
        with connect(urls["owner"]) as conn, as_ops(conn):
            db.remove_membership(conn, user_id, customers["B"])

    real_pool = db.get_pool()
    monkeypatch.setattr(db, "get_pool", lambda: PausingPool(real_pool, remove_b))
    names = db.read_organisation_names(tenant, object_id, [customers["B"]])
    assert names == [], "B's name was read after B's membership had been removed"


# ---------------------------------------------------------------------------
# Finding 2: two Admin saves for one person never merge
# ---------------------------------------------------------------------------

def test_two_overlapping_admin_saves_leave_exactly_the_second_one(member_of, customers, urls):
    _tenant, _object, user_id = member_of(customers["A"])
    with connect(urls["owner"]) as first, connect(urls["superuser"]) as watcher:
        first.execute("BEGIN")
        first.execute("SET LOCAL ROLE portal_ops")
        assert db.set_user_access(first, user_id, [customers["B"]]) == ([customers["B"]], [customers["A"]])
        second = StaffChange(urls["owner"], lambda staff: db.set_user_access(staff, user_id, [customers["C"]]))
        second.start()
        assert blocked_or_finished(watcher, second), "the second save must wait for the first"
        first.execute("COMMIT")
        second.join(10)
        assert second.error is None
        assert memberships_of(watcher, user_id) == {customers["C"]}, "neither staff member chose this access"
    assert second.result == ([customers["C"]], [customers["B"]])


# ---------------------------------------------------------------------------
# Finding 6: an access change and its audit row commit together; a refusal keeps its own
# ---------------------------------------------------------------------------

@contextmanager
def audit_refuses(admin_conn, outcome):
    """For the length of the block the database refuses any audit row with this outcome, as an interruption
    between the change and its audit row would."""
    admin_conn.execute(sql.SQL("ALTER TABLE audit ADD CONSTRAINT test_refuse_outcome CHECK (outcome <> {}) NOT VALID")
                       .format(sql.Literal(outcome)))
    try:
        yield
    finally:
        admin_conn.execute("ALTER TABLE audit DROP CONSTRAINT IF EXISTS test_refuse_outcome")


@pytest.fixture
def staff_headers(new_caller, owner_conn):
    headers, object_id = new_caller("Staff")
    make_staff(owner_conn, object_id)
    return headers, object_id


def test_an_access_change_whose_audit_row_fails_changes_nothing(client, staff_headers, new_caller, owner_conn,
                                                                 admin_conn, customers):
    headers, staff_object = staff_headers
    _person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    person = user_id_of(owner_conn, person_object)
    with audit_refuses(admin_conn, "membership removed"):
        reply = client.post("/admin/access", data={"user_id": str(person), "customer_id": str(customers["B"])},
                            headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 500
    assert memberships_of(owner_conn, person) == {customers["A"]}, "the change committed without its audit rows"
    assert [r for r in audit_rows_for(owner_conn, staff_object) if r["target_id"] == str(person)] == []


@pytest.mark.parametrize(("route", "outcome"), [("/admin/assign", "membership assigned"),
                                                ("/admin/remove", "membership removed")])
def test_single_grants_and_removals_commit_with_their_audit_row(route, outcome, client, staff_headers, new_caller,
                                                                owner_conn, admin_conn, customers):
    headers, _staff_object = staff_headers
    _person, person_object = new_caller()
    if route == "/admin/remove":
        make_member(owner_conn, person_object, customers["A"])
    person = user_id_of(owner_conn, person_object)
    before = memberships_of(owner_conn, person)
    with audit_refuses(admin_conn, outcome):
        reply = client.post(route, data={"user_id": str(person), "customer_id": str(customers["A"])},
                            headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 500
    assert memberships_of(owner_conn, person) == before


def test_a_contractor_mark_whose_audit_row_fails_is_not_kept(client, staff_headers, new_caller, owner_conn,
                                                              admin_conn, customers):
    headers, _staff_object = staff_headers
    _person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    person = user_id_of(owner_conn, person_object)
    with audit_refuses(admin_conn, "marked as contractor"):
        reply = client.post("/admin/access", data={"user_id": str(person), "customer_id": str(customers["A"]),
                                                   "kind": "contractor"},
                            headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 500
    with as_ops(owner_conn):
        assert owner_conn.execute("SELECT kind FROM app_users WHERE user_id = %s", [person]).fetchone()["kind"] == "member"


def test_a_refused_staff_form_is_still_audited_on_its_own(client, new_caller, owner_conn, customers):
    headers, object_id = new_caller()
    reply = client.post("/admin/access", data={"user_id": str(uuid.uuid4()), "customer_id": str(customers["A"])},
                        headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 404
    assert [r["outcome"] for r in audit_rows_for(owner_conn, object_id) if r["event"] == "staff assign"] \
        == ["staff access refused"]


# ---------------------------------------------------------------------------
# Admin note: the legacy remove endpoint refuses unknown IDs, as the README says
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("which", ["user", "customer"])
def test_removing_with_an_unknown_id_gets_the_not_found_page_and_no_row(which, client, staff_headers, new_caller,
                                                                       owner_conn, customers):
    headers, staff_object = staff_headers
    _person, person_object = new_caller()
    make_member(owner_conn, person_object, customers["A"])
    person = user_id_of(owner_conn, person_object)
    form = {"user_id": str(person), "customer_id": str(customers["A"])}
    form["user_id" if which == "user" else "customer_id"] = str(uuid.uuid4())
    reply = client.post("/admin/remove", data=form, headers={**headers, **SAME_SITE}, follow_redirects=False)
    assert reply.status_code == 404
    assert memberships_of(owner_conn, person) == {customers["A"]}
    assert [r for r in audit_rows_for(owner_conn, staff_object) if r["event"] == "staff assign"] == []


# ---------------------------------------------------------------------------
# Finding 8: a switcher list without the current customer is not drawn
# ---------------------------------------------------------------------------

def test_the_switcher_is_left_out_when_the_current_customer_went_missing(client, new_caller, owner_conn, customers,
                                                                        monkeypatch):
    headers, object_id = new_caller()
    for letter in "ABC":
        make_member(owner_conn, object_id, customers[letter])
    real = db.read_organisation_names

    def without_current(tenant_id, object_id_, customer_ids):
        # Staff removed A after the page's own read and before the names were read.
        return [pair for pair in real(tenant_id, object_id_, customer_ids) if pair[0] != customers["A"]]

    monkeypatch.setattr(db, "read_organisation_names", without_current)
    reply = client.get("/orders", headers=headers)
    assert reply.status_code == 200
    assert "data-org-switch" not in reply.text
