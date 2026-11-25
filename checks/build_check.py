# What it is for: reads the migrated database's own catalogue and fails the build, naming the table or object, if any isolation safeguard is missing.
# What uses it: check.sh and the pipeline run `python -m checks.build_check`; tests/test_build_check.py calls find_problems() directly.
# What would break without it: a migration could quietly switch off row-level security or open a write path, and nothing would notice before a customer did.

import os
import sys

import psycopg
from psycopg.rows import tuple_row

# The only tables not keyed on customer. Every other table is a customer table.
ALLOW_LIST = ("app_users", "membership", "audit", "sync_status")
# The exact portal_app policy expression on every customer table.
CUSTOMER_EXPRESSION = "(customer_id = current_customer_id())"
# The exact body of the helper that expression calls.
HELPER_BODY = "SELECT nullif(current_setting('app.customer_id', true), '')::uuid"
# What portal_app may write: table -> the only privileges allowed, per column where needed.
ALLOWED_WRITES = {
    "audit": {"INSERT": "all columns"},
    "app_users": {"INSERT": ("tenant_id", "object_id"), "UPDATE": ("last_seen",)},
}
WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")

USER_SCHEMAS = "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp%%'"


def rows(conn, query, params=()):
    """Run a catalogue query and return plain tuples, whatever the connection's row style."""
    return conn.cursor(row_factory=tuple_row).execute(query, params).fetchall()


def value(conn, query, params=()):
    return rows(conn, query, params)[0][0]


def all_tables(conn):
    return rows(conn, f"""
        SELECT c.oid, n.nspname || '.' || c.relname AS name, c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p') AND {USER_SCHEMAS}
        ORDER BY 2""")


def check_row_level_security(conn):
    problems = []
    for _oid, name, _rel, enabled, forced in all_tables(conn):
        if not enabled:
            problems.append(f"table {name}: row-level security is not enabled")
        if not forced:
            problems.append(f"table {name}: row-level security is not forced")
    return problems


def check_every_table_has_a_policy(conn):
    return [f"table {name}: has no policy" for oid, name, *_ in all_tables(conn)
            if not rows(conn, "SELECT 1 FROM pg_policy WHERE polrelid = %s", [oid])]


def check_customer_policies(conn):
    """Every policy that applies to portal_app (directly or through PUBLIC) on a
    customer table must use exactly the shared customer expression."""
    problems = []
    for policy, name, relname, using, check in rows(conn, f"""
            SELECT p.polname, n.nspname || '.' || c.relname, c.relname,
                   pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid)
            FROM pg_policy p
            JOIN pg_class c ON c.oid = p.polrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE {USER_SCHEMAS}
              AND (0 = ANY (p.polroles) OR (SELECT oid FROM pg_roles WHERE rolname = 'portal_app') = ANY (p.polroles))
            ORDER BY 2, 1"""):
        if relname in ALLOW_LIST:
            continue
        for label, expression in (("USING", using), ("WITH CHECK", check)):
            if expression is not None and expression != CUSTOMER_EXPRESSION:
                problems.append(f"table {name}: portal_app policy {policy} {label} does not read the customer setting "
                                f"through current_customer_id(): {expression}")
            if expression is None and label == "USING" and check != CUSTOMER_EXPRESSION:
                problems.append(f"table {name}: portal_app policy {policy} has no customer expression")
    return problems


def check_customer_helper(conn):
    found = rows(conn, """SELECT prosrc, prosecdef, provolatile FROM pg_proc
                          WHERE proname = 'current_customer_id' AND pronamespace = 'public'::regnamespace""")
    if len(found) != 1:
        return ["function current_customer_id(): missing"]
    body, definer, volatility = found[0]
    problems = []
    if " ".join(body.split()) != HELPER_BODY:
        problems.append(f"function current_customer_id(): body is not the nullif expression: {body.strip()}")
    if definer:
        problems.append("function current_customer_id(): is SECURITY DEFINER")
    if volatility != "s":
        problems.append("function current_customer_id(): is not STABLE")
    return problems


def check_no_security_definer(conn):
    return [f"function {name}: is SECURITY DEFINER" for (name,) in rows(conn, f"""
        SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prosecdef AND {USER_SCHEMAS} ORDER BY 1""")]


def check_views(conn):
    problems = []
    for name, kind, options in rows(conn, f"""
            SELECT n.nspname || '.' || c.relname, c.relkind, coalesce(c.reloptions, '{{}}')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('v', 'm') AND {USER_SCHEMAS} ORDER BY 1"""):
        if kind == "m":
            problems.append(f"materialised view {name}: not allowed (it has no row-level security)")
        elif not any(o.lower() in ("security_invoker=true", "security_invoker=on", "security_invoker=1") for o in options):
            problems.append(f"view {name}: lacks security_invoker")
    return problems


def check_roles(conn):
    """No portal role is superuser or has BYPASSRLS, and nobody inherits
    portal_ops: it is reached only by SET LOCAL ROLE."""
    problems = [f"role {name}: is superuser or has BYPASSRLS" for (name,) in rows(conn, """
        SELECT rolname FROM pg_roles WHERE rolname LIKE 'portal%%' AND (rolsuper OR rolbypassrls) ORDER BY 1""")]
    problems += [f"role {member}: inherits portal_ops" for (member,) in rows(conn, """
        SELECT m.member::regrole::text FROM pg_auth_members m
        WHERE m.roleid = (SELECT oid FROM pg_roles WHERE rolname = 'portal_ops') AND m.inherit_option ORDER BY 1""")]
    return problems


def check_portal_app_owns_nothing(conn):
    return [f"portal_app owns {kind}: {name}" for kind, name in rows(conn, """
        SELECT d.classid::regclass::text, pg_describe_object(d.classid, d.objid, d.objsubid)
        FROM pg_shdepend d
        WHERE d.deptype = 'o'
          AND d.refobjid = (SELECT oid FROM pg_roles WHERE rolname = 'portal_app')
          AND d.dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
        ORDER BY 2""")]


def portal_app_column_privilege(conn, table_oid, column, privilege):
    return value(conn, "SELECT has_column_privilege('portal_app', %s::oid, %s, %s)", [table_oid, column, privilege])


def check_portal_app_writes(conn):
    """portal_app may INSERT into audit, INSERT the two key columns of
    app_users and UPDATE last_seen there. Nothing else, and never read audit."""
    problems = []
    for oid, name, relname, *_ in all_tables(conn):
        allowed = ALLOWED_WRITES.get(relname, {})
        for privilege in WRITE_PRIVILEGES:
            if privilege in ("INSERT", "UPDATE", "REFERENCES"):
                columns = [c for (c,) in rows(conn, """SELECT attname FROM pg_attribute WHERE attrelid = %s
                                                       AND attnum > 0 AND NOT attisdropped ORDER BY attnum""", [oid])]
                held = [c for c in columns if portal_app_column_privilege(conn, oid, c, privilege)]
                permitted = allowed.get(privilege)
                extra = [] if permitted == "all columns" else [c for c in held if c not in (permitted or ())]
                if extra:
                    problems.append(f"table {name}: portal_app holds {privilege} on {', '.join(extra)}")
            elif value(conn, "SELECT has_table_privilege('portal_app', %s::oid, %s)", [oid, privilege]):
                problems.append(f"table {name}: portal_app holds {privilege}")
        if relname == "audit" and value(conn, "SELECT has_any_column_privilege('portal_app', %s::oid, 'SELECT')", [oid]):
            problems.append(f"table {name}: portal_app can read the audit log")
    return problems


def check_foreign_keys(conn):
    """A single-column foreign key into a customer table must be customer_id
    itself pointing at customer_id; anything else must be composite."""
    problems = []
    for constraint, child, parent, child_column, parent_column, parent_rel in rows(conn, f"""
            SELECT con.conname, con.conrelid::regclass::text, con.confrelid::regclass::text,
                   a.attname, pa.attname, pc.relname
            FROM pg_constraint con
            JOIN pg_class pc ON pc.oid = con.confrelid
            JOIN pg_namespace n ON n.oid = pc.relnamespace
            JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = con.conkey[1]
            JOIN pg_attribute pa ON pa.attrelid = con.confrelid AND pa.attnum = con.confkey[1]
            WHERE con.contype = 'f' AND cardinality(con.conkey) = 1 AND {USER_SCHEMAS}
            ORDER BY 2, 1"""):
        if parent_rel in ALLOW_LIST:
            continue
        if child_column == "customer_id" and parent_column == "customer_id":
            continue
        problems.append(f"table {child}: single-column foreign key {constraint} ({child_column}) "
                        f"points at customer table {parent}; make it (customer_id, {child_column})")
    return problems


CHECKS = (
    check_row_level_security,
    check_every_table_has_a_policy,
    check_customer_policies,
    check_customer_helper,
    check_no_security_definer,
    check_views,
    check_roles,
    check_portal_app_owns_nothing,
    check_portal_app_writes,
    check_foreign_keys,
)


def find_problems(conn):
    """Run every check on an open connection. Returns a list of problems,
    each naming the table or object; empty means the database passes."""
    problems = []
    for check in CHECKS:
        problems += check(conn)
    return problems


def main():
    url = os.environ.get("OWNER_DATABASE_URL", "").strip()
    if not url:
        sys.exit("OWNER_DATABASE_URL is not set")
    with psycopg.connect(url, autocommit=True) as conn:
        problems = find_problems(conn)
    for problem in problems:
        print(f"build check FAILED: {problem}")
    if problems:
        sys.exit(1)
    print("build check passed: row-level security, policies, functions, views, ownership, privileges and foreign keys")


if __name__ == "__main__":
    main()
