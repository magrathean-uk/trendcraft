-- What it is for: lets staff mark a signed-in person as a contractor (an outside person given access to chosen customers), a label and nothing more.
-- What uses it: `python -m app.cli migrate`, run as portal_owner; app/db.py reads the mark with the user row, the Admin page and `python -m app.cli mark-contractor` set it.
-- What would break without it: the portal could not tell staff or the person themselves that they are a contractor rather than a member of the customer.

-- Locks first, in a live request's order (app_users, then audit), with the same bounded wait as 0003: on
-- "lock timeout" nothing has changed and the migration can be run again.
SET LOCAL lock_timeout = '5s';
LOCK TABLE app_users, audit IN ACCESS EXCLUSIVE MODE;

-- Every person is a member (the default, and what every existing user becomes) or a contractor. The check keeps
-- any third value out. The mark grants nothing: it appears in no policy, and memberships stay the only source of
-- access to a customer's rows.
ALTER TABLE app_users ADD COLUMN kind text NOT NULL DEFAULT 'member'
    CONSTRAINT app_users_kind_is_member_or_contractor CHECK (kind IN ('member', 'contractor'));

-- No new grant. portal_app reads its own row (table-wide SELECT under the own-row policy), so it can read its own
-- mark; its INSERT and UPDATE grants name columns, and kind is not among them, so it can never set or change the
-- mark, its own or anyone's. Staff set it as portal_ops, which already holds UPDATE on app_users.

-- The audit log learns the mark: one row each time staff set or clear it.
ALTER TABLE audit DROP CONSTRAINT audit_event_check;
ALTER TABLE audit ADD CONSTRAINT audit_event_check CHECK (event IN (
    'refused tenant', 'unassigned visit', 'detail not found', 'staff assign', 'simulate change', 'sync',
    'switch customer', 'contractor mark'));
