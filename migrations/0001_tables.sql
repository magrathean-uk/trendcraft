-- What it is for: creates every table the portal uses, with keys that keep each customer's rows tied to that customer.
-- What uses it: `python -m app.cli migrate`, run as portal_owner, applies it once and records it in schema_migrations.
-- What would break without it: there would be no tables; nothing else in the portal can run.

-- Migration bookkeeping. The migrate command reads this to skip files already applied.
CREATE TABLE schema_migrations (
    filename   text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- Customer tables. Every row carries customer_id. Child tables point at their
-- parent through (customer_id, parent_id), so a row can never hang off another
-- customer's parent. Unique references are unique within a customer only.
-- ---------------------------------------------------------------------------

CREATE TABLE customers (
    customer_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    reference    text NOT NULL,
    name         text NOT NULL,
    status       text NOT NULL CHECK (status IN ('active', 'dormant')),
    sector       text NOT NULL,
    city         text NOT NULL,
    client_since date NOT NULL,
    UNIQUE (customer_id, reference)
);

CREATE TABLE account_managers (
    manager_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL REFERENCES customers (customer_id),
    full_name   text NOT NULL,
    job_title   text NOT NULL,
    email       text NOT NULL,
    phone       text NOT NULL,
    UNIQUE (customer_id, manager_id)
);

CREATE TABLE people (
    person_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL REFERENCES customers (customer_id),
    reference   text NOT NULL,
    full_name   text NOT NULL,
    email       text NOT NULL,
    job_title   text NOT NULL,
    kind        text NOT NULL CHECK (kind IN ('contact', 'learner')),
    UNIQUE (customer_id, person_id),
    UNIQUE (customer_id, reference)
);

CREATE TABLE products (
    product_id  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL REFERENCES customers (customer_id),
    reference   text NOT NULL,
    name        text NOT NULL,
    format      text NOT NULL,
    price_pence integer NOT NULL CHECK (price_pence >= 0),
    UNIQUE (customer_id, product_id),
    UNIQUE (customer_id, reference)
);

CREATE TABLE orders (
    order_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id uuid NOT NULL REFERENCES customers (customer_id),
    reference   text NOT NULL,
    ordered_on  date NOT NULL,
    status      text NOT NULL CHECK (status IN ('confirmed', 'delivered', 'invoiced', 'paid', 'cancelled')),
    purchase_order text NOT NULL,
    UNIQUE (customer_id, order_id),
    UNIQUE (customer_id, reference)
);

CREATE TABLE order_lines (
    line_id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id      uuid NOT NULL REFERENCES customers (customer_id),
    order_id         uuid NOT NULL,
    product_id       uuid NOT NULL,
    quantity         integer NOT NULL CHECK (quantity > 0),
    unit_price_pence integer NOT NULL CHECK (unit_price_pence >= 0),
    UNIQUE (customer_id, line_id),
    FOREIGN KEY (customer_id, order_id) REFERENCES orders (customer_id, order_id),
    FOREIGN KEY (customer_id, product_id) REFERENCES products (customer_id, product_id)
);

CREATE TABLE programmes (
    programme_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id  uuid NOT NULL REFERENCES customers (customer_id),
    product_id   uuid NOT NULL,
    reference    text NOT NULL,
    name         text NOT NULL,
    starts_on    date NOT NULL,
    ends_on      date NOT NULL,
    UNIQUE (customer_id, programme_id),
    UNIQUE (customer_id, reference),
    FOREIGN KEY (customer_id, product_id) REFERENCES products (customer_id, product_id)
);

CREATE TABLE enrolments (
    enrolment_id   uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id    uuid NOT NULL REFERENCES customers (customer_id),
    programme_id   uuid NOT NULL,
    person_id      uuid NOT NULL,
    status         text NOT NULL CHECK (status IN ('in progress', 'completed', 'withdrawn')),
    attendance_pct integer NOT NULL CHECK (attendance_pct BETWEEN 0 AND 100),
    score          integer CHECK (score BETWEEN 0 AND 100),
    completed_on   date,
    UNIQUE (customer_id, enrolment_id),
    UNIQUE (customer_id, programme_id, person_id),
    FOREIGN KEY (customer_id, programme_id) REFERENCES programmes (customer_id, programme_id),
    FOREIGN KEY (customer_id, person_id) REFERENCES people (customer_id, person_id)
);

-- ---------------------------------------------------------------------------
-- The four tables not keyed on customer. The build check names exactly these.
-- ---------------------------------------------------------------------------

-- A signed-in person is a tenant ID plus an object ID. Nothing else is stored.
CREATE TABLE app_users (
    user_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id  uuid NOT NULL,
    object_id  uuid NOT NULL,
    user_key   text GENERATED ALWAYS AS (tenant_id::text || ':' || object_id::text) STORED,
    first_seen timestamptz NOT NULL DEFAULT now(),
    last_seen  timestamptz NOT NULL DEFAULT now(),
    is_staff   boolean NOT NULL DEFAULT false,
    UNIQUE (tenant_id, object_id)
);

-- One customer per user. The only source of access.
CREATE TABLE membership (
    user_id     uuid PRIMARY KEY REFERENCES app_users (user_id),
    customer_id uuid NOT NULL REFERENCES customers (customer_id),
    assigned_at timestamptz NOT NULL DEFAULT now()
);

-- Append-only log. No names, emails or IP addresses. No foreign keys, so a
-- reset or a deleted membership never removes history.
CREATE TABLE audit (
    audit_id    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    at          timestamptz NOT NULL DEFAULT now(),
    event       text NOT NULL CHECK (event IN ('refused tenant', 'unassigned visit', 'detail not found',
                                               'staff assign', 'simulate change', 'sync')),
    outcome     text NOT NULL,
    tenant_id   uuid,
    object_id   uuid,
    customer_id uuid,
    route       text NOT NULL,
    target_id   text CHECK (length(target_id) <= 200)
);
CREATE INDEX audit_at ON audit (at DESC);

-- One row: which upstream snapshot is current, which was last applied, and when.
CREATE TABLE sync_status (
    singleton         boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    upstream_snapshot integer NOT NULL DEFAULT 1,
    applied_snapshot  integer,
    synced_at         timestamptz,
    counts            jsonb NOT NULL DEFAULT '{}',
    diff              jsonb NOT NULL DEFAULT '[]'
);
INSERT INTO sync_status DEFAULT VALUES;
