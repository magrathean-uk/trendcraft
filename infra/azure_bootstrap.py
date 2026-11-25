# What it is for: creates the three database roles and the portal database on an Azure PostgreSQL Flexible Server, whose admin login is not a superuser.
# What uses it: infra/environments.sh, once per environment, with the admin, app and owner connection strings in the environment.
# What would break without it: the plain `python -m app.cli bootstrap` stops on Azure (it asks for superuser rights), so there would be no roles and no database.
#
# It makes the same end state as app/cli.py bootstrap: portal_owner (login), portal_app (login), portal_ops (no login),
# portal_app and portal_owner may SET ROLE portal_ops but never inherit it, and the database belongs to portal_owner.
# The admin may switch to portal_owner only for the hand-over itself; that grant is taken back at the end of every run.
# Safe to run twice. Read infra/README.md ("Database bootstrap on Azure") for why each statement differs from the local version.

import os
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

NO_POWERS = "NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION"


def require_setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        sys.exit(f"{name} is not set")
    return value


def user_and_password(url):
    parts = conninfo_to_dict(url)
    return parts.get("user"), parts.get("password")


def role_exists(conn, name):
    return conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", [name]).fetchone() is not None


def make_role(conn, name, password, can_log_in):
    """Create the role with no special powers. If it exists, only the login flag and the password are
    set: a non-superuser admin may not restate the powers, and they are checked afterwards instead."""
    login = sql.SQL("LOGIN" if can_log_in else "NOLOGIN")
    role = sql.Identifier(name)
    if role_exists(conn, name):
        statement = sql.SQL("ALTER ROLE {} {}").format(role, login)
    else:
        statement = sql.SQL("CREATE ROLE {} {} " + NO_POWERS).format(role, login)
    if password:
        statement = sql.SQL("{} PASSWORD {}").format(statement, sql.Literal(password))
    conn.execute(statement)


def refuse_if_role_has_powers(conn, name, can_log_in):
    row = conn.execute(
        "SELECT rolsuper, rolbypassrls, rolcreatedb, rolcreaterole, rolreplication, rolcanlogin FROM pg_roles WHERE rolname = %s",
        [name],
    ).fetchone()
    if row[:5] != (False, False, False, False, False) or row[5] != can_log_in:
        sys.exit(f"role {name} does not have exactly the intended attributes: {row}")


def let_member_switch_but_not_inherit(conn, role, member):
    conn.execute(sql.SQL("GRANT {} TO {} WITH INHERIT FALSE, SET TRUE").format(sql.Identifier(role), sql.Identifier(member)))


def take_back_the_handover_grant(conn, admin):
    """Removes the SET grant the admin gave itself on portal_owner for the hand-over. It removes only the
    admin's own grant: the ADMIN OPTION that PostgreSQL gives the role's creator stays, as on any Azure server."""
    has_grant = conn.execute(
        "SELECT 1 FROM pg_auth_members WHERE roleid = 'portal_owner'::regrole AND member = %s::regrole AND grantor = %s::regrole",
        [admin, admin],
    ).fetchone()
    if has_grant:
        conn.execute(sql.SQL("REVOKE portal_owner FROM {}").format(sql.Identifier(admin)))


def database_owner(conn, database):
    row = conn.execute(
        "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = %s", [database]
    ).fetchone()
    return row[0] if row else None


def close_the_new_database(admin_url, database):
    """Runs in the new database while the admin still owns it: nobody but portal_owner may create objects in
    the public schema (Azure leaves that schema to its admin group, so portal_owner is granted it by name)."""
    with psycopg.connect(admin_url, dbname=database, autocommit=True) as conn:
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT USAGE, CREATE ON SCHEMA public TO portal_owner")


def create_the_database(conn, admin_url, database):
    """Create it owned by the admin, close it down, then hand it to portal_owner. The hand-over comes last
    because after it the admin can no longer connect to the database."""
    name = sql.Identifier(database)
    if database_owner(conn, database) is None:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(name))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO portal_app").format(name))
    close_the_new_database(admin_url, database)
    conn.execute(sql.SQL("ALTER DATABASE {} OWNER TO portal_owner").format(name))


def bootstrap(admin_url, app_url, owner_url):
    app_user, app_password = user_and_password(app_url)
    owner_user, owner_password = user_and_password(owner_url)
    database = conninfo_to_dict(app_url).get("dbname")
    if (app_user, owner_user) != ("portal_app", "portal_owner"):
        sys.exit("DATABASE_URL must log in as portal_app and OWNER_DATABASE_URL as portal_owner")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        make_role(conn, "portal_owner", owner_password, can_log_in=True)
        make_role(conn, "portal_app", app_password, can_log_in=True)
        make_role(conn, "portal_ops", None, can_log_in=False)
        for name, can_log_in in (("portal_owner", True), ("portal_app", True), ("portal_ops", False)):
            refuse_if_role_has_powers(conn, name, can_log_in)
        let_member_switch_but_not_inherit(conn, "portal_ops", "portal_app")
        let_member_switch_but_not_inherit(conn, "portal_ops", "portal_owner")
        admin = conn.execute("SELECT current_user").fetchone()[0]
        owner = database_owner(conn, database)
        if owner == "portal_owner":
            take_back_the_handover_grant(conn, admin)
            print(f"azure bootstrap: roles ready, database {database} already belongs to portal_owner")
            return
        if owner not in (None, admin):
            sys.exit(f"database {database} exists and belongs to {owner}; refusing to change it")
        # The admin must be able to switch to portal_owner to hand the database over to it, and only for that.
        let_member_switch_but_not_inherit(conn, "portal_owner", admin)
        create_the_database(conn, admin_url, database)
        take_back_the_handover_grant(conn, admin)
    print(f"azure bootstrap: roles ready, database {database} ready")


if __name__ == "__main__":
    bootstrap(require_setting("ADMIN_DATABASE_URL"), require_setting("DATABASE_URL"), require_setting("OWNER_DATABASE_URL"))
