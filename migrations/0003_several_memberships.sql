-- What it is for: lets one person hold memberships of several customers and keeps, on their own user row, which one they are working in.
-- What uses it: `python -m app.cli migrate`, run as portal_owner; app/db.py reads the choice on every request and stores it on a switch.
-- What would break without it: a person could belong to one customer only, and the organisation switcher would have nowhere safe to keep its choice.

-- Locks first, in the order a live request takes them: its own app_users row (the
-- upsert that starts every request), then membership, then audit (written last,
-- in its own transaction or at the end of a staff change). Taking all three up
-- front means this never holds membership while waiting for app_users, which a
-- request reading its membership would deadlock against. The wait is bounded: if
-- a transaction holds one of them for more than five seconds the migration fails
-- with "lock timeout", changes nothing and can simply be run again.
SET LOCAL lock_timeout = '5s';
LOCK TABLE app_users, membership, audit IN ACCESS EXCLUSIVE MODE;

-- Several memberships per person: one row per (user, customer). The rows already
-- there (one per user) are kept as they are; only the key widens.
ALTER TABLE membership DROP CONSTRAINT membership_pkey;
ALTER TABLE membership ADD CONSTRAINT membership_pkey PRIMARY KEY (user_id, customer_id);

-- The customer a person is working in, stored on their own user row. The
-- foreign key pairs it with the same user's membership, so the database itself
-- refuses a choice the person holds no membership for. When staff remove that
-- membership the choice is cleared (only that column), and the next request
-- falls back to the person's earliest remaining membership, or to none.
-- NULL means "no choice made": existing users start there and land, as before,
-- in their one membership (the earliest, being the only one).
ALTER TABLE app_users ADD COLUMN chosen_customer_id uuid;
ALTER TABLE app_users ADD CONSTRAINT app_users_chosen_customer_is_a_membership
    FOREIGN KEY (user_id, chosen_customer_id) REFERENCES membership (user_id, customer_id)
    ON DELETE SET NULL (chosen_customer_id);

-- portal_app may change its own choice and nothing else new. The existing
-- policy app_users_own_row_update already limits it to its own row; the foreign
-- key limits the value to one of its own memberships.
GRANT UPDATE (chosen_customer_id) ON app_users TO portal_app;

-- The audit log learns the switch. Removals already have their own outcome.
ALTER TABLE audit DROP CONSTRAINT audit_event_check;
ALTER TABLE audit ADD CONSTRAINT audit_event_check CHECK (event IN (
    'refused tenant', 'unassigned visit', 'detail not found', 'staff assign', 'simulate change', 'sync',
    'switch customer'));
