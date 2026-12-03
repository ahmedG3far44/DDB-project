# Simple Banking Transfer System — Distributed CockroachDB Project

**Course:** Distributed Database Systems (Fall 2026)  
**Institution:** Faculty of Computers and Data Sciences, Alexandria University  
**Professor:** Dr. Hatem  
**Teaching Assistants:** Eng. Zeina Sherif, Eng. Aly Sewelam  
**Topic:** 1. Simple Banking Transfer System  

A fault-tolerant, **SERIALIZABLE ACID** banking transfer REST API built on a **3-node CockroachDB v23.1.28** distributed cluster behind **HAProxy 3.4**, implementing automatic serialization retry (`SQLSTATE 40001`), exactly-once idempotent transfers, automatic connection failover, double-entry ledger auditing, and empirically verified stress tests.

---

## System Architecture

![System Architecture](docs/architecture.png)

---

## Distributed Database Schema & ERD

![Entity-Relationship Diagram](docs/erd.png)

### Distributed Design Highlights (`db/schema.sql`)
1. **UUID v4 Primary Keys (`gen_random_uuid()`):** Eliminates sequential `SERIAL` write hotspots across CockroachDB's range-partitioned KV layer.
2. **Pre-Split & Scattered UUID Ranges (`ALTER TABLE ... SPLIT AT VALUES` + `SCATTER`):** Partitions each table's UUID keyspace into 3 equal shards (`0000..5555`, `5555..aaaa`, `aaaa..ffff`) so Raft leaseholders and replicas utilize all 3 nodes immediately.
3. **Hash-Sharded Secondary Indexes (`USING HASH WITH (bucket_count = 6)`):** Prevents monotonic timestamp hotspots on `transfers(created_at DESC)` and `ledger_entries(created_at DESC)`.
4. **Covering Indexes (`STORING (...)`):** Serves customer account lookups and ledger histories without extra cross-node distributed KV round-trips.
5. **Double-Entry Immutable Ledger + Exact Fixed-Point Money (`DECIMAL(18,2)`):** Every transfer atomically writes paired `DEBIT` + `CREDIT` entries with `CHECK (balance >= 0.00)` and `CHECK (from_account_id <> to_account_id)`.
6. **Exactly-Once Idempotency (`transfers.idempotency_key UNIQUE`):** Client-generated UUIDs guarantee retries after ambiguous node crashes or `40001` conflicts never double-debit.

---

## Resilience Mechanisms (`app/db.py` & `app/api.py`)

| Failure Mode | Protection Mechanism |
|---|---|
| **Serialization Conflict (`SQLSTATE 40001`)** | Canonical sorted UUID locking (`ORDER BY account_id ASC FOR UPDATE`) eliminates AB/BA deadlocks; `run_transaction_with_meta()` catches `psycopg.errors.SerializationFailure` and retries with exponential backoff + full jitter. |
| **Ambiguous Commit / Duplicate Retry** | Transactional `idempotency_key` lookup + payload parity verification (HTTP `409` on mismatch) + `ON CONFLICT (idempotency_key) DO NOTHING` guard returns HTTP `200` (`idempotent_replay: true`) without re-debiting. |
| **CockroachDB Node Crash / Disconnect** | HAProxy 3.4 TCP `balance roundrobin` with HTTP readiness probes (`GET /health?ready=1`, `inter 2s fall 2 rise 2`), `psycopg_pool.ConnectionPool(check=ConnectionPool.check_connection)`, explicit broken-socket eviction, and transparent `OperationalError` retry. |

---

## Quick Start

### Option A — Docker Compose (Recommended)
```bash
# 1. Start the 3-node CockroachDB v23.1.28 cluster + HAProxy 3.4
docker compose up -d

# 2. Apply distributed schema and idempotent seed data
docker compose exec -T roach1 ./cockroach sql --insecure < db/schema.sql
docker compose exec -T roach1 ./cockroach sql --insecure < db/seed.sql

# 3. Install Python dependencies and start the FastAPI server
pip install -r app/requirements.txt
uvicorn app.api:app --host 127.0.0.1 --port 8000
```

### Option B — Native Windows (Without Docker)
If Docker Desktop is unavailable, a native 3-node CockroachDB v23.1.28 supervisor + HAProxy-compatible round-robin TCP load balancer is included in `scripts/`:
```powershell
# Terminal 1: Start 3 local CockroachDB v23.1.28 nodes + TCP load balancer (:26257 / :8404)
python scripts/local_cluster.py serve

# Terminal 2: Apply schema/seed and start the FastAPI server
python scripts/local_cluster.py init-schema
uvicorn app.api:app --host 127.0.0.1 --port 8000
```

### Default Ports & URLs
- **Balanced SQL Endpoint (HAProxy):** `postgresql://root@localhost:26257/defaultdb?sslmode=disable`
- **HAProxy Stats Dashboard:** `http://localhost:8404`
- **CockroachDB Admin UIs:** `http://localhost:8080` (`roach1`), `:8081` (`roach2`), `:8082` (`roach3`)
- **Banking REST API & Interactive Swagger Docs:** `http://127.0.0.1:8000/docs`

---

## REST API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Check live DB connectivity & gateway node ID |
| `GET` | `/cluster/status` | Live `gossip_nodes`, Raft range leaseholders, per-node transfer counts, retry metrics |
| `POST` | `/customers` | Idempotent customer creation (`customer_id` UUID) |
| `GET` | `/customers`, `/customers/{id}` | List / retrieve customer and owned accounts |
| `POST` | `/accounts` | Idempotent account creation + atomic `OPENING_DEPOSIT` ledger entry |
| `GET` | `/accounts`, `/accounts/{id}` | List / retrieve account and balance |
| `GET` | `/accounts/{id}/ledger` | Retrieve immutable double-entry ledger entries |
| `POST` | `/transfers` | **Core Idempotent Transfer** (`Idempotency-Key` header/body, sorted locks, double-entry) |
| `GET` | `/transfers`, `/transfers/{id}` | List / retrieve transfer & paired ledger rows |
| `GET` | `/audit/verify` | Verify all 5 global ACID financial invariants |

---

## Tests & Stress Test Results

```bash
# Automated end-to-end integration tests (5/5 passing)
python -m pytest -v tests/test_banking_api.py

# Stress Test 1: Live node failure & automatic failover (--mode docker or local)
python loadtest/stress_test_failover.py --api http://127.0.0.1:8000 --mode docker

# Stress Test 2: Simultaneous bulk inserts, hot-account contention & idempotency storm
python loadtest/stress_test_concurrent.py --api http://127.0.0.1:8000

# Regenerate charts, diagrams, and PDF report
python loadtest/generate_charts.py
python docs/generate_diagrams.py
python docs/generate_report.py
```

### Empirical Summary (Full Analysis in [`docs/DDB_Project_Report.pdf`](docs/DDB_Project_Report.pdf))

| Stress Test | Workload | Result | ACID Invariants |
|---|---|---|---|
| **Stress Test 1 (Node Failover)** | 6 concurrent workers across 3 phases; `roach2` (holding `accounts` leaseholders) abruptly killed mid-run and revived | **1,934 / 1,934 (100.0%)** committed, 2 DB failover retries + 14 `40001` retries auto-resolved, **0 client errors** | **5 / 5 PASS** (Money supply exact: `307,400.00 -> 307,400.00 EGP`) |
| **Stress Test 2A (Simultaneous Inserts)** | 16 synchronized threads inserting 160 customers, 160 funded accounts, and 320 transfers (1,440 row writes) | **640 / 640 (100.0%)**, `293.04 tx/s` entities, `135.19 tx/s` transfers; Balanced across all 3 nodes (`N1: 28.9%`, `N2: 35.3%`, `N3: 35.8%`) | **5 / 5 PASS** |
| **Stress Test 2B (Hot Contention)** | 16 synchronized threads firing 160 bidirectional transfers on 2 shared accounts (`Hot-A <-> Hot-B`) | **160 / 160 (100.0%)**, **10 `40001` retries** resolved across 7 txs, **0 deadlocks** | **Exact conservation** (`100,000.00 + 100,000.00 EGP`) |
| **Stress Test 2C (Idempotency Storm)** | 10 unique `Idempotency-Key`s × 8 simultaneous threads each (80 concurrent requests) | **10 HTTP `201`** + **70 HTTP `200` replays**, **0 errors** | **Exact single debit** (`1,000.00 EGP` total) |

---

## Deliverables Included
- **Application Source Code:** `app/api.py`, `app/db.py`, `app/requirements.txt`, `docker-compose.yml`, `haproxy/haproxy.cfg`
- **Database Schema & Seed:** `db/schema.sql`, `db/seed.sql`
- **ERD Diagram:** `docs/erd.png`, `docs/erd.svg`, `docs/erd.mmd`
- **PDF Report:** `docs/DDB_Project_Report.pdf`
