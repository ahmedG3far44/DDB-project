-- =============================================================================
-- Simple Banking Transfer System — Distributed Schema for CockroachDB v23.1
-- =============================================================================
-- Course:    Distributed Database Systems (Fall 2026)
-- School:    Faculty of Computers and Data Sciences, Alexandria University
--
-- Distributed Design Principles Applied:
--   1. UUID v4 Primary Keys (gen_random_uuid()):
--      Avoids sequential write hotspots (e.g., SERIAL / INT auto-increment)
--      where all inserts land on the tail range of a single Raft leaseholder.
--   2. Hash-Sharded Secondary Indexes (USING HASH WITH (bucket_count = 6)):
--      Spreads monotonically increasing created_at index writes uniformly
--      across all 3 cluster nodes instead of bottlenecking on one range.
--   3. Covering Indexes (STORING (...)):
--      Reduces cross-node distributed KV round-trips by serving common account
--      lookups directly from the secondary index without primary-table joins.
--   4. Exactly-Once Idempotency (transfers.idempotency_key UNIQUE):
--      Client-generated UUIDs allow safe retries after serialization conflicts
--      (SQLSTATE 40001) or ambiguous network/node failures during failover.
--   5. Double-Entry Immutable Ledger (ledger_entries):
--      Every monetary change records balanced DEBIT / CREDIT / OPENING_DEPOSIT
--      rows in the same SERIALIZABLE transaction, enforcing global conservation
--      of funds across distributed nodes.
--   6. Pre-Split UUID Keyspace Ranges (ALTER TABLE ... SPLIT AT / SCATTER):
--      Partitions each table's UUID keyspace into 3 equal shards so Raft
--      leaseholders and replicas utilize all 3 nodes from day one.
-- =============================================================================

-- 1. CUSTOMERS
CREATE TABLE IF NOT EXISTS customers (
    customer_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name   STRING NOT NULL,
    email       STRING NOT NULL UNIQUE,
    phone       STRING,
    kyc_status  STRING NOT NULL DEFAULT 'VERIFIED'
                CHECK (kyc_status IN ('PENDING', 'VERIFIED', 'SUSPENDED')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 2. ACCOUNTS
CREATE TABLE IF NOT EXISTS accounts (
    account_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_id    UUID NOT NULL REFERENCES customers(customer_id) ON DELETE RESTRICT,
    account_number STRING NOT NULL UNIQUE,
    account_type   STRING NOT NULL DEFAULT 'CHECKING'
                   CHECK (account_type IN ('CHECKING', 'SAVINGS')),
    currency       CHAR(3) NOT NULL DEFAULT 'EGP'
                   CHECK (currency IN ('EGP', 'USD', 'EUR')),
    balance        DECIMAL(18, 2) NOT NULL DEFAULT 0.00
                   CHECK (balance >= 0.00),
    status         STRING NOT NULL DEFAULT 'ACTIVE'
                   CHECK (status IN ('ACTIVE', 'FROZEN', 'CLOSED')),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Covering index: serve customer account listings in a single KV lookup
CREATE INDEX IF NOT EXISTS idx_accounts_customer
    ON accounts (customer_id)
    STORING (account_number, account_type, currency, balance, status);

-- 3. TRANSFERS
CREATE TABLE IF NOT EXISTS transfers (
    transfer_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    idempotency_key UUID NOT NULL UNIQUE,
    from_account_id UUID NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    to_account_id   UUID NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    amount          DECIMAL(18, 2) NOT NULL CHECK (amount > 0.00),
    currency        CHAR(3) NOT NULL DEFAULT 'EGP'
                    CHECK (currency IN ('EGP', 'USD', 'EUR')),
    status          STRING NOT NULL DEFAULT 'COMPLETED'
                    CHECK (status IN ('COMPLETED', 'REVERSED')),
    description     STRING NOT NULL DEFAULT '',
    gateway_node_id INT8 NOT NULL DEFAULT crdb_internal.node_id(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_distinct_accounts CHECK (from_account_id <> to_account_id)
);

CREATE INDEX IF NOT EXISTS idx_transfers_from_account
    ON transfers (from_account_id, created_at DESC)
    STORING (to_account_id, amount, currency, status);

CREATE INDEX IF NOT EXISTS idx_transfers_to_account
    ON transfers (to_account_id, created_at DESC)
    STORING (from_account_id, amount, currency, status);

-- Hash-sharded index eliminates write hotspot on monotonic created_at timestamps
CREATE INDEX IF NOT EXISTS idx_transfers_created_at_hash
    ON transfers (created_at DESC)
    USING HASH WITH (bucket_count = 6);

-- 4. LEDGER ENTRIES (Double-Entry Immutable Audit Log)
CREATE TABLE IF NOT EXISTS ledger_entries (
    entry_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transfer_id   UUID REFERENCES transfers(transfer_id) ON DELETE RESTRICT,
    account_id    UUID NOT NULL REFERENCES accounts(account_id) ON DELETE RESTRICT,
    entry_type    STRING NOT NULL
                  CHECK (entry_type IN ('DEBIT', 'CREDIT', 'OPENING_DEPOSIT')),
    amount        DECIMAL(18, 2) NOT NULL CHECK (amount > 0.00),
    balance_after DECIMAL(18, 2) NOT NULL CHECK (balance_after >= 0.00),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_ledger_transfer_ref CHECK (
        (entry_type = 'OPENING_DEPOSIT' AND transfer_id IS NULL) OR
        (entry_type IN ('DEBIT', 'CREDIT') AND transfer_id IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_ledger_account_time
    ON ledger_entries (account_id, created_at DESC)
    STORING (transfer_id, entry_type, amount, balance_after);

CREATE INDEX IF NOT EXISTS idx_ledger_transfer
    ON ledger_entries (transfer_id);

-- Hash-sharded index prevents monotonic timestamp hotspot on ledger appends
CREATE INDEX IF NOT EXISTS idx_ledger_created_at_hash
    ON ledger_entries (created_at DESC)
    USING HASH WITH (bucket_count = 6);

-- =============================================================================
-- Pre-split UUID keyspaces across 3 equal ranges and scatter Raft leaseholders
-- across all 3 cluster nodes (roach1, roach2, roach3).
-- =============================================================================
ALTER TABLE customers SPLIT AT VALUES
    ('55555555-5555-5555-5555-555555555555'),
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');

ALTER TABLE accounts SPLIT AT VALUES
    ('55555555-5555-5555-5555-555555555555'),
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');

ALTER TABLE transfers SPLIT AT VALUES
    ('55555555-5555-5555-5555-555555555555'),
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');

ALTER TABLE ledger_entries SPLIT AT VALUES
    ('55555555-5555-5555-5555-555555555555'),
    ('aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa');

ALTER TABLE customers SCATTER;
ALTER TABLE accounts SCATTER;
ALTER TABLE transfers SCATTER;
ALTER TABLE ledger_entries SCATTER;
