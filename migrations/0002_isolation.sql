-- What it is for: switches on row-level security everywhere and writes the policies and grants that keep customers apart.
-- What uses it: `python -m app.cli migrate`, run as portal_owner; the roles themselves come from `python -m app.cli bootstrap`.
-- What would break without it: portal_app could read every customer's rows, or none at all.

-- The one shared customer expression. An unset setting reads as NULL on a fresh
-- connection but as an empty string once any transaction on that connection has
-- set it; nullif turns both into NULL, so "no customer" matches no rows instead
-- of raising a cast error. SECURITY INVOKER and STABLE: it runs with the caller's
-- rights and the planner can inline it into each policy.
CREATE FUNCTION current_customer_id() RETURNS uuid
    LANGUAGE sql STABLE SECURITY INVOKER PARALLEL SAFE
    AS $$ SELECT nullif(current_setting('app.customer_id', true), '')::uuid $$;

-- The signed-in user's key, "tenant:object". Text compared with text, so an
-- unset or empty value simply matches nothing.
CREATE FUNCTION current_user_key() RETURNS text
    LANGUAGE sql STABLE SECURITY INVOKER PARALLEL SAFE
    AS $$ SELECT current_setting('app.user_key', true) $$;

-- Nobody but the owner gets anything by default.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;

-- Migration bookkeeping: the owner only.
ALTER TABLE schema_migrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE schema_migrations FORCE ROW LEVEL SECURITY;
CREATE POLICY schema_migrations_owner_only ON schema_migrations TO portal_owner USING (true) WITH CHECK (true);

-- ---------------------------------------------------------------------------
-- Customer tables: portal_app sees only the current customer's rows; portal_ops
-- (staff pages, sync, reset) sees all. portal_app gets SELECT only.
-- ---------------------------------------------------------------------------

ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE customers FORCE ROW LEVEL SECURITY;
CREATE POLICY customers_customer_isolation ON customers TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY customers_ops_all ON customers TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON customers TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON customers TO portal_ops;

ALTER TABLE account_managers ENABLE ROW LEVEL SECURITY;
ALTER TABLE account_managers FORCE ROW LEVEL SECURITY;
CREATE POLICY account_managers_customer_isolation ON account_managers TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY account_managers_ops_all ON account_managers TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON account_managers TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON account_managers TO portal_ops;

ALTER TABLE people ENABLE ROW LEVEL SECURITY;
ALTER TABLE people FORCE ROW LEVEL SECURITY;
CREATE POLICY people_customer_isolation ON people TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY people_ops_all ON people TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON people TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON people TO portal_ops;

ALTER TABLE products ENABLE ROW LEVEL SECURITY;
ALTER TABLE products FORCE ROW LEVEL SECURITY;
CREATE POLICY products_customer_isolation ON products TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY products_ops_all ON products TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON products TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON products TO portal_ops;

ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE orders FORCE ROW LEVEL SECURITY;
CREATE POLICY orders_customer_isolation ON orders TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY orders_ops_all ON orders TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON orders TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON orders TO portal_ops;

ALTER TABLE order_lines ENABLE ROW LEVEL SECURITY;
ALTER TABLE order_lines FORCE ROW LEVEL SECURITY;
CREATE POLICY order_lines_customer_isolation ON order_lines TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY order_lines_ops_all ON order_lines TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON order_lines TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON order_lines TO portal_ops;

ALTER TABLE programmes ENABLE ROW LEVEL SECURITY;
ALTER TABLE programmes FORCE ROW LEVEL SECURITY;
CREATE POLICY programmes_customer_isolation ON programmes TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY programmes_ops_all ON programmes TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON programmes TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON programmes TO portal_ops;

ALTER TABLE enrolments ENABLE ROW LEVEL SECURITY;
ALTER TABLE enrolments FORCE ROW LEVEL SECURITY;
CREATE POLICY enrolments_customer_isolation ON enrolments TO portal_app
    USING (customer_id = current_customer_id()) WITH CHECK (customer_id = current_customer_id());
CREATE POLICY enrolments_ops_all ON enrolments TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON enrolments TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON enrolments TO portal_ops;

-- ---------------------------------------------------------------------------
-- app_users: portal_app sees and touches only its own row, through app.user_key.
-- It may insert the two key columns and bump last_seen; never the staff flag.
-- ---------------------------------------------------------------------------
ALTER TABLE app_users ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_users FORCE ROW LEVEL SECURITY;
CREATE POLICY app_users_own_row_read ON app_users FOR SELECT TO portal_app
    USING (user_key = current_user_key());
CREATE POLICY app_users_own_row_insert ON app_users FOR INSERT TO portal_app
    WITH CHECK (user_key = current_user_key());
CREATE POLICY app_users_own_row_update ON app_users FOR UPDATE TO portal_app
    USING (user_key = current_user_key()) WITH CHECK (user_key = current_user_key());
CREATE POLICY app_users_ops_all ON app_users TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT, INSERT (tenant_id, object_id), UPDATE (last_seen) ON app_users TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON app_users TO portal_ops;

-- membership: portal_app reads only its own row. Staff assign through portal_ops.
ALTER TABLE membership ENABLE ROW LEVEL SECURITY;
ALTER TABLE membership FORCE ROW LEVEL SECURITY;
CREATE POLICY membership_own_row_read ON membership FOR SELECT TO portal_app
    USING (user_id IN (SELECT user_id FROM app_users WHERE user_key = current_user_key()));
CREATE POLICY membership_ops_all ON membership TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT ON membership TO portal_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON membership TO portal_ops;

-- audit: portal_app may add rows but never read them. Staff read; nobody edits.
ALTER TABLE audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit FORCE ROW LEVEL SECURITY;
CREATE POLICY audit_app_insert_only ON audit FOR INSERT TO portal_app WITH CHECK (true);
CREATE POLICY audit_ops_read ON audit FOR SELECT TO portal_ops USING (true);
CREATE POLICY audit_ops_insert ON audit FOR INSERT TO portal_ops WITH CHECK (true);
GRANT INSERT ON audit TO portal_app;
GRANT SELECT, INSERT ON audit TO portal_ops;

-- sync_status: portal_app may read only the stamp (the snapshot numbers and the
-- time), never the counts or the list of changes, which name other customers'
-- records. Staff read those as portal_ops. Only portal_ops moves the stamp.
ALTER TABLE sync_status ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_status FORCE ROW LEVEL SECURITY;
CREATE POLICY sync_status_app_read ON sync_status FOR SELECT TO portal_app USING (true);
CREATE POLICY sync_status_ops_all ON sync_status TO portal_ops USING (true) WITH CHECK (true);
GRANT SELECT (upstream_snapshot, applied_snapshot, synced_at) ON sync_status TO portal_app;
GRANT SELECT, UPDATE ON sync_status TO portal_ops;
