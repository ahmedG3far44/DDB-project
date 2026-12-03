"""
Database access layer for the Simple Banking Transfer System (CockroachDB v23.1).

Features:
  - ConnectionPool pointed at HAProxy (localhost:26257) with connection health checks
    and short max_lifetime so traffic spreads across all nodes and dead nodes are
    evicted immediately.
  - run_transaction() / run_transaction_with_meta():
      * Automatic retry with exponential backoff + full jitter on:
          1. SQLSTATE 40001 (psycopg.errors.SerializationFailure)
          2. Node crash / connection drop (psycopg.OperationalError,
             psycopg.InterfaceError, psycopg_pool.PoolTimeout)
      * Thread-safe retry & failover telemetry counters for load-test reporting.
"""
from __future__ import annotations

import logging
import os
import random
import threading
import time
from typing import Any, Callable, Tuple

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

logger = logging.getLogger("banking.db")

DSN = os.getenv(
    "DATABASE_URL",
    "postgresql://root@localhost:26257/defaultdb?sslmode=disable&connect_timeout=5",
)

# Short max_lifetime + ConnectionPool.check_connection ensures:
#   1. Connections rotate evenly across HAProxy round-robin backends.
#   2. Broken connections pointing at a crashed CockroachDB node are discarded
#      before being handed to application handlers.
pool = ConnectionPool(
    DSN,
    min_size=int(os.getenv("DB_POOL_MIN", "3")),
    max_size=int(os.getenv("DB_POOL_MAX", "36")),
    max_lifetime=int(os.getenv("DB_POOL_MAX_LIFETIME", "30")),
    timeout=float(os.getenv("DB_POOL_TIMEOUT", "15")),
    reconnect_timeout=float(os.getenv("DB_POOL_RECONNECT_TIMEOUT", "30")),
    check=ConnectionPool.check_connection,
    kwargs={"row_factory": dict_row},
    open=False,
)


class TransactionMetrics:
    """Thread-safe telemetry tracking transaction outcomes and retries."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total_committed: int = 0
        self.total_failed: int = 0
        self.serialization_retries: int = 0
        self.connection_failover_retries: int = 0

    def record_commit(self) -> None:
        with self._lock:
            self.total_committed += 1

    def record_failure(self) -> None:
        with self._lock:
            self.total_failed += 1

    def record_serialization_retry(self) -> None:
        with self._lock:
            self.serialization_retries += 1

    def record_failover_retry(self) -> None:
        with self._lock:
            self.connection_failover_retries += 1

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {
                "total_committed": self.total_committed,
                "total_failed": self.total_failed,
                "serialization_retries": self.serialization_retries,
                "connection_failover_retries": self.connection_failover_retries,
            }

    def reset(self) -> None:
        with self._lock:
            self.total_committed = 0
            self.total_failed = 0
            self.serialization_retries = 0
            self.connection_failover_retries = 0


metrics = TransactionMetrics()


def open_pool() -> None:
    pool.open(wait=True, timeout=30)


def close_pool() -> None:
    pool.close()


# SQLSTATE 40001: serialization failure (CockroachDB asks the client to retry).
# OperationalError / InterfaceError / PoolTimeout: node died or connection dropped mid-request.
RETRYABLE = (
    errors.SerializationFailure,
    psycopg.OperationalError,
    psycopg.InterfaceError,
    PoolTimeout,
)


def run_transaction_with_meta(
    fn: Callable[[psycopg.Connection], Any],
    max_retries: int = 12,
    base_delay: float = 0.04,
    max_delay: float = 2.0,
) -> Tuple[Any, dict[str, Any]]:
    """
    Execute fn(conn) inside a SERIALIZABLE transaction, retrying transparently
    on serialization conflicts (40001) and node/connection failover errors.

    Returns (result, meta) where meta contains retry counts and elapsed_ms.
    """
    attempt = 0
    serialization_retries = 0
    failover_retries = 0
    started = time.perf_counter()

    while True:
        try:
            with pool.connection() as conn:
                try:
                    with conn.transaction():
                        result = fn(conn)
                    metrics.record_commit()
                    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                    return result, {
                        "attempts": attempt + 1,
                        "serialization_retries": serialization_retries,
                        "failover_retries": failover_retries,
                        "elapsed_ms": elapsed_ms,
                    }
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    # Explicitly close a broken connection so the pool evicts it immediately.
                    try:
                        conn.close()
                    except Exception:
                        pass
                    raise
        except RETRYABLE as exc:
            attempt += 1
            is_serialization = isinstance(exc, errors.SerializationFailure)
            if is_serialization:
                serialization_retries += 1
                metrics.record_serialization_retry()
            else:
                failover_retries += 1
                metrics.record_failover_retry()

            if attempt > max_retries:
                metrics.record_failure()
                logger.error(
                    "Transaction aborted after %d retries (%s): %s",
                    max_retries,
                    type(exc).__name__,
                    exc,
                )
                raise

            # Exponential backoff with full jitter prevents thundering-herd retries.
            cap = min(max_delay, base_delay * (2 ** min(attempt, 8)))
            sleep_s = random.uniform(0.01, cap)
            logger.warning(
                "[retry %d/%d] %s (sleep %.3fs): %s",
                attempt,
                max_retries,
                type(exc).__name__,
                sleep_s,
                str(exc).splitlines()[0] if str(exc) else "",
            )
            time.sleep(sleep_s)
        except Exception:
            # Non-retryable domain/SQL errors (e.g., CHECK violation, business error) propagate immediately.
            metrics.record_failure()
            raise


def run_transaction(
    fn: Callable[[psycopg.Connection], Any],
    max_retries: int = 12,
    base_delay: float = 0.04,
    max_delay: float = 2.0,
) -> Any:
    """Convenience wrapper matching the project template signature."""
    result, _ = run_transaction_with_meta(
        fn,
        max_retries=max_retries,
        base_delay=base_delay,
        max_delay=max_delay,
    )
    return result


if __name__ == "__main__":
    open_pool()
    try:
        row = run_transaction(
            lambda c: c.execute(
                "SELECT crdb_internal.node_id() AS node_id, version() AS version"
            ).fetchone()
        )
        print("Connected successfully:", row)
    finally:
        close_pool()
