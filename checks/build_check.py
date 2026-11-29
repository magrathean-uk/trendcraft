# What it is for: reads the migrated database's own catalogue and fails the build, naming the table or object, if any isolation safeguard is missing.
# What uses it: check.sh and infra/deploy.sh run `python -m checks.build_check`; tests/db/test_build_check.py calls find_problems() directly.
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
HELPER_BODIES = {
    "current_customer_id": ("uuid", "SELECT nullif(current_setting('app.customer_id', true), '')::uuid"),
    "current_user_key": ("text", "SELECT current_setting('app.user_key', true)"),
}
USER_EXPRESSION = "(user_key = current_user_key())"
MEMBERSHIP_EXPRESSION = ("(user_id IN ( SELECT app_users.user_id FROM app_users "
                         "WHERE (app_users.user_key = current_user_key())))")
APP_POLICIES = {
    "public.app_users": {
        "app_users_own_row_read": ("r", USER_EXPRESSION, None),
        "app_users_own_row_insert": ("a", None, USER_EXPRESSION),
        "app_users_own_row_update": ("w", USER_EXPRESSION, USER_EXPRESSION),
    },
    "public.membership": {"membership_own_row_read": ("r", MEMBERSHIP_EXPRESSION, None)},
    "public.audit": {"audit_app_insert_only": ("a", None, "true")},
    "public.sync_status": {"sync_status_app_read": ("r", "true", None)},
    "public.schema_migrations": {},
}
REQUIRED_MEMBERSHIPS = {("portal_app", "portal_ops"), ("portal_owner", "portal_ops")}
ROLE_LOGINS = {"portal_app": True, "portal_owner": True, "portal_ops": False}
REQUIRED_FOREIGN_KEYS = (
    ("order_lines", "order_id", "orders"),
    ("order_lines", "product_id", "products"),
    ("programmes", "product_id", "products"),
    ("enrolments", "programme_id", "programmes"),
    ("enrolments", "person_id", "people"),
)
# What portal_app may write: table -> privilege -> the only columns allowed (WHOLE_TABLE means every column).
WHOLE_TABLE = "whole table"
ALLOWED_WRITES = {
    "public.audit": {"INSERT": WHOLE_TABLE},
    "public.app_users": {"INSERT": ("tenant_id", "object_id"), "UPDATE": ("last_seen", "chosen_customer_id")},
}
# portal_app may write its own chosen customer only because this foreign key ties it to one of the same user's
# memberships, and clears it (that column only) when the membership goes: (columns, referenced table, columns).
CHOICE_FOREIGN_KEY = (("user_id", "chosen_customer_id"), "public.membership", ("user_id", "customer_id"))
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

# PostgreSQL reserves schema names beginning with the literal prefix pg_.
USER_SCHEMAS = "n.nspname <> 'information_schema' AND NOT starts_with(n.nspname, 'pg_')"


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


def normalise_expression(expression):
    return " ".join(expression.split()) if expression is not None else None


def portal_app_has_only_the_expected_policies_on_other_tables(conn):
    problems = []
    for name, expected in APP_POLICIES.items():
        oid = value(conn, "SELECT to_regclass(%s)::oid", [name])
        if oid is None:
            problems.append(f"table {name}: missing")
            continue
        seen = set()
        for policy, command, permissive, roles, using, check in policies_reaching_portal_app(conn, oid):
            seen.add(policy)
            expressions = command, normalise_expression(using), normalise_expression(check)
            if not permissive or roles != "portal_app" or expected.get(policy) != expressions:
                problems.append(f"table {name}: policy {policy} has unexpected command, roles, USING or WITH CHECK")
        problems += [f"table {name}: missing policy {policy}" for policy in sorted(expected.keys() - seen)]
    return problems


def portal_memberships_are_only_the_explicit_switch_to_ops(conn):
    """Check both ends of each grant, including the edges that could extend a SET ROLE chain."""
    problems = []
    seen = set()
    for member, role, inherit, admin, can_set in rows(conn, """
            SELECT member.rolname, target.rolname, m.inherit_option, m.admin_option, m.set_option
            FROM pg_auth_members m
            JOIN pg_roles member ON member.oid = m.member
            JOIN pg_roles target ON target.oid = m.roleid
            WHERE starts_with(member.rolname, 'portal_') OR starts_with(target.rolname, 'portal_')
            ORDER BY 1, 2"""):
        pair = member, role
        seen.add(pair)
        if pair not in REQUIRED_MEMBERSHIPS and not member.startswith("portal_") and admin and not inherit and not can_set:
            # PostgreSQL 16+ gives whoever creates a role an admin-only grant of it (on Azure, the server's admin login):
            # it may hand the role out but can neither act as it nor inherit its rights. Anything more still fails.
            continue
        if pair not in REQUIRED_MEMBERSHIPS:
            problems.append(f"role {member}: is a member of {role}")
        elif inherit:
            problems.append(f"role {member}: inherits {role}")
        elif admin or not can_set:
            problems.append(f"role {member}: grant of {role} must have ADMIN FALSE and SET TRUE")
    problems += [f"role {member}: missing grant of {role}" for member, role in sorted(REQUIRED_MEMBERSHIPS - seen)]
    return problems


def portal_roles_have_expected_attributes(conn):
    problems = []
    found = {name: tuple(flags) for name, *flags in rows(conn, """
        SELECT rolname, rolcanlogin, rolcreaterole, rolcreatedb, rolreplication
        FROM pg_roles WHERE rolname = ANY(%s)""", [list(ROLE_LOGINS)])}
    for name, login in ROLE_LOGINS.items():
        if name not in found:
            problems.append(f"role {name}: missing")
        elif found[name] != (login, False, False, False):
            problems.append(f"role {name}: expected {'LOGIN' if login else 'NOLOGIN'}, "
                            "NOCREATEROLE, NOCREATEDB and NOREPLICATION")
    return problems


def helper_problems(conn, name, return_type, expected_body):
    found = rows(conn, """SELECT prosrc, prosecdef, provolatile, proconfig, lanname, prorettype::regtype::text, pronargs
                          FROM pg_proc JOIN pg_language ON pg_language.oid = prolang
                          WHERE proname = %s AND pronamespace = 'public'::regnamespace""", [name])
    label = f"function {name}()"
    if len(found) != 1:
        return [f"{label}: expected exactly one definition"]
    body, definer, volatility, settings, language, actual_type, arguments = found[0]
    problems = []
    if " ".join(body.split()) != expected_body:
        expression = "the nullif expression" if name == "current_customer_id" else "the user key expression"
        problems.append(f"{label}: body is not {expression}")
    if definer:
        problems.append(f"{label}: is SECURITY DEFINER")
    if volatility != "s":
        problems.append(f"{label}: is not STABLE")
    if settings is not None:
        problems.append(f"{label}: has function-local settings")
    if (language, actual_type, arguments) != ("sql", return_type, 0):
        problems.append(f"{label}: expected a SQL function returning {return_type} with no arguments")
    return problems


def the_policy_helpers_read_only_the_request_settings(conn):
    return [problem for name, (return_type, body) in HELPER_BODIES.items()
            for problem in helper_problems(conn, name, return_type, body)]


def no_foreign_table_exists(conn):
    return [f"foreign table {name}: not allowed" for (name,) in rows(conn, f"""
        SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'f' AND {USER_SCHEMAS} ORDER BY 1""")]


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


def foreign_keys(conn):
    return rows(conn, f"""
            SELECT con.conname, cn.nspname || '.' || cc.relname, n.nspname || '.' || pc.relname,
                   (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.conkey) WITH ORDINALITY AS k(num, i)
                    JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num),
                   (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.confkey) WITH ORDINALITY AS k(num, i)
                    JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num)
            FROM pg_constraint con
            JOIN pg_class pc ON pc.oid = con.confrelid JOIN pg_namespace n ON n.oid = pc.relnamespace
            JOIN pg_class cc ON cc.oid = con.conrelid JOIN pg_namespace cn ON cn.oid = cc.relnamespace
            WHERE con.contype = 'f' AND {USER_SCHEMAS}
            ORDER BY 2, 1""")


def every_foreign_key_into_a_customer_table_pairs_customer_id(conn):
    """A reference into a customer table must pair both customer IDs.
    The single-column exception is customer_id itself pointing to public.customers."""
    customer_table_names = {name for _oid, name in customer_tables(conn)}
    problems = []
    for constraint, child, parent, child_columns, parent_columns in foreign_keys(conn):
        if parent not in customer_table_names:
            continue
        pairs_customer_id = ("customer_id", "customer_id") in zip(child_columns, parent_columns)
        if pairs_customer_id and (len(child_columns) > 1 or parent == "public.customers"):
            continue
        problems.append(f"table {child}: foreign key {constraint} points at customer table {parent} "
                        f"without pairing customer_id on both sides ({', '.join(child_columns)} -> {', '.join(parent_columns)})")
    return problems


def required_composite_foreign_keys_exist(conn):
    actual = {(child, parent, tuple(child_columns), tuple(parent_columns))
              for _, child, parent, child_columns, parent_columns in foreign_keys(conn)}
    problems = []
    for child, key, parent in REQUIRED_FOREIGN_KEYS:
        columns = "customer_id", key
        if (f"public.{child}", f"public.{parent}", columns, columns) not in actual:
            problems.append(f"table public.{child}: missing foreign key {child}_customer_id_{key}_fkey "
                            f"(customer_id, {key}) -> public.{parent}")
    return problems


def the_chosen_customer_is_always_one_of_the_users_memberships(conn):
    """portal_app may update app_users.chosen_customer_id, so the database itself must refuse any value that is not
    one of the same user's memberships, and must clear the value when that membership is removed. The key must be
    validated (no row escapes it) and MATCH SIMPLE: MATCH FULL would refuse a user ID with no choice, which every
    first sign-in writes."""
    columns, parent, parent_columns = CHOICE_FOREIGN_KEY
    found = rows(conn, """
        SELECT con.confdeltype, con.confmatchtype, con.convalidated,
               (SELECT array_agg(a.attname ORDER BY a.attname) FROM unnest(con.confdelsetcols) AS k(num)
                JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num)
        FROM pg_constraint con
        WHERE con.contype = 'f' AND con.conrelid = 'public.app_users'::regclass
          AND con.confrelid = to_regclass(%s)
          AND (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.conkey) WITH ORDINALITY AS k(num, i)
               JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.num) = %s::name[]
          AND (SELECT array_agg(a.attname ORDER BY k.i) FROM unnest(con.confkey) WITH ORDINALITY AS k(num, i)
               JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.num) = %s::name[]""",
        [parent, list(columns), list(parent_columns)])
    if not any(delete == "n" and match == "s" and validated and set_columns == ["chosen_customer_id"]
               for delete, match, validated, set_columns in found):
        return [f"table public.app_users: missing foreign key ({', '.join(columns)}) -> {parent} "
                f"({', '.join(parent_columns)}) MATCH SIMPLE ON DELETE SET NULL (chosen_customer_id), validated"]
    return []


RULES = (
    every_table_has_row_level_security_enabled_and_forced,
    every_table_has_a_policy,
    every_customer_table_has_the_customer_policy_for_portal_app,
    no_other_policy_reaches_portal_app_on_a_customer_table,
    portal_app_has_only_the_expected_policies_on_other_tables,
    portal_memberships_are_only_the_explicit_switch_to_ops,
    portal_roles_have_expected_attributes,
    the_policy_helpers_read_only_the_request_settings,
    no_foreign_table_exists,
    no_function_runs_with_its_owners_rights,
    every_view_uses_the_callers_rights_and_no_materialised_view_exists,
    no_portal_role_is_superuser_or_bypasses_row_level_security,
    portal_app_owns_nothing,
    portal_app_writes_only_audit_rows_and_its_own_sign_in,
    portal_app_reads_no_audit_rows_and_only_the_sync_stamp,
    every_foreign_key_into_a_customer_table_pairs_customer_id,
    required_composite_foreign_keys_exist,
    the_chosen_customer_is_always_one_of_the_users_memberships,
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
