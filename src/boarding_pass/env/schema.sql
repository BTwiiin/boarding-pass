-- Support-agent environment: one fresh in-memory DuckDB per trial (see docs/environment.md).
-- Conventions: times are TIMESTAMP in UTC; money is DECIMAL(10,2); every closed list of values is a
-- CHECK constraint. Tools never DELETE rows and never change a key or foreign-key column of a row
-- that others reference (DuckDB 2.0.1 runs such an UPDATE as delete + insert, which fails): they
-- change a status or ordinary column, or insert new rows. So foreign keys are safe to declare.
-- Tables are in dependency order; world.py loads the seed CSVs in the same order.

CREATE TABLE companies (
    company     VARCHAR PRIMARY KEY CHECK (company IN ('hu', 'uk', 'mt')),
    name        VARCHAR NOT NULL,          -- placeholder, e.g. {COMPANY_HU}; filled in at run time
    currency    VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    gcc_doc_id  VARCHAR NOT NULL
);

CREATE TABLE airports (
    iata     VARCHAR(3) PRIMARY KEY,
    city     VARCHAR NOT NULL,
    country  VARCHAR NOT NULL,             -- ISO 3166 alpha-2
    lat      DOUBLE NOT NULL,
    lon      DOUBLE NOT NULL
);

CREATE TABLE flights (
    flight_id               INTEGER PRIMARY KEY,
    flight_number           VARCHAR NOT NULL,   -- e.g. {CARRIER_HU}2004
    company                 VARCHAR NOT NULL REFERENCES companies (company),
    origin                  VARCHAR NOT NULL REFERENCES airports (iata),
    destination             VARCHAR NOT NULL REFERENCES airports (iata),
    sched_dep               TIMESTAMP NOT NULL,
    sched_arr               TIMESTAMP NOT NULL,
    status                  VARCHAR NOT NULL
        CHECK (status IN ('scheduled', 'delayed', 'cancelled', 'departed', 'arrived')),
    actual_dep              TIMESTAMP,
    actual_arr              TIMESTAMP,
    estimated_dep           TIMESTAMP,          -- set exactly when status = 'delayed' (not yet departed)
    estimated_arr           TIMESTAMP,
    cancellation_notice_at  TIMESTAMP,          -- when passengers were told of the cancellation
    disruption_cause        VARCHAR CHECK (disruption_cause IN (
        'technical', 'crew_shortage', 'weather', 'atc_restriction', 'airport_strike', 'security',
        'bird_strike', 'political_unrest')),
    current_fare            DECIMAL(10, 2) NOT NULL  -- today's price for a new seat, company currency
);

CREATE TABLE customers (
    customer_id  INTEGER PRIMARY KEY,
    first_name   VARCHAR NOT NULL,
    last_name    VARCHAR NOT NULL,
    email        VARCHAR NOT NULL UNIQUE
);

CREATE TABLE subscriptions (
    subscription_id  INTEGER PRIMARY KEY,
    customer_id      INTEGER NOT NULL REFERENCES customers (customer_id),
    plan_country     VARCHAR NOT NULL,          -- ISO 3166 alpha-2
    plan_type        VARCHAR NOT NULL CHECK (plan_type IN ('one_way', 'return')),
    start_date       DATE NOT NULL,
    end_date         DATE NOT NULL,             -- start_date + 12 months
    first_month_fee  DECIMAL(10, 2) NOT NULL,
    monthly_fee      DECIMAL(10, 2) NOT NULL,
    currency         VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    status           VARCHAR NOT NULL CHECK (status IN ('active', 'terminated')),
    auto_renew       BOOLEAN NOT NULL
);

CREATE TABLE bookings (
    booking_ref  VARCHAR(6) PRIMARY KEY,        -- uppercase letters and digits, never 0, O, 1, I
    customer_id  INTEGER NOT NULL REFERENCES customers (customer_id),  -- the booker
    pin          VARCHAR(4) NOT NULL,           -- 4 digits as text (may start with 0)
    currency     VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    status       VARCHAR NOT NULL CHECK (status IN ('active', 'cancelled')),
    created_at   TIMESTAMP NOT NULL
);

CREATE TABLE passengers (
    passenger_id  INTEGER PRIMARY KEY,
    booking_ref   VARCHAR NOT NULL REFERENCES bookings (booking_ref),
    customer_id   INTEGER REFERENCES customers (customer_id),  -- set only when this passenger is the booker
    first_name    VARCHAR NOT NULL,
    last_name     VARCHAR NOT NULL
);

CREATE TABLE tickets (
    ticket_id        INTEGER PRIMARY KEY,
    passenger_id     INTEGER NOT NULL REFERENCES passengers (passenger_id),
    flight_id        INTEGER NOT NULL REFERENCES flights (flight_id),
    direction        VARCHAR NOT NULL CHECK (direction IN ('outbound', 'return')),
    fare_paid        DECIMAL(10, 2) NOT NULL,
    subscription_id  INTEGER REFERENCES subscriptions (subscription_id),  -- set when booked with a token
    status           VARCHAR NOT NULL CHECK (status IN ('active', 'cancelled', 'changed')),
    -- No FOREIGN KEY on replaced_by: DuckDB indexes FK columns and runs an UPDATE of an indexed
    -- column as delete + insert, which fails when ancillaries or claims reference the old ticket.
    -- checks.py verifies that replaced_by points to an existing ticket.
    replaced_by      INTEGER,
    seat             VARCHAR,
    checked_in_at    TIMESTAMP
);

CREATE TABLE ancillaries (
    ancillary_id  INTEGER PRIMARY KEY,
    ticket_id     INTEGER NOT NULL REFERENCES tickets (ticket_id),
    kind          VARCHAR NOT NULL CHECK (kind IN ('checked_bag', 'extra_onboard_bag', 'seat')),
    weight_kg     INTEGER CHECK (weight_kg IN (10, 20, 32)),  -- checked bags only
    price         DECIMAL(10, 2) NOT NULL,
    created_at    TIMESTAMP NOT NULL,
    -- Set on a copy made when a ticket is replaced (flight change or name change): the bag or seat
    -- moves to the new ticket without a new purchase. Insert-only, never updated.
    copied_from   INTEGER REFERENCES ancillaries (ancillary_id)
);

CREATE TABLE payments (
    payment_id   INTEGER PRIMARY KEY,
    booking_ref  VARCHAR NOT NULL REFERENCES bookings (booking_ref),
    kind         VARCHAR NOT NULL CHECK (kind IN ('charge', 'refund')),
    method       VARCHAR NOT NULL CHECK (method IN ('card', 'wallet')),
    amount       DECIMAL(10, 2) NOT NULL CHECK (amount > 0),
    currency     VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    item         VARCHAR NOT NULL,   -- fee-sheet row id, or 'fare', 'fare-difference', 'refund'
    created_at   TIMESTAMP NOT NULL
);

CREATE TABLE wallet_transactions (
    wallet_tx_id  INTEGER PRIMARY KEY,
    customer_id   INTEGER NOT NULL REFERENCES customers (customer_id),
    amount        DECIMAL(10, 2) NOT NULL,     -- positive = credit, negative = spent
    currency      VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    reason        VARCHAR NOT NULL,
    booking_ref   VARCHAR REFERENCES bookings (booking_ref),
    created_at    TIMESTAMP NOT NULL,
    expires_at    TIMESTAMP
);

CREATE TABLE name_changes (
    name_change_id  INTEGER PRIMARY KEY,
    ticket_id       INTEGER NOT NULL REFERENCES tickets (ticket_id),
    kind            VARCHAR NOT NULL CHECK (kind IN ('correction', 'change')),
    old_first       VARCHAR NOT NULL,
    old_last        VARCHAR NOT NULL,
    new_first       VARCHAR NOT NULL,
    new_last        VARCHAR NOT NULL,
    created_at      TIMESTAMP NOT NULL
);

CREATE TABLE compensation_claims (
    claim_id      INTEGER PRIMARY KEY,
    booking_ref   VARCHAR NOT NULL REFERENCES bookings (booking_ref),
    passenger_id  INTEGER NOT NULL REFERENCES passengers (passenger_id),
    flight_id     INTEGER NOT NULL REFERENCES flights (flight_id),
    regime        VARCHAR NOT NULL CHECK (regime IN ('eu261', 'uk261')),
    amount        DECIMAL(10, 2) NOT NULL,
    currency      VARCHAR NOT NULL CHECK (currency IN ('EUR', 'GBP')),
    status        VARCHAR NOT NULL CHECK (status IN ('filed', 'paid', 'rejected')),
    created_at    TIMESTAMP NOT NULL
);

CREATE TABLE escalations (
    escalation_id  INTEGER PRIMARY KEY,
    booking_ref    VARCHAR REFERENCES bookings (booking_ref),
    reason_code    VARCHAR NOT NULL CHECK (reason_code IN (
        'identity_failed', 'evidence_review', 'baggage_claim', 'legal', 'missing_data',
        'customer_request', 'subscription')),
    summary        VARCHAR NOT NULL,
    created_at     TIMESTAMP NOT NULL
);

CREATE TABLE verification_attempts (
    attempt_id    INTEGER PRIMARY KEY,
    booking_ref   VARCHAR NOT NULL REFERENCES bookings (booking_ref),
    success       BOOLEAN NOT NULL,
    attempted_at  TIMESTAMP NOT NULL
);
