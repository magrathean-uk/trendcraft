# What it is for: proves the build check passes on the real schema and fails, naming the object, on each defect it exists to catch (acceptance check 4).
# What uses it: pytest, through check.sh.
# What would break without it: the build check could silently stop checking something and still print "passed".

import pytest

from checks.build_check import find_problems

# Each case: a short name, the SQL that introduces one defect, and text the
# build check must print. Every case runs in a transaction that is rolled back.
DEFECTS = [
    ("rls disabled", "ALTER TABLE orders DISABLE ROW LEVEL SECURITY",
     "table public.orders: row-level security is not enabled"),
    ("force removed", "ALTER TABLE orders NO FORCE ROW LEVEL SECURITY",
     "table public.orders: row-level security is not forced"),
    ("policies dropped", "DROP POLICY products_customer_isolation ON products; DROP POLICY products_ops_all ON products",
     "table public.products: has no policy"),
    ("only the customer policy dropped", "DROP POLICY products_customer_isolation ON products",
     "table public.products: has no portal_app policy reading the customer setting for every command"),
    ("customer policy narrowed to SELECT",
     "DROP POLICY orders_customer_isolation ON orders; CREATE POLICY orders_customer_isolation ON orders "
     "FOR SELECT TO portal_app USING (customer_id = current_customer_id())",
     "table public.orders: has no portal_app policy reading the customer setting for every command"),
    ("open policy for portal_app", "CREATE POLICY leak ON orders FOR SELECT TO portal_app USING (true)",
     "table public.orders: policy leak (FOR SELECT, to portal_app) reaches portal_app but is not the customer policy"),
    ("open delete policy for portal_app", "CREATE POLICY leak ON order_lines FOR DELETE TO portal_app USING (true)",
     "table public.order_lines: policy leak (FOR DELETE, to portal_app) reaches portal_app but is not the customer policy"),
    ("open policy for everyone", "CREATE POLICY leak ON people FOR SELECT USING (true)",
     "table public.people: policy leak (FOR SELECT, to PUBLIC) reaches portal_app but is not the customer policy"),
    ("open policy through an inherited role",
     "CREATE ROLE reporting_reader NOLOGIN; GRANT reporting_reader TO portal_app WITH INHERIT TRUE; "
     "CREATE POLICY leak ON orders TO reporting_reader USING (true)",
     "table public.orders: policy leak (FOR ALL, to reporting_reader) reaches portal_app but is not the customer policy"),
    ("open policy two inherited roles up",
     "CREATE ROLE reporting_reader NOLOGIN; CREATE ROLE reporting_base NOLOGIN; GRANT reporting_base TO reporting_reader; "
     "GRANT reporting_reader TO portal_app; CREATE POLICY leak ON orders TO reporting_base USING (true)",
     "table public.orders: policy leak (FOR ALL, to reporting_base) reaches portal_app but is not the customer policy"),
    ("portal_app made a member of another role", "CREATE ROLE reporting_reader NOLOGIN; GRANT reporting_reader TO portal_app",
     "role portal_app: is a member of reporting_reader"),
    ("policy widened", "ALTER POLICY orders_customer_isolation ON orders USING (customer_id = current_customer_id() OR true)",
     "table public.orders: has no portal_app policy reading the customer setting for every command"),
    ("helper uses the bare cast", "CREATE OR REPLACE FUNCTION current_customer_id() RETURNS uuid LANGUAGE sql STABLE "
     "AS $$ SELECT current_setting('app.customer_id', true)::uuid $$",
     "function current_customer_id(): body is not the nullif expression"),
    ("security definer function", "CREATE FUNCTION peek() RETURNS bigint LANGUAGE sql SECURITY DEFINER AS $$ SELECT 1::bigint $$",
     "function peek(): is SECURITY DEFINER"),
    ("view without security_invoker", "CREATE VIEW order_summary AS SELECT customer_id, count(*) FROM orders GROUP BY 1",
     "view public.order_summary: lacks security_invoker"),
    ("materialised view", "CREATE MATERIALIZED VIEW order_cache AS SELECT * FROM orders",
     "materialised view public.order_cache: not allowed"),
    ("portal_app owns a table", "CREATE TABLE scratch (id int); ALTER TABLE scratch OWNER TO portal_app",
     "portal_app owns pg_class: table scratch"),
    ("portal_app may write orders", "GRANT INSERT ON orders TO portal_app",
     "table public.orders: portal_app holds INSERT on the whole table"),
    ("portal_app may insert into a table with no columns",
     "CREATE TABLE extra (); ALTER TABLE extra ENABLE ROW LEVEL SECURITY; ALTER TABLE extra FORCE ROW LEVEL SECURITY; "
     "GRANT INSERT ON extra TO portal_app",
     "table public.extra: portal_app holds INSERT on the whole table"),
    ("portal_app may update through a view",
     "CREATE VIEW order_edit WITH (security_invoker = true) AS SELECT * FROM orders; GRANT UPDATE ON order_edit TO portal_app",
     "view public.order_edit: portal_app holds UPDATE on the whole view"),
    ("portal_app may use a sequence", "CREATE SEQUENCE ticket_numbers; GRANT USAGE ON ticket_numbers TO portal_app",
     "sequence public.ticket_numbers: portal_app holds USAGE"),
    ("portal_app may delete audit rows", "GRANT DELETE ON audit TO portal_app",
     "table public.audit: portal_app holds DELETE"),
    ("portal_app may read audit", "GRANT SELECT ON audit TO portal_app",
     "table public.audit: portal_app can read"),
    ("portal_app may read sync counts and changes", "GRANT SELECT ON sync_status TO portal_app",
     "table public.sync_status: portal_app can read singleton, counts, diff"),
    ("portal_app may set the staff flag", "GRANT UPDATE (is_staff) ON app_users TO portal_app",
     "table public.app_users: portal_app holds UPDATE on is_staff"),
    ("portal_app may change its own user ID", "GRANT UPDATE (user_id) ON app_users TO portal_app",
     "table public.app_users: portal_app holds UPDATE on user_id"),
    ("chosen customer no longer tied to a membership",
     "ALTER TABLE app_users DROP CONSTRAINT app_users_chosen_customer_is_a_membership",
     "table public.app_users: missing foreign key (user_id, chosen_customer_id) -> public.membership"),
    ("chosen customer tied to any customer instead of the user's membership",
     "ALTER TABLE app_users DROP CONSTRAINT app_users_chosen_customer_is_a_membership; "
     "ALTER TABLE app_users ADD FOREIGN KEY (chosen_customer_id) REFERENCES customers (customer_id)",
     "table public.app_users: missing foreign key (user_id, chosen_customer_id) -> public.membership"),
    ("chosen customer left dangling when its membership is removed",
     "ALTER TABLE app_users DROP CONSTRAINT app_users_chosen_customer_is_a_membership; "
     "ALTER TABLE app_users ADD FOREIGN KEY (user_id, chosen_customer_id) REFERENCES membership (user_id, customer_id) "
     "ON DELETE NO ACTION",
     "table public.app_users: missing foreign key (user_id, chosen_customer_id) -> public.membership"),
    # MATCH FULL refuses a user row with a user ID and no choice, which is every first sign-in; so the users go first
    # (in the rolled-back transaction), or adding it would fail on them.
    ("chosen customer tied with MATCH FULL",
     "ALTER TABLE app_users DROP CONSTRAINT app_users_chosen_customer_is_a_membership; TRUNCATE app_users CASCADE; "
     "ALTER TABLE app_users ADD FOREIGN KEY (user_id, chosen_customer_id) REFERENCES membership (user_id, customer_id) "
     "MATCH FULL ON DELETE SET NULL (chosen_customer_id)",
     "table public.app_users: missing foreign key (user_id, chosen_customer_id) -> public.membership"),
    # NOT VALID leaves rows written before it unchecked.
    ("chosen customer foreign key not validated",
     "ALTER TABLE app_users DROP CONSTRAINT app_users_chosen_customer_is_a_membership; "
     "ALTER TABLE app_users ADD FOREIGN KEY (user_id, chosen_customer_id) REFERENCES membership (user_id, customer_id) "
     "ON DELETE SET NULL (chosen_customer_id) NOT VALID",
     "table public.app_users: missing foreign key (user_id, chosen_customer_id) -> public.membership"),
    ("app_users look-alike in another schema",
     "CREATE SCHEMA side; CREATE TABLE side.app_users (tenant_id uuid, object_id uuid); "
     "GRANT INSERT (tenant_id, object_id) ON side.app_users TO portal_app",
     "table side.app_users: portal_app holds INSERT on tenant_id, object_id"),
    ("audit look-alike in another schema",
     "CREATE SCHEMA side; CREATE TABLE side.audit (customer_id uuid, note text); "
     "ALTER TABLE side.audit ENABLE ROW LEVEL SECURITY; ALTER TABLE side.audit FORCE ROW LEVEL SECURITY; "
     "CREATE POLICY open ON side.audit TO portal_app USING (true)",
     "table side.audit: policy open (FOR ALL, to portal_app) reaches portal_app but is not the customer policy"),
    ("portal_app given BYPASSRLS", "ALTER ROLE portal_app BYPASSRLS",
     "role portal_app: is superuser or has BYPASSRLS"),
    ("a role portal_app belongs to has BYPASSRLS",
     "CREATE ROLE reach_bypass NOLOGIN BYPASSRLS; GRANT reach_bypass TO portal_app WITH INHERIT FALSE, SET FALSE",
     "role reach_bypass: is superuser or has BYPASSRLS"),
    ("portal_app inherits portal_ops", "GRANT portal_ops TO portal_app WITH INHERIT TRUE",
     "role portal_app: inherits portal_ops"),
    ("single-column foreign key", "ALTER TABLE order_lines ADD CONSTRAINT loose FOREIGN KEY (order_id) REFERENCES orders (order_id)",
     "table public.order_lines: foreign key loose points at customer table public.orders without pairing customer_id"),
    ("customer_id foreign key to a customer table other than customers",
     "CREATE UNIQUE INDEX one_manager ON account_managers (customer_id); "
     "ALTER TABLE people ADD CONSTRAINT loose FOREIGN KEY (customer_id) REFERENCES account_managers (customer_id)",
     "table public.people: foreign key loose points at customer table public.account_managers without pairing customer_id"),
    ("composite foreign key without customer_id",
     "CREATE UNIQUE INDEX order_and_reference ON orders (order_id, reference); "
     "ALTER TABLE order_lines ADD COLUMN order_reference text; "
     "ALTER TABLE order_lines ADD CONSTRAINT loose FOREIGN KEY (order_id, order_reference) REFERENCES orders (order_id, reference)",
     "table public.order_lines: foreign key loose points at customer table public.orders without pairing customer_id"),
]


DEFECTS += [
    (f"{policy} has {clause} widened", f"ALTER POLICY {policy} ON {table} {clause} (true)",
     f"table public.{table}: policy {policy}")
    for table, policy, clause in (
        ("app_users", "app_users_own_row_read", "USING"),
        ("app_users", "app_users_own_row_insert", "WITH CHECK"),
        ("app_users", "app_users_own_row_update", "USING"),
        ("app_users", "app_users_own_row_update", "WITH CHECK"),
        ("membership", "membership_own_row_read", "USING"),
    )
]

DEFECTS += [
    ("audit insert policy dropped", "DROP POLICY audit_app_insert_only ON audit",
     "table public.audit: missing policy audit_app_insert_only"),
    ("audit select policy added", "CREATE POLICY audit_leak ON audit FOR SELECT TO portal_app USING (true)",
     "table public.audit: policy audit_leak"),
    ("sync stamp policy altered", "ALTER POLICY sync_status_app_read ON sync_status USING (false)",
     "table public.sync_status: policy sync_status_app_read"),
    ("portal_app may grant portal_ops", "GRANT portal_ops TO portal_app WITH ADMIN OPTION",
     "role portal_app: grant of portal_ops must have ADMIN FALSE"),
    ("portal_app cannot switch to portal_ops", "GRANT portal_ops TO portal_app WITH SET FALSE",
     "role portal_app: grant of portal_ops must have ADMIN FALSE and SET TRUE"),
    ("portal_app can switch two roles up",
     "CREATE ROLE reader; GRANT reader TO portal_ops; CREATE POLICY leak ON orders TO reader USING (true)",
     "role portal_ops: is a member of reader"),
    ("portal_owner cannot switch to portal_ops", "REVOKE portal_ops FROM portal_owner",
     "role portal_owner: missing grant of portal_ops"),
    ("portal_app can create roles", "ALTER ROLE portal_app CREATEROLE", "role portal_app: expected LOGIN"),
    ("portal_app can create databases", "ALTER ROLE portal_app CREATEDB", "role portal_app: expected LOGIN"),
    ("portal_app can replicate", "ALTER ROLE portal_app REPLICATION", "NOREPLICATION"),
    ("portal_app cannot log in", "ALTER ROLE portal_app NOLOGIN", "role portal_app: expected LOGIN"),
    ("portal_ops can log in", "ALTER ROLE portal_ops LOGIN", "role portal_ops: expected NOLOGIN"),
    ("user schema resembles temporary schema", "CREATE SCHEMA pgxtemp; CREATE TABLE pgxtemp.extra (id int)",
     "table pgxtemp.extra: row-level security is not enabled"),
    ("user schema resembles toast schema", "CREATE SCHEMA pg1toast; CREATE TABLE pg1toast.extra (id int)",
     "table pg1toast.extra: row-level security is not enabled"),
    ("customer helper overrides its setting", "ALTER FUNCTION current_customer_id() SET app.customer_id = 'invalid'",
     "function current_customer_id(): has function-local settings"),
    ("user helper overrides its setting", "ALTER FUNCTION current_user_key() SET app.user_key = 'invalid'",
     "function current_user_key(): has function-local settings"),
    ("foreign table",
     "CREATE FOREIGN DATA WRAPPER check_wrapper; CREATE SERVER check_server FOREIGN DATA WRAPPER check_wrapper; "
     "CREATE FOREIGN TABLE extra (id int) SERVER check_server; GRANT SELECT ON extra TO portal_app",
     "foreign table public.extra: not allowed"),
]

DEFECTS += [
    (f"missing {constraint}", f"ALTER TABLE {table} DROP CONSTRAINT {constraint}",
     f"table public.{table}: missing foreign key {constraint}")
    for table, constraint in (
        ("order_lines", "order_lines_customer_id_order_id_fkey"),
        ("order_lines", "order_lines_customer_id_product_id_fkey"),
        ("programmes", "programmes_customer_id_product_id_fkey"),
        ("enrolments", "enrolments_customer_id_programme_id_fkey"),
        ("enrolments", "enrolments_customer_id_person_id_fkey"),
    )
]


def test_the_migrated_database_passes(admin_conn):
    assert find_problems(admin_conn) == []


@pytest.mark.parametrize("statement, expected", [(d[1], d[2]) for d in DEFECTS], ids=[d[0] for d in DEFECTS])
def test_the_build_check_names_each_defect(admin_conn, statement, expected):
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute(statement)
        problems = find_problems(admin_conn)
    finally:
        admin_conn.execute("ROLLBACK")
    assert any(expected in p for p in problems), problems
    assert find_problems(admin_conn) == [], "the defect outlived its rolled-back transaction"


def test_a_correct_view_with_security_invoker_passes(admin_conn):
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute("CREATE VIEW order_summary WITH (security_invoker = true) AS "
                           "SELECT customer_id, count(*) FROM orders GROUP BY 1")
        problems = find_problems(admin_conn)
    finally:
        admin_conn.execute("ROLLBACK")
    assert problems == []


def test_a_platform_admin_with_bypassrls_outside_the_portal_roles_passes(admin_conn):
    """A cloud server's own admin login may hold BYPASSRLS; it is not a portal role and no portal role reaches it."""
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute("CREATE ROLE portaladmin_like NOLOGIN BYPASSRLS")
        problems = find_problems(admin_conn)
    finally:
        admin_conn.execute("ROLLBACK")
    assert problems == [], problems


def test_a_creators_admin_only_grant_of_a_portal_role_passes(admin_conn):
    """On PostgreSQL 16+ a role's creator holds an admin-only grant of it; that alone is not access."""
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute("CREATE ROLE creator_like NOLOGIN")
        admin_conn.execute("GRANT portal_app TO creator_like WITH ADMIN TRUE, INHERIT FALSE, SET FALSE")
        problems = find_problems(admin_conn)
    finally:
        admin_conn.execute("ROLLBACK")
    assert problems == [], problems


@pytest.mark.parametrize("options", ["ADMIN TRUE, INHERIT FALSE, SET TRUE", "ADMIN TRUE, INHERIT TRUE, SET FALSE",
                                     "ADMIN FALSE, INHERIT FALSE, SET TRUE"])
def test_an_outside_role_that_can_act_as_a_portal_role_fails(admin_conn, options):
    try:
        admin_conn.execute("BEGIN")
        admin_conn.execute("CREATE ROLE outsider_like NOLOGIN")
        admin_conn.execute(f"GRANT portal_owner TO outsider_like WITH {options}")
        problems = find_problems(admin_conn)
    finally:
        admin_conn.execute("ROLLBACK")
    assert "role outsider_like: is a member of portal_owner" in problems, problems
