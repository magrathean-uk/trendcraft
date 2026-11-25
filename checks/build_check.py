# What it is for: reads the migrated database's own catalogue and fails the build, naming the table or object, if any isolation safeguard is missing.
# What uses it: check.sh and the pipeline run `python -m checks.build_check`; tests/test_build_check.py calls find_problems() directly.
# What would break without it: a migration could quietly switch off row-level security or open a write path, and nothing would notice before a customer did.

import os
import sys

import psycopg
from psycopg.rows import tuple_row

# The only tables not keyed on customer, by schema and name. Every other table, in any schema, is a customer table.
ALLOW_LIST = ("public.app_users", "public.membership", "public.audit", "public.sync_status")
# Migration bookkeeping: not a customer table either, and portal_app has no access to it at all.
BOOKKEEPING = ("public.schema_migrations",)
NOT_CUSTOMER_TABLES = ALLOW_LIST + BOOKKEEPING
# The exact portal_app policy expression on every customer table.
CUSTOMER_EXPRESSION = "(customer_id = current_customer_id())"
# The exact body of the helper that expression calls.
HELPER_BODY = "SELECT nullif(current_setting('app.customer_id', true), '')::uuid"
# What portal_app may write: table -> privilege -> the only columns allowed (WHOLE_TABLE means every column).
WHOLE_TABLE = "whole table"
ALLOWED_WRITES = {
    "public.audit": {"INSERT": WHOLE_TABLE},
    "public.app_users": {"INSERT": ("tenant_id", "object_id"), "UPDATE": ("last_seen",)},
}
# Tables portal_app may read only in part: table -> the only columns it may read.
LIMITED_READS = {
    "public.audit": (),
    "public.sync_status": ("upstream_snapshot", "applied_snapshot", "synced_at"),
}
COLUMN_PRIVILEGES = ("INSERT", "UPDATE", "REFERENCES")
WHOLE_TABLE_PRIVILEGES = ("DELETE", "TRUNCATE", "TRIGGER")
SEQUENCE_WRITE_PRIVILEGES = ("USAGE", "UPDATE")
KIND_NAMES = {"r": "table", "p": "table", "v": "view", "m": "materialised view", "f": "foreign table", "S": "sequence"}
COMMAND_NAMES = {"*": "ALL", "r": "SELECT", "a": "INSERT", "w": "UPDATE", "d": "DELETE"}

USER_SCHEMAS = "n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%%' AND n.nspname NOT LIKE 'pg_temp%%'"


# ---------------------------------------------------------------------------
# Small catalogue helpers
# ---------------------------------------------------------------------------

def rows(conn, query, params=()):
    """Run a catalogue query and return plain tuples, whatever the connection's row style."""
    return conn.cursor(row_factory=tuple_row).execute(query, params).fetchall()


def value(conn, query, params=()):
    return rows(conn, query, params)[0][0]


def all_tables(conn):
    """Every ordinary table in every user schema: (oid, schema.name, enabled, forced)."""
    return rows(conn, f"""
        SELECT c.oid, n.nspname || '.' || c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind IN ('r', 'p') AND {USER_SCHEMAS}
        ORDER BY 2""")


def customer_tables(conn):
    """Every table, in any schema, that is not on the allow-list or the bookkeeping table."""
    return [(oid, name) for oid, name, *_ in all_tables(conn) if name not in NOT_CUSTOMER_TABLES]


def policies_reaching_portal_app(conn, table_oid):
    """Every policy on this table that applies to portal_app: written for
    portal_app, for PUBLIC, or for any role portal_app inherits from, however
    many steps away. pg_has_role(..., 'USAGE') follows exactly the inheritance
    row-level security follows. Returns (name, command, permissive, roles, USING, WITH CHECK)."""
    return rows(conn, """
        SELECT p.polname, p.polcmd, p.polpermissive,
               (SELECT string_agg(CASE WHEN r = 0 THEN 'PUBLIC' ELSE r::regrole::text END, ', ' ORDER BY 1)
                FROM unnest(p.polroles) AS r),
               pg_get_expr(p.polqual, p.polrelid), pg_get_expr(p.polwithcheck, p.polrelid)
        FROM pg_policy p
        WHERE p.polrelid = %s
          AND EXISTS (SELECT 1 FROM unnest(p.polroles) AS r
                      WHERE r = 0 OR pg_has_role('portal_app', r, 'USAGE'))
        ORDER BY p.polname""", [table_oid])


def is_the_customer_policy(command, permissive, roles, using, check):
    return (command == "*" and permissive and roles == "portal_app"
            and using == CUSTOMER_EXPRESSION and check == CUSTOMER_EXPRESSION)


def columns_of(conn, relation_oid):
    return [c for (c,) in rows(conn, """SELECT attname FROM pg_attribute WHERE attrelid = %s
                                        AND attnum > 0 AND NOT attisdropped ORDER BY attnum""", [relation_oid])]


def portal_app_holds_on_column(conn, relation_oid, column, privilege):
    return value(conn, "SELECT has_column_privilege('portal_app', %s::oid, %s, %s)", [relation_oid, column, privilege])


def portal_app_holds_on_whole_relation(conn, relation_oid, privilege):
    return value(conn, "SELECT has_table_privilege('portal_app', %s::oid, %s)", [relation_oid, privilege])


# ---------------------------------------------------------------------------
# The rules. Each returns a list of problems, each naming the object.
# ---------------------------------------------------------------------------

def every_table_has_row_level_security_enabled_and_forced(conn):
    problems = []
    for _oid, name, enabled, forced in all_tables(conn):
        if not enabled:
            problems.append(f"table {name}: row-level security is not enabled")
        if not forced:
            problems.append(f"table {name}: row-level security is not forced")
    return problems


def every_table_has_a_policy(conn):
    return [f"table {name}: has no policy" for oid, name, *_ in all_tables(conn)
            if not rows(conn, "SELECT 1 FROM pg_policy WHERE polrelid = %s", [oid])]


def every_customer_table_has_the_customer_policy_for_portal_app(conn):
    """One policy for portal_app, for every command, whose USING and WITH CHECK
    are both exactly the shared customer expression."""
    problems = []
    for oid, name in customer_tables(conn):
        if not any(is_the_customer_policy(*policy[1:]) for policy in policies_reaching_portal_app(conn, oid)):
            problems.append(f"table {name}: has no portal_app policy reading the customer setting for every command")
    return problems


def no_other_policy_reaches_portal_app_on_a_customer_table(conn):
    """Policies add up: any extra policy that applies to portal_app, directly,
    through PUBLIC or through an inherited role, could only widen what it sees."""
    problems = []
    for oid, name in customer_tables(conn):
        found_the_customer_policy = False
        for policy, command, permissive, roles, using, check in policies_reaching_portal_app(conn, oid):
            if is_the_customer_policy(command, permissive, roles, using, check) and not found_the_customer_policy:
                found_the_customer_policy = True
                continue
            problems.append(f"table {name}: policy {policy} (FOR {COMMAND_NAMES[command]}, to {roles}) "
                            f"reaches portal_app but is not the customer policy")
    return problems


def portal_app_belongs_to_no_role_but_portal_ops(conn):
    """portal_app's only membership is portal_ops (for SET LOCAL ROLE). Any
    other role it belongs to would hand it that role's policies and grants."""
    return [f"role portal_app: is a member of {role}" for (role,) in rows(conn, """
        SELECT m.roleid::regrole::text FROM pg_auth_members m
        WHERE m.member = (SELECT oid FROM pg_roles WHERE rolname = 'portal_app')
          AND m.roleid <> (SELECT oid FROM pg_roles WHERE rolname = 'portal_ops')
        ORDER BY 1""")]


def the_customer_helper_is_the_stable_nullif_function(conn):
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


def no_function_runs_with_its_owners_rights(conn):
    return [f"function {name}: is SECURITY DEFINER" for (name,) in rows(conn, f"""
        SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE p.prosecdef AND {USER_SCHEMAS} ORDER BY 1""")]


def every_view_uses_the_callers_rights_and_no_materialised_view_exists(conn):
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


def no_portal_role_is_superuser_or_bypasses_row_level_security(conn):
    """The three portal roles, and every role they are members of, by exact name: the cloud server's own admin login is not ours."""
    return [f"role {name}: is superuser or has BYPASSRLS" for (name,) in rows(conn, """
        WITH RECURSIVE reach(oid) AS (
            SELECT oid FROM pg_roles WHERE rolname IN ('portal_owner', 'portal_app', 'portal_ops')
            UNION
            SELECT m.roleid FROM pg_auth_members m JOIN reach r ON m.member = r.oid)
        SELECT rolname FROM pg_roles WHERE oid IN (SELECT oid FROM reach) AND (rolsuper OR rolbypassrls) ORDER BY 1""")]


def nobody_inherits_portal_ops(conn):
    """portal_ops is reached only by SET LOCAL ROLE, never held by default."""
    return [f"role {member}: inherits portal_ops" for (member,) in rows(conn, """
        SELECT m.member::regrole::text FROM pg_auth_members m
        WHERE m.roleid = (SELECT oid FROM pg_roles WHERE rolname = 'portal_ops') AND m.inherit_option ORDER BY 1""")]


def portal_app_owns_nothing(conn):
    return [f"portal_app owns {kind}: {name}" for kind, name in rows(conn, """
        SELECT d.classid::regclass::text, pg_describe_object(d.classid, d.objid, d.objsubid)
        FROM pg_shdepend d
        WHERE d.deptype = 'o'
          AND d.refobjid = (SELECT oid FROM pg_roles WHERE rolname = 'portal_app')
          AND d.dbid IN (0, (SELECT oid FROM pg_database WHERE datname = current_database()))
        ORDER BY 2""")]


def portal_app_writes_only_audit_rows_and_its_own_sign_in(conn):
    """Across every table, view and sequence in every schema (inherited grants
    included): portal_app may INSERT into public.audit, INSERT the two key
    columns of public.app_users and UPDATE last_seen there. Nothing else."""
    problems = []
    for oid, name, kind in rows(conn, f"""
            SELECT c.oid, n.nspname || '.' || c.relname, c.relkind
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S') AND {USER_SCHEMAS} ORDER BY 2"""):
        label = f"{KIND_NAMES[kind]} {name}"
        if kind == "S":
            problems += [f"{label}: portal_app holds {privilege}" for privilege in SEQUENCE_WRITE_PRIVILEGES
                         if value(conn, "SELECT has_sequence_privilege('portal_app', %s::oid, %s)", [oid, privilege])]
            continue
        allowed = ALLOWED_WRITES.get(name, {})
        for privilege in COLUMN_PRIVILEGES:
            permitted = allowed.get(privilege, ())
            if permitted == WHOLE_TABLE:
                continue
            if portal_app_holds_on_whole_relation(conn, oid, privilege):
                problems.append(f"{label}: portal_app holds {privilege} on the whole {KIND_NAMES[kind]}")
                continue
            extra = [c for c in columns_of(conn, oid)
                     if c not in permitted and portal_app_holds_on_column(conn, oid, c, privilege)]
            if extra:
                problems.append(f"{label}: portal_app holds {privilege} on {', '.join(extra)}")
        problems += [f"{label}: portal_app holds {privilege}" for privilege in WHOLE_TABLE_PRIVILEGES
                     if portal_app_holds_on_whole_relation(conn, oid, privilege)]
    return problems


def portal_app_reads_no_audit_rows_and_only_the_sync_stamp(conn):
    """The audit log and the sync counts and changes name other customers' records."""
    problems = []
    for name, readable in LIMITED_READS.items():
        oid = value(conn, "SELECT to_regclass(%s)::oid", [name])
        if oid is None:
            problems.append(f"table {name}: missing")
            continue
        extra = [c for c in columns_of(conn, oid) if c not in readable and portal_app_holds_on_column(conn, oid, c, "SELECT")]
        if extra:
            problems.append(f"table {name}: portal_app can read {', '.join(extra)}")
    return problems


def every_foreign_key_into_a_customer_table_pairs_customer_id(conn):
    """A foreign key into a customer table must match customer_id to
    customer_id, so a row can never point at another customer's row. The one
    single-column exception is customer_id itself pointing at public.customers."""
    customer_table_names = {name for _oid, name in customer_tables(conn)}
    problems = []
    for constraint, child, parent, child_columns, parent_columns in rows(conn, f"""
            SELECT con.conname, cn.nspname || '.' || cc.relname, n.nspname || '.' || pc.relname,
                   (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.conkey) WITH ORDINALITY AS k(num, i)
                    JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num),
                   (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.confkey) WITH ORDINALITY AS k(num, i)
                    JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num)
            FROM pg_constraint con
            JOIN pg_class pc ON pc.oid = con.confrelid JOIN pg_namespace n ON n.oid = pc.relnamespace
            JOIN pg_class cc ON cc.oid = con.conrelid JOIN pg_namespace cn ON cn.oid = cc.relnamespace
            WHERE con.contype = 'f' AND {USER_SCHEMAS}
            ORDER BY 2, 1"""):
        if parent not in customer_table_names:
            continue
        pairs_customer_id = ("customer_id", "customer_id") in zip(child_columns, parent_columns)
        if pairs_customer_id and (len(child_columns) > 1 or parent == "public.customers"):
            continue
        problems.append(f"table {child}: foreign key {constraint} points at customer table {parent} "
                        f"without pairing customer_id on both sides ({', '.join(child_columns)} -> {', '.join(parent_columns)})")
    return problems


RULES = (
    every_table_has_row_level_security_enabled_and_forced,
    every_table_has_a_policy,
    every_customer_table_has_the_customer_policy_for_portal_app,
    no_other_policy_reaches_portal_app_on_a_customer_table,
    portal_app_belongs_to_no_role_but_portal_ops,
    the_customer_helper_is_the_stable_nullif_function,
    no_function_runs_with_its_owners_rights,
    every_view_uses_the_callers_rights_and_no_materialised_view_exists,
    no_portal_role_is_superuser_or_bypasses_row_level_security,
    nobody_inherits_portal_ops,
    portal_app_owns_nothing,
    portal_app_writes_only_audit_rows_and_its_own_sign_in,
    portal_app_reads_no_audit_rows_and_only_the_sync_stamp,
    every_foreign_key_into_a_customer_table_pairs_customer_id,
)


def find_problems(conn):
    """Run every rule on an open connection. Returns a list of problems,
    each naming the table or object; empty means the database passes."""
    problems = []
    for rule in RULES:
        problems += rule(conn)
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
    print(f"build check passed: all {len(RULES)} rules")


if __name__ == "__main__":
    main()
