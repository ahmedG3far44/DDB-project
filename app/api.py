"""
FastAPI REST API for the Simple Banking Transfer System.

Backed by a multi-node CockroachDB v23.1 cluster behind HAProxy.
Implements:
  - Distributed-friendly UUID primary keys & double-entry ledger accounting
  - Exactly-once idempotent transfers via client-generated Idempotency-Key (UUID)
  - Deadlock-free deterministic account locking (ORDER BY account_id ASC FOR UPDATE)
  - Automatic retry on SQLSTATE 40001 serialization failures & node failover
  - Live cluster topology, range distribution, and mathematical invariant auditing
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Response, status
from psycopg import errors
from pydantic import BaseModel, Field, field_validator

from app.db import close_pool, metrics, open_pool, run_transaction_with_meta


# ---------------------------------------------------------------------------
# Pydantic Request / Response Models
# ---------------------------------------------------------------------------

class CustomerCreate(BaseModel):
    customer_id: Optional[UUID] = Field(
        default=None,
        description="Optional client-generated UUID for idempotent creation.",
    )
    full_name: str = Field(..., min_length=2, max_length=120)
    email: str = Field(..., min_length=5, max_length=160)
    phone: Optional[str] = Field(default=None, max_length=40)


class AccountCreate(BaseModel):
    account_id: Optional[UUID] = Field(
        default=None,
        description="Optional client-generated UUID for idempotent creation.",
    )
    customer_id: UUID
    account_number: str = Field(..., min_length=4, max_length=40)
    account_type: str = Field(default="CHECKING", pattern="^(CHECKING|SAVINGS)$")
    currency: str = Field(default="EGP", pattern="^(EGP|USD|EUR)$")
    initial_deposit: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))

    @field_validator("initial_deposit")
    @classmethod
    def quantize_deposit(cls, v: Decimal) -> Decimal:
        return v.quantize(Decimal("0.01"))


class TransferCreate(BaseModel):
    idempotency_key: Optional[UUID] = Field(
        default=None,
        description="Client-generated UUID guaranteeing exactly-once transfer execution.",
    )
    from_account_id: UUID
    to_account_id: UUID
    amount: Decimal = Field(..., gt=Decimal("0.00"))
    currency: Optional[str] = Field(default=None, pattern="^(EGP|USD|EUR)$")
    description: str = Field(default="", max_length=255)

    @field_validator("amount")
    @classmethod
    def quantize_amount(cls, v: Decimal) -> Decimal:
        q = v.quantize(Decimal("0.01"))
        if q <= Decimal("0.00"):
            raise ValueError("amount must be strictly positive")
        return q


# ---------------------------------------------------------------------------
# FastAPI Lifespan & App Initialization
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_: FastAPI):
    open_pool()
    try:
        yield
    finally:
        close_pool()


app = FastAPI(
    title="Simple Banking Transfer System — CockroachDB Distributed API",
    description=(
        "Fault-tolerant, ACID SERIALIZABLE banking transfer API powered by a "
        "3-node CockroachDB v23.1 cluster with HAProxy failover, automatic "
        "serialization retry, and idempotent transfer execution."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


def _serialize_row(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, UUID):
            out[k] = str(v)
        elif isinstance(v, Decimal):
            out[k] = f"{v:.2f}"
        elif hasattr(v, "isoformat"):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


# ---------------------------------------------------------------------------
# Health & Cluster Telemetry Endpoints
# ---------------------------------------------------------------------------

@app.get("/health", tags=["Cluster"])
def health_check():
    """Verify live SQL connectivity and identify the CockroachDB gateway node."""
    def _check(conn):
        return conn.execute(
            "SELECT crdb_internal.node_id() AS gateway_node_id, version() AS version, now() AS server_time"
        ).fetchone()

    row, meta = run_transaction_with_meta(_check)
    return {
        "status": "ok",
        "cluster": _serialize_row(row),
        "tx_meta": meta,
    }


@app.get("/cluster/status", tags=["Cluster"])
def cluster_status():
    """Return live cluster node liveness, Raft range distribution, and traffic breakdown."""
    def _inspect(conn):
        gateway = conn.execute(
            "SELECT crdb_internal.node_id() AS gateway_node_id"
        ).fetchone()["gateway_node_id"]

        nodes = conn.execute(
            """
            SELECT node_id, address, sql_address, is_live, started_at
            FROM crdb_internal.gossip_nodes
            ORDER BY node_id
            """
        ).fetchall()

        tx_by_node = conn.execute(
            """
            SELECT gateway_node_id, COUNT(*)::INT8 AS transfer_count
            FROM transfers
            GROUP BY gateway_node_id
            ORDER BY gateway_node_id
            """
        ).fetchall()

        ranges = conn.execute(
            """
            SELECT table_name, lease_holder, COUNT(*)::INT8 AS range_count
            FROM crdb_internal.ranges
            WHERE database_name = current_database()
              AND table_name IN ('customers', 'accounts', 'transfers', 'ledger_entries')
            GROUP BY table_name, lease_holder
            ORDER BY table_name, lease_holder
            """
        ).fetchall()

        return {
            "gateway_node_id": gateway,
            "nodes": [_serialize_row(n) for n in nodes],
            "transfers_by_gateway_node": [_serialize_row(r) for r in tx_by_node],
            "range_leaseholders": [_serialize_row(r) for r in ranges],
        }

    data, meta = run_transaction_with_meta(_inspect)
    data["app_tx_metrics"] = metrics.snapshot()
    data["tx_meta"] = meta
    return data


@app.post("/cluster/metrics/reset", tags=["Cluster"])
def reset_metrics():
    """Reset in-memory application retry/failover counters (useful before a stress test)."""
    metrics.reset()
    return {"status": "reset", "app_tx_metrics": metrics.snapshot()}


# ---------------------------------------------------------------------------
# Customers Endpoints
# ---------------------------------------------------------------------------

@app.post("/customers", status_code=status.HTTP_201_CREATED, tags=["Customers"])
def create_customer(payload: CustomerCreate, response: Response):
    """Idempotently create a bank customer using client- or server-generated UUID."""
    cid = payload.customer_id or uuid4()

    def _create(conn):
        inserted = conn.execute(
            """
            INSERT INTO customers (customer_id, full_name, email, phone)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (customer_id) DO NOTHING
            RETURNING customer_id, full_name, email, phone, kyc_status, created_at,
                      crdb_internal.node_id() AS gateway_node_id
            """,
            (cid, payload.full_name, payload.email, payload.phone),
        ).fetchone()
        if inserted is not None:
            return inserted, False

        existing = conn.execute(
            """
            SELECT customer_id, full_name, email, phone, kyc_status, created_at,
                   crdb_internal.node_id() AS gateway_node_id
            FROM customers
            WHERE customer_id = %s
            """,
            (cid,),
        ).fetchone()
        return existing, True

    try:
        (row, replay), meta = run_transaction_with_meta(_create)
    except errors.UniqueViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Customer with email '{payload.email}' already exists.",
        ) from exc

    if replay:
        response.status_code = status.HTTP_200_OK
    return {
        "customer": _serialize_row(row),
        "idempotent_replay": replay,
        "tx_meta": meta,
    }


@app.get("/customers", tags=["Customers"])
def list_customers(limit: int = Query(default=50, ge=1, le=500)):
    def _list(conn):
        return conn.execute(
            """
            SELECT customer_id, full_name, email, phone, kyc_status, created_at
            FROM customers
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    rows, meta = run_transaction_with_meta(_list)
    return {"customers": [_serialize_row(r) for r in rows], "count": len(rows), "tx_meta": meta}


@app.get("/customers/{customer_id}", tags=["Customers"])
def get_customer(customer_id: UUID):
    def _get(conn):
        customer = conn.execute(
            "SELECT customer_id, full_name, email, phone, kyc_status, created_at FROM customers WHERE customer_id = %s",
            (customer_id,),
        ).fetchone()
        if customer is None:
            return None
        accounts = conn.execute(
            """
            SELECT account_id, account_number, account_type, currency, balance, status
            FROM accounts
            WHERE customer_id = %s
            ORDER BY account_number
            """,
            (customer_id,),
        ).fetchall()
        return customer, accounts

    res, meta = run_transaction_with_meta(_get)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Customer not found.")
    customer, accounts = res
    return {
        "customer": _serialize_row(customer),
        "accounts": [_serialize_row(a) for a in accounts],
        "tx_meta": meta,
    }


# ---------------------------------------------------------------------------
# Accounts Endpoints
# ---------------------------------------------------------------------------

@app.post("/accounts", status_code=status.HTTP_201_CREATED, tags=["Accounts"])
def create_account(payload: AccountCreate, response: Response):
    """
    Idempotently open a bank account.
    If initial_deposit > 0, atomically writes an OPENING_DEPOSIT ledger entry
    in the same SERIALIZABLE transaction.
    """
    aid = payload.account_id or uuid4()

    def _create(conn):
        inserted = conn.execute(
            """
            INSERT INTO accounts (account_id, customer_id, account_number, account_type, currency, balance)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (account_id) DO NOTHING
            RETURNING account_id, customer_id, account_number, account_type, currency, balance, status,
                      created_at, updated_at, crdb_internal.node_id() AS gateway_node_id
            """,
            (
                aid,
                payload.customer_id,
                payload.account_number,
                payload.account_type,
                payload.currency,
                payload.initial_deposit,
            ),
        ).fetchone()

        if inserted is None:
            existing = conn.execute(
                """
                SELECT account_id, customer_id, account_number, account_type, currency, balance, status,
                       created_at, updated_at, crdb_internal.node_id() AS gateway_node_id
                FROM accounts
                WHERE account_id = %s
                """,
                (aid,),
            ).fetchone()
            return existing, True

        if payload.initial_deposit > Decimal("0.00"):
            conn.execute(
                """
                INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount, balance_after)
                VALUES (NULL, %s, 'OPENING_DEPOSIT', %s, %s)
                """,
                (aid, payload.initial_deposit, payload.initial_deposit),
            )
        return inserted, False

    try:
        (row, replay), meta = run_transaction_with_meta(_create)
    except errors.ForeignKeyViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Customer '{payload.customer_id}' does not exist.",
        ) from exc
    except errors.UniqueViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Account number '{payload.account_number}' already exists.",
        ) from exc

    if replay:
        response.status_code = status.HTTP_200_OK
    return {
        "account": _serialize_row(row),
        "idempotent_replay": replay,
        "tx_meta": meta,
    }


@app.get("/accounts", tags=["Accounts"])
def list_accounts(limit: int = Query(default=100, ge=1, le=1000)):
    def _list(conn):
        return conn.execute(
            """
            SELECT account_id, customer_id, account_number, account_type, currency, balance, status, updated_at
            FROM accounts
            ORDER BY account_number
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    rows, meta = run_transaction_with_meta(_list)
    return {"accounts": [_serialize_row(r) for r in rows], "count": len(rows), "tx_meta": meta}


@app.get("/accounts/{account_id}", tags=["Accounts"])
def get_account(account_id: UUID):
    def _get(conn):
        return conn.execute(
            """
            SELECT account_id, customer_id, account_number, account_type, currency, balance, status,
                   created_at, updated_at
            FROM accounts
            WHERE account_id = %s
            """,
            (account_id,),
        ).fetchone()

    row, meta = run_transaction_with_meta(_get)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")
    return {"account": _serialize_row(row), "tx_meta": meta}


@app.get("/accounts/{account_id}/ledger", tags=["Ledger"])
def get_account_ledger(account_id: UUID, limit: int = Query(default=50, ge=1, le=500)):
    def _get(conn):
        exists = conn.execute(
            "SELECT account_id, balance, currency FROM accounts WHERE account_id = %s",
            (account_id,),
        ).fetchone()
        if exists is None:
            return None
        entries = conn.execute(
            """
            SELECT entry_id, transfer_id, account_id, entry_type, amount, balance_after, created_at
            FROM ledger_entries
            WHERE account_id = %s
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (account_id, limit),
        ).fetchall()
        return exists, entries

    res, meta = run_transaction_with_meta(_get)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")
    acc, entries = res
    return {
        "account": _serialize_row(acc),
        "ledger_entries": [_serialize_row(e) for e in entries],
        "count": len(entries),
        "tx_meta": meta,
    }


# ---------------------------------------------------------------------------
# Core Banking Transfer Endpoint (Idempotent + Serializable + Failover-Safe)
# ---------------------------------------------------------------------------

class DomainError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@app.post("/transfers", status_code=status.HTTP_201_CREATED, tags=["Transfers"])
def create_transfer(
    payload: TransferCreate,
    response: Response,
    idempotency_key_header: Optional[UUID] = Header(default=None, alias="Idempotency-Key"),
):
    """
    Atomically transfer funds between two accounts under CockroachDB SERIALIZABLE isolation.

    Guarantees:
      1. Exactly-once execution via `idempotency_key` (header or body).
         Retries after ambiguous node crashes or serialization conflicts NEVER double-debit.
      2. Deadlock-free locking via canonical UUID sort order (`ORDER BY account_id ASC FOR UPDATE`).
      3. Strict double-entry ledger recording (`DEBIT` + `CREDIT` in the same transaction).
      4. Automatic retry on SQLSTATE 40001 and dropped node connections via `run_transaction_with_meta`.
    """
    if payload.from_account_id == payload.to_account_id:
        raise HTTPException(
            status_code=422,
            detail="Cannot transfer to the same account.",
        )

    idem_key = payload.idempotency_key or idempotency_key_header or uuid4()
    if (
        payload.idempotency_key is not None
        and idempotency_key_header is not None
        and payload.idempotency_key != idempotency_key_header
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Idempotency-Key header does not match body idempotency_key.",
        )

    def _execute_transfer(conn):
        # 1. Check idempotency key FIRST inside the SERIALIZABLE transaction.
        existing = conn.execute(
            """
            SELECT transfer_id, idempotency_key, from_account_id, to_account_id,
                   amount, currency, status, description, gateway_node_id, created_at
            FROM transfers
            WHERE idempotency_key = %s
            """,
            (idem_key,),
        ).fetchone()

        if existing is not None:
            if (
                existing["from_account_id"] != payload.from_account_id
                or existing["to_account_id"] != payload.to_account_id
                or Decimal(existing["amount"]) != payload.amount
            ):
                raise DomainError(
                    status.HTTP_409_CONFLICT,
                    "Idempotency key was already used with different transfer parameters.",
                )
            return existing, None, True

        # 2. Lock BOTH accounts in canonical ascending UUID order to prevent AB/BA deadlocks.
        first_id, second_id = sorted([payload.from_account_id, payload.to_account_id])
        locked = conn.execute(
            """
            SELECT account_id, balance, currency, status
            FROM accounts
            WHERE account_id IN (%s, %s)
            ORDER BY account_id ASC
            FOR UPDATE
            """,
            (first_id, second_id),
        ).fetchall()

        by_id = {row["account_id"]: row for row in locked}
        src = by_id.get(payload.from_account_id)
        dst = by_id.get(payload.to_account_id)

        if src is None:
            raise DomainError(status.HTTP_404_NOT_FOUND, "Source account not found.")
        if dst is None:
            raise DomainError(status.HTTP_404_NOT_FOUND, "Destination account not found.")
        if src["status"] != "ACTIVE":
            raise DomainError(422, f"Source account is {src['status']}.")
        if dst["status"] != "ACTIVE":
            raise DomainError(422, f"Destination account is {dst['status']}.")
        if src["currency"] != dst["currency"]:
            raise DomainError(
                422,
                f"Currency mismatch: source is {src['currency']}, destination is {dst['currency']}.",
            )
        if payload.currency and payload.currency != src["currency"]:
            raise DomainError(
                422,
                f"Requested currency {payload.currency} does not match account currency {src['currency']}.",
            )
        if Decimal(src["balance"]) < payload.amount:
            raise DomainError(
                422,
                f"Insufficient funds: available {src['balance']} {src['currency']}, requested {payload.amount}.",
            )

        # 3. Insert transfer record with ON CONFLICT (idempotency_key) DO NOTHING guard.
        transfer_row = conn.execute(
            """
            INSERT INTO transfers (
                idempotency_key, from_account_id, to_account_id, amount, currency, description
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING transfer_id, idempotency_key, from_account_id, to_account_id,
                      amount, currency, status, description, gateway_node_id, created_at
            """,
            (
                idem_key,
                payload.from_account_id,
                payload.to_account_id,
                payload.amount,
                src["currency"],
                payload.description,
            ),
        ).fetchone()

        if transfer_row is None:
            # Concurrent duplicate raced past step 1: fetch committed transfer without mutating balances.
            existing = conn.execute(
                """
                SELECT transfer_id, idempotency_key, from_account_id, to_account_id,
                       amount, currency, status, description, gateway_node_id, created_at
                FROM transfers
                WHERE idempotency_key = %s
                """,
                (idem_key,),
            ).fetchone()
            return existing, None, True

        # 4. Update balances atomically.
        new_src_balance = conn.execute(
            """
            UPDATE accounts
            SET balance = balance - %s, updated_at = now()
            WHERE account_id = %s
            RETURNING balance
            """,
            (payload.amount, payload.from_account_id),
        ).fetchone()["balance"]

        new_dst_balance = conn.execute(
            """
            UPDATE accounts
            SET balance = balance + %s, updated_at = now()
            WHERE account_id = %s
            RETURNING balance
            """,
            (payload.amount, payload.to_account_id),
        ).fetchone()["balance"]

        # 5. Append balanced DEBIT & CREDIT ledger entries.
        conn.execute(
            """
            INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount, balance_after)
            VALUES
                (%s, %s, 'DEBIT',  %s, %s),
                (%s, %s, 'CREDIT', %s, %s)
            """,
            (
                transfer_row["transfer_id"],
                payload.from_account_id,
                payload.amount,
                new_src_balance,
                transfer_row["transfer_id"],
                payload.to_account_id,
                payload.amount,
                new_dst_balance,
            ),
        )

        balances = {
            "from_account_balance": f"{new_src_balance:.2f}",
            "to_account_balance": f"{new_dst_balance:.2f}",
        }
        return transfer_row, balances, False

    try:
        (transfer_row, balances, replay), meta = run_transaction_with_meta(_execute_transfer)
    except DomainError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    if replay:
        response.status_code = status.HTTP_200_OK

    return {
        "transfer": _serialize_row(transfer_row),
        "updated_balances": balances,
        "idempotent_replay": replay,
        "tx_meta": meta,
    }


@app.get("/transfers", tags=["Transfers"])
def list_transfers(limit: int = Query(default=50, ge=1, le=500)):
    def _list(conn):
        return conn.execute(
            """
            SELECT transfer_id, idempotency_key, from_account_id, to_account_id,
                   amount, currency, status, description, gateway_node_id, created_at
            FROM transfers
            ORDER BY created_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    rows, meta = run_transaction_with_meta(_list)
    return {"transfers": [_serialize_row(r) for r in rows], "count": len(rows), "tx_meta": meta}


@app.get("/transfers/{transfer_id}", tags=["Transfers"])
def get_transfer(transfer_id: UUID):
    def _get(conn):
        t = conn.execute(
            """
            SELECT transfer_id, idempotency_key, from_account_id, to_account_id,
                   amount, currency, status, description, gateway_node_id, created_at
            FROM transfers
            WHERE transfer_id = %s
            """,
            (transfer_id,),
        ).fetchone()
        if t is None:
            return None
        entries = conn.execute(
            """
            SELECT entry_id, account_id, entry_type, amount, balance_after, created_at
            FROM ledger_entries
            WHERE transfer_id = %s
            ORDER BY entry_type
            """,
            (transfer_id,),
        ).fetchall()
        return t, entries

    res, meta = run_transaction_with_meta(_get)
    if res is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Transfer not found.")
    t, entries = res
    return {
        "transfer": _serialize_row(t),
        "ledger_entries": [_serialize_row(e) for e in entries],
        "tx_meta": meta,
    }


# ---------------------------------------------------------------------------
# Financial Invariant Verification Endpoint
# ---------------------------------------------------------------------------

@app.get("/audit/verify", tags=["Audit"])
def verify_invariants():
    """
    Verify all 5 global ACID financial invariants across the distributed cluster:
      1. Conservation of Money: SUM(accounts.balance) == SUM(OPENING_DEPOSIT)
      2. Double-Entry Balance: SUM(DEBIT) == SUM(CREDIT) == SUM(transfers.amount)
      3. Per-Account Reconciliation: every account's balance matches its ledger history
      4. Zero Overdrafts: no account has a negative balance
      5. Exact Idempotency: zero duplicate idempotency keys & 2 ledger entries per transfer
    """
    def _audit(conn):
        totals = conn.execute(
            """
            SELECT
                (SELECT COALESCE(SUM(balance), 0.00) FROM accounts) AS total_account_balance,
                (SELECT COUNT(*)::INT8 FROM accounts WHERE balance < 0) AS negative_accounts,
                (SELECT COUNT(*)::INT8 FROM customers) AS total_customers,
                (SELECT COUNT(*)::INT8 FROM accounts) AS total_accounts,
                (SELECT COUNT(*)::INT8 FROM transfers) AS total_transfers,
                (SELECT COUNT(DISTINCT idempotency_key)::INT8 FROM transfers) AS distinct_idempotency_keys,
                (SELECT COALESCE(SUM(amount), 0.00) FROM transfers) AS total_transfer_volume,
                (SELECT COALESCE(SUM(amount), 0.00) FROM ledger_entries WHERE entry_type = 'OPENING_DEPOSIT') AS total_opening_deposits,
                (SELECT COALESCE(SUM(amount), 0.00) FROM ledger_entries WHERE entry_type = 'DEBIT') AS total_debits,
                (SELECT COALESCE(SUM(amount), 0.00) FROM ledger_entries WHERE entry_type = 'CREDIT') AS total_credits,
                (SELECT COUNT(*)::INT8 FROM ledger_entries WHERE transfer_id IS NOT NULL) AS transfer_ledger_entries
            """
        ).fetchone()

        unreconciled = conn.execute(
            """
            WITH ledger_net AS (
                SELECT
                    account_id,
                    COALESCE(SUM(CASE WHEN entry_type IN ('OPENING_DEPOSIT', 'CREDIT') THEN amount ELSE -amount END), 0.00) AS computed_balance
                FROM ledger_entries
                GROUP BY account_id
            )
            SELECT COUNT(*)::INT8 AS mismatches
            FROM accounts a
            LEFT JOIN ledger_net l ON a.account_id = l.account_id
            WHERE a.balance <> COALESCE(l.computed_balance, 0.00)
            """
        ).fetchone()["mismatches"]

        return totals, unreconciled

    (t, unreconciled), meta = run_transaction_with_meta(_audit)

    checks = {
        "conservation_of_money": Decimal(t["total_account_balance"]) == Decimal(t["total_opening_deposits"]),
        "double_entry_balanced": (
            Decimal(t["total_debits"]) == Decimal(t["total_credits"]) == Decimal(t["total_transfer_volume"])
        ),
        "all_accounts_reconciled": unreconciled == 0,
        "zero_overdrafts": t["negative_accounts"] == 0,
        "exact_idempotency_and_ledger_pairs": (
            t["total_transfers"] == t["distinct_idempotency_keys"]
            and t["transfer_ledger_entries"] == 2 * t["total_transfers"]
        ),
    }

    return {
        "all_invariants_passed": all(checks.values()),
        "checks": checks,
        "summary": _serialize_row(t),
        "unreconciled_accounts": unreconciled,
        "app_tx_metrics": metrics.snapshot(),
        "tx_meta": meta,
    }
