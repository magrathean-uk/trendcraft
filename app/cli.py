# What it is for: the operator commands: bootstrap (roles and database), migrate (schema), reset (customer data back to snapshot 1), grant-staff, grant-access and the contractor mark.
# What uses it: people and scripts, as `python -m app.cli <command>`; check.sh and the test suite call the same functions.
# What would break without it: there would be no way to create the roles, build the schema, restore the demo data or name a staff user.

import os
import sys
import time
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from app import db, sync

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
USAGE = ("usage: python -m app.cli bootstrap | migrate | reset | grant-staff | grant-access"
         " | mark-contractor | unmark-contractor")


def require_setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"{name} is not set")
    return value


def login_parts(url):
    """User name, password and database name from a connection URL."""
    parts = conninfo_to_dict(url)
    return parts.get("user"), parts.get("password"), parts.get("dbname")


# ---------------------------------------------------------------------------
# bootstrap: roles and the database (local and CI only)
# ---------------------------------------------------------------------------

def create_or_update_role(conn, name, password, can_log_in):
    """Create the role, or bring an existing one back to exactly these
    attributes. Never superuser, never BYPASSRLS."""
    attributes = sql.SQL("{} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION").format(
        sql.SQL("LOGIN") if can_log_in else sql.SQL("NOLOGIN"))
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone()
    verb = sql.SQL("ALTER ROLE") if exists else sql.SQL("CREATE ROLE")
    statement = sql.SQL("{} {} {}").format(verb, sql.Identifier(name), attributes)
    if password:
        statement = sql.SQL("{} PASSWORD {}").format(statement, sql.Literal(password))
    conn.execute(statement)


def bootstrap(admin_url, app_url, owner_url):
    """Create the three roles and the database named in DATABASE_URL, owned by
    portal_owner. Passwords come from the two connection URLs."""
    app_user, app_password, database = login_parts(app_url)
    owner_user, owner_password, _ = login_parts(owner_url)
    if (app_user, owner_user) != ("portal_app", "portal_owner"):
        sys.exit("DATABASE_URL must log in as portal_app and OWNER_DATABASE_URL as portal_owner")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        create_or_update_role(conn, "portal_owner", owner_password, can_log_in=True)
        create_or_update_role(conn, "portal_app", app_password, can_log_in=True)
        create_or_update_role(conn, "portal_ops", None, can_log_in=False)
        # portal_app and portal_owner may SET ROLE portal_ops, but never quietly inherit its rights.
        for member in ("portal_app", "portal_owner"):
            conn.execute(sql.SQL("GRANT portal_ops TO {} WITH INHERIT FALSE, SET TRUE").format(sql.Identifier(member)))
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", [database]).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER portal_owner").format(sql.Identifier(database)))
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO portal_app").format(sql.Identifier(database)))
    with psycopg.connect(admin_url, dbname=database, autocommit=True) as conn:
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    print(f"bootstrap: roles ready, database {database} ready")


# ---------------------------------------------------------------------------
# migrate: plain SQL files, applied once each, in name order
# ---------------------------------------------------------------------------

def applied_migrations(conn):
    if conn.execute("SELECT to_regclass('public.schema_migrations') AS t").fetchone()[0] is None:
        return set()
    return {row[0] for row in conn.execute("SELECT filename FROM schema_migrations")}


def migrate(owner_url):
    """Apply every migrations/*.sql file not yet applied, each in its own
    transaction together with its bookkeeping row. Forward only."""
    applied_now = []
    with psycopg.connect(owner_url, autocommit=True) as conn:
        if conn.execute("SELECT current_user").fetchone()[0] != "portal_owner":
            sys.exit("migrate must run as portal_owner")
        done = applied_migrations(conn)
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            with conn.transaction():
                conn.execute(path.read_text())
                conn.execute("INSERT INTO schema_migrations (filename) VALUES (%s)", [path.name])
            applied_now.append(path.name)
    print(f"migrate: {len(applied_now)} applied" + (f" ({', '.join(applied_now)})" if applied_now else ""))
    return applied_now


# ---------------------------------------------------------------------------
# reset: customer data back to snapshot 1
# ---------------------------------------------------------------------------

def reset(owner_url):
    """Restore every customer table to snapshot 1. Users, memberships and the
    audit log survive. Runs as portal_ops inside one transaction."""
    started = time.monotonic()
    with psycopg.connect(owner_url, autocommit=True, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE portal_ops")
            result = sync.reset_to_first_snapshot(conn)
    seconds = time.monotonic() - started
    print(f"reset: {sync.summarise(result)} in {seconds:.1f}s")
    return seconds


# ---------------------------------------------------------------------------
# grant-staff: set the staff flag on one user named in the environment
# ---------------------------------------------------------------------------

def grant_staff(owner_url, tenant_id, object_id):
    """Create the user if needed and set their staff flag."""
    try:
        tenant_id, object_id = uuid.UUID(tenant_id), uuid.UUID(object_id)
    except ValueError:
        sys.exit("PORTAL_STAFF_TENANT_ID and PORTAL_STAFF_OBJECT_ID must be IDs")
    with psycopg.connect(owner_url, autocommit=True) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE portal_ops")
            conn.execute(
                """INSERT INTO app_users (tenant_id, object_id, is_staff) VALUES (%s, %s, true)
                   ON CONFLICT (tenant_id, object_id) DO UPDATE SET is_staff = true""",
                [tenant_id, object_id],
            )
    print("grant-staff: staff flag set")


# ---------------------------------------------------------------------------
# grant-access: give one user memberships of the customers named in the environment
# ---------------------------------------------------------------------------

def grant_access(owner_url, tenant_id, object_id, references):
    """Create the user if needed and give them a membership of each customer named by its reference (for example
    AC-EX7R9X), in the order given, so the first is their earliest. Memberships they already hold stay. Local and
    demo use: staff do the same from the Admin page."""
    try:
        tenant_id, object_id = uuid.UUID(tenant_id), uuid.UUID(object_id)
    except ValueError:
        sys.exit("PORTAL_ACCESS_TENANT_ID and PORTAL_ACCESS_OBJECT_ID must be IDs")
    wanted = [part.strip() for part in references.split(",") if part.strip()]
    with psycopg.connect(owner_url, autocommit=True, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE portal_ops")
            user_id = conn.execute(
                """INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s)
                   ON CONFLICT (tenant_id, object_id) DO UPDATE SET last_seen = app_users.last_seen
                   RETURNING user_id""", [tenant_id, object_id]).fetchone()["user_id"]
            names = []
            for reference in wanted:
                customer = conn.execute("SELECT customer_id, name FROM customers WHERE reference = %s",
                                        [reference]).fetchone()
                if customer is None:
                    sys.exit(f"grant-access: no customer with reference {reference}")
                # One statement per customer, so each grant gets its own (increasing) assigned_at.
                conn.execute("""INSERT INTO membership (user_id, customer_id, assigned_at)
                                VALUES (%s, %s, clock_timestamp()) ON CONFLICT DO NOTHING""",
                             [user_id, customer["customer_id"]])
                names.append(customer["name"])
    print(f"grant-access: {len(names)} customer(s): {', '.join(names)}")


# ---------------------------------------------------------------------------
# mark-contractor / unmark-contractor: the contractor mark on one user named in the environment
# ---------------------------------------------------------------------------

def set_contractor_mark(owner_url, tenant_id, object_id, contractor):
    """Mark the user a contractor (creating the user if needed, so it can be done before their first sign-in), or
    clear the mark. A label only: it grants nothing. A change writes one audit row, started by the command line."""
    try:
        tenant_id, object_id = uuid.UUID(tenant_id), uuid.UUID(object_id)
    except ValueError:
        sys.exit("PORTAL_ACCESS_TENANT_ID and PORTAL_ACCESS_OBJECT_ID must be IDs")
    kind = "contractor" if contractor else "member"
    with psycopg.connect(owner_url, autocommit=True, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE portal_ops")
            if contractor:
                conn.execute("""INSERT INTO app_users (tenant_id, object_id) VALUES (%s, %s)
                                ON CONFLICT (tenant_id, object_id) DO NOTHING""", [tenant_id, object_id])
            row = conn.execute("SELECT user_id FROM app_users WHERE tenant_id = %s AND object_id = %s",
                               [tenant_id, object_id]).fetchone()
            if row is None:
                sys.exit("unmark-contractor: no such user")
            changed = db.set_user_kind(conn, row["user_id"], kind)
            if changed:
                conn.execute("""INSERT INTO audit (event, outcome, route, target_id)
                                VALUES ('contractor mark', %s, 'command line', %s)""",
                             [db.CONTRACTOR_OUTCOMES[contractor], str(row["user_id"])])
    print(f"{'mark' if contractor else 'unmark'}-contractor: {kind}" + ("" if changed else " already"))


def main(argv):
    command = argv[1] if len(argv) > 1 else ""
    if command == "bootstrap":
        bootstrap(require_setting("ADMIN_DATABASE_URL"), require_setting("DATABASE_URL"), require_setting("OWNER_DATABASE_URL"))
    elif command == "migrate":
        migrate(require_setting("OWNER_DATABASE_URL"))
    elif command == "reset":
        reset(require_setting("OWNER_DATABASE_URL"))
    elif command == "grant-staff":
        grant_staff(require_setting("OWNER_DATABASE_URL"),
                    require_setting("PORTAL_STAFF_TENANT_ID"), require_setting("PORTAL_STAFF_OBJECT_ID"))
    elif command == "grant-access":
        grant_access(require_setting("OWNER_DATABASE_URL"), require_setting("PORTAL_ACCESS_TENANT_ID"),
                     require_setting("PORTAL_ACCESS_OBJECT_ID"), require_setting("PORTAL_ACCESS_CUSTOMERS"))
    elif command in ("mark-contractor", "unmark-contractor"):
        set_contractor_mark(require_setting("OWNER_DATABASE_URL"), require_setting("PORTAL_ACCESS_TENANT_ID"),
                            require_setting("PORTAL_ACCESS_OBJECT_ID"), command == "mark-contractor")
    else:
        sys.exit(USAGE)


if __name__ == "__main__":
    main(sys.argv)
