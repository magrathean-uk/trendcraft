# What it is for: proves the build check passes on the real schema and fails, naming the object, on each defect it exists to catch (acceptance check 4).
# What uses it: pytest, through check.sh and the pipeline.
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
    ("open policy for portal_app", "CREATE POLICY leak ON orders FOR SELECT TO portal_app USING (true)",
     "table public.orders: portal_app policy leak USING does not read the customer setting"),
    ("open policy for everyone", "CREATE POLICY leak ON people FOR SELECT USING (true)",
     "table public.people: portal_app policy leak USING does not read the customer setting"),
    ("policy widened", "ALTER POLICY orders_customer_isolation ON orders USING (customer_id = current_customer_id() OR true)",
     "table public.orders: portal_app policy orders_customer_isolation USING does not read the customer setting"),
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
     "table public.orders: portal_app holds INSERT on"),
    ("portal_app may delete audit rows", "GRANT DELETE ON audit TO portal_app",
     "table public.audit: portal_app holds DELETE"),
    ("portal_app may read audit", "GRANT SELECT ON audit TO portal_app",
     "table public.audit: portal_app can read the audit log"),
    ("portal_app may set the staff flag", "GRANT UPDATE (is_staff) ON app_users TO portal_app",
     "table public.app_users: portal_app holds UPDATE on is_staff"),
    ("portal_app given BYPASSRLS", "ALTER ROLE portal_app BYPASSRLS",
     "role portal_app: is superuser or has BYPASSRLS"),
    ("portal_app inherits portal_ops", "GRANT portal_ops TO portal_app WITH INHERIT TRUE",
     "role portal_app: inherits portal_ops"),
    ("single-column foreign key", "ALTER TABLE order_lines ADD CONSTRAINT loose FOREIGN KEY (order_id) REFERENCES orders (order_id)",
     "table order_lines: single-column foreign key loose (order_id) points at customer table orders"),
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
