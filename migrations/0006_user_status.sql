-- Adds staff-controlled account status.
-- Used by the sign-in gate and staff account management.
-- Without it staff cannot disable access to an account.
SET LOCAL lock_timeout = '5s';
ALTER TABLE app_users ADD COLUMN disabled_at timestamptz;
ALTER TABLE audit DROP CONSTRAINT audit_event_check;
ALTER TABLE audit ADD CONSTRAINT audit_event_check CHECK (event IN (
    'refused tenant', 'unassigned visit', 'detail not found', 'staff assign', 'simulate change', 'sync',
    'switch customer', 'contractor mark', 'account state'));
