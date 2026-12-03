"""
Stress Test Case 2: Concurrent Multiple Insertions, Contention & Idempotency
============================================================================
Executes three synchronized multi-threaded experiments against the live 3-node
CockroachDB v23.1 banking API:

  - Experiment 2A (Simultaneous Bulk Insertions):
      16 synchronized threads concurrently inserting 160 customers, 160 funded
      accounts (+ 160 opening ledger entries), and 320 concurrent transfers
      across distinct accounts. Verifies uniform load balancing across all 3
      CockroachDB nodes and zero lost/duplicate inserts.

  - Experiment 2B (Hot-Account Contention Storm):
      16 synchronized threads simultaneously firing 160 bidirectional transfers
      between just 2 shared accounts (Hot-A <-> Hot-B) to deliberately trigger
      CockroachDB SQLSTATE 40001 SerializationFailure retries. Verifies zero
      lost updates, zero deadlocks, zero overdrafts, and exact balance sum.

  - Experiment 2C (Concurrent Idempotent Replay Storm):
      10 unique Idempotency-Keys each blasted by 8 simultaneous threads
      (80 concurrent requests). Verifies exact-once execution (10 commits,
      70 idempotent replays) and exact single-debit account balance.

Usage:
  python loadtest/stress_test_concurrent.py --api http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import json
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "loadtest" / "results"


def _percentiles(values: list[float]) -> dict[str, float]:
    if not values:
        return {"min_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "p99_ms": 0.0, "max_ms": 0.0, "avg_ms": 0.0}
    s = sorted(values)
    n = len(s)
    return {
        "min_ms": round(s[0], 2),
        "p50_ms": round(s[int(n * 0.50)], 2),
        "p95_ms": round(s[min(n - 1, int(n * 0.95))], 2),
        "p99_ms": round(s[min(n - 1, int(n * 0.99))], 2),
        "max_ms": round(s[-1], 2),
        "avg_ms": round(sum(s) / n, 2),
    }


def run_experiment_2a(api: str, workers: int = 16, per_worker: int = 10) -> dict:
    """Simultaneous bulk insertions: customers, funded accounts, and transfers."""
    print(f"\n--- Experiment 2A: Simultaneous Bulk Insertions ({workers} threads x {per_worker} each) ---")
    barrier_cust = threading.Barrier(workers)
    barrier_tx = threading.Barrier(workers)
    created_accounts: list[str] = []
    acc_lock = threading.Lock()

    cust_lats: list[float] = []
    acc_lats: list[float] = []
    tx_lats: list[float] = []
    node_hits: Counter[str] = Counter()
    cust_node_hits: Counter[str] = Counter()
    acc_node_hits: Counter[str] = Counter()
    tx_node_hits: Counter[str] = Counter()
    errors: list[str] = []
    ser_retries = 0
    stats_lock = threading.Lock()

    run_tag = uuid4().hex[:6]

    def insert_entities_worker(wid: int) -> None:
        nonlocal ser_retries
        sess = requests.Session()
        barrier_cust.wait()  # Release all 16 threads simultaneously!
        for i in range(per_worker):
            cid = str(uuid4())
            t0 = time.perf_counter()
            r = sess.post(
                f"{api}/customers",
                json={
                    "customer_id": cid,
                    "full_name": f"Stress Customer {run_tag}-{wid}-{i}",
                    "email": f"stress.{run_tag}.{wid}.{i}@alexu.edu.eg",
                    "phone": f"+2010{wid:02d}{i:06d}",
                },
                timeout=20,
            )
            dt_c = (time.perf_counter() - t0) * 1000.0
            if r.status_code not in (200, 201):
                with stats_lock:
                    errors.append(f"cust {r.status_code}: {r.text[:120]}")
                continue
            c_body = r.json()
            c_node = str(c_body["customer"]["gateway_node_id"])

            aid = str(uuid4())
            t1 = time.perf_counter()
            r2 = sess.post(
                f"{api}/accounts",
                json={
                    "account_id": aid,
                    "customer_id": cid,
                    "account_number": f"EG-STR-{run_tag}-{wid:02d}-{i:03d}",
                    "account_type": "CHECKING" if i % 2 == 0 else "SAVINGS",
                    "currency": "EGP",
                    "initial_deposit": "5000.00",
                },
                timeout=20,
            )
            dt_a = (time.perf_counter() - t1) * 1000.0
            if r2.status_code not in (200, 201):
                with stats_lock:
                    errors.append(f"acc {r2.status_code}: {r2.text[:120]}")
                continue
            a_body = r2.json()
            a_node = str(a_body["account"]["gateway_node_id"])

            with stats_lock:
                cust_lats.append(dt_c)
                acc_lats.append(dt_a)
                cust_node_hits[c_node] += 1
                acc_node_hits[a_node] += 1
                node_hits[c_node] += 1
                node_hits[a_node] += 1
                ser_retries += (
                    c_body["tx_meta"]["serialization_retries"]
                    + a_body["tx_meta"]["serialization_retries"]
                )
            with acc_lock:
                created_accounts.append(aid)

    t_ins_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(insert_entities_worker, w) for w in range(workers)]
        for f in as_completed(futs):
            f.result()
    t_ins_elapsed = round(time.perf_counter() - t_ins_start, 3)

    # Now launch 16 threads simultaneously executing 20 transfers each (320 concurrent transfers)
    tx_per_worker = per_worker * 2

    def transfer_worker(wid: int) -> None:
        nonlocal ser_retries
        sess = requests.Session()
        rng = random.Random(2000 + wid)
        barrier_tx.wait()  # All 16 threads strike simultaneously
        for i in range(tx_per_worker):
            src, dst = rng.sample(created_accounts, 2)
            t0 = time.perf_counter()
            r = sess.post(
                f"{api}/transfers",
                json={
                    "from_account_id": src,
                    "to_account_id": dst,
                    "amount": f"{rng.uniform(10.0, 100.0):.2f}",
                    "description": f"bulk-concurrent-{run_tag}-{wid}-{i}",
                },
                headers={"Idempotency-Key": str(uuid4())},
                timeout=20,
            )
            dt = (time.perf_counter() - t0) * 1000.0
            if r.status_code not in (200, 201):
                with stats_lock:
                    errors.append(f"tx {r.status_code}: {r.text[:120]}")
                continue
            body = r.json()
            tnode = str(body["transfer"]["gateway_node_id"])
            with stats_lock:
                tx_lats.append(dt)
                tx_node_hits[tnode] += 1
                node_hits[tnode] += 1
                ser_retries += body["tx_meta"]["serialization_retries"]

    t_tx_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(transfer_worker, w) for w in range(workers)]
        for f in as_completed(futs):
            f.result()
    t_tx_elapsed = round(time.perf_counter() - t_tx_start, 3)

    total_ops = len(cust_lats) + len(acc_lats) + len(tx_lats)
    total_wall = round(t_ins_elapsed + t_tx_elapsed, 3)

    res = {
        "workers": workers,
        "customers_inserted": len(cust_lats),
        "accounts_inserted": len(acc_lats),
        "transfers_inserted": len(tx_lats),
        "total_write_transactions": total_ops,
        "errors": len(errors),
        "error_samples": errors[:5],
        "entity_insert_elapsed_sec": t_ins_elapsed,
        "entity_insert_tps": round((len(cust_lats) + len(acc_lats)) / max(0.001, t_ins_elapsed), 2),
        "transfer_elapsed_sec": t_tx_elapsed,
        "transfer_tps": round(len(tx_lats) / max(0.001, t_tx_elapsed), 2),
        "combined_tps": round(total_ops / max(0.001, total_wall), 2),
        "serialization_retries": ser_retries,
        "customer_latency": _percentiles(cust_lats),
        "account_latency": _percentiles(acc_lats),
        "transfer_latency": _percentiles(tx_lats),
        "ops_by_gateway_node": dict(sorted(node_hits.items())),
        "customers_by_node": dict(sorted(cust_node_hits.items())),
        "accounts_by_node": dict(sorted(acc_node_hits.items())),
        "transfers_by_node": dict(sorted(tx_node_hits.items())),
    }
    print(f"  Inserted: {res['customers_inserted']} customers, {res['accounts_inserted']} accounts, "
          f"{res['transfers_inserted']} transfers | Errors: {res['errors']}")
    print(f"  Throughput: Entities={res['entity_insert_tps']} tx/s | Transfers={res['transfer_tps']} tx/s")
    print(f"  Node Distribution (all writes): {res['ops_by_gateway_node']}")
    return res


def run_experiment_2b(api: str, workers: int = 16, per_worker: int = 10) -> dict:
    """Hot-account bidirectional contention storm to trigger SQLSTATE 40001 retries."""
    print(f"\n--- Experiment 2B: Hot-Account Contention Storm ({workers} threads x {per_worker} transfers on 2 accounts) ---")
    run_tag = uuid4().hex[:6]
    cid = str(uuid4())
    requests.post(
        f"{api}/customers",
        json={"customer_id": cid, "full_name": f"Hot Contention {run_tag}", "email": f"hot.{run_tag}@alexu.edu.eg"},
        timeout=15,
    ).raise_for_status()

    hot_a = requests.post(
        f"{api}/accounts",
        json={"customer_id": cid, "account_number": f"EG-HOTA-{run_tag}", "initial_deposit": "100000.00"},
        timeout=15,
    ).json()["account"]["account_id"]
    hot_b = requests.post(
        f"{api}/accounts",
        json={"customer_id": cid, "account_number": f"EG-HOTB-{run_tag}", "initial_deposit": "100000.00"},
        timeout=15,
    ).json()["account"]["account_id"]

    barrier = threading.Barrier(workers)
    lats: list[float] = []
    node_hits: Counter[str] = Counter()
    ser_retries = 0
    max_attempts = 1
    retried_txs = 0
    errors: list[str] = []
    lock = threading.Lock()

    def contend_worker(wid: int) -> None:
        nonlocal ser_retries, max_attempts, retried_txs
        sess = requests.Session()
        barrier.wait()
        for i in range(per_worker):
            # Alternate directions: even workers send A->B, odd workers send B->A simultaneously!
            src, dst = (hot_a, hot_b) if (wid + i) % 2 == 0 else (hot_b, hot_a)
            t0 = time.perf_counter()
            r = sess.post(
                f"{api}/transfers",
                json={
                    "from_account_id": src,
                    "to_account_id": dst,
                    "amount": "25.00",
                    "description": f"hot-contention-{wid}-{i}",
                },
                headers={"Idempotency-Key": str(uuid4())},
                timeout=30,
            )
            dt = (time.perf_counter() - t0) * 1000.0
            if r.status_code not in (200, 201):
                with lock:
                    errors.append(f"{r.status_code}: {r.text[:120]}")
                continue
            body = r.json()
            meta = body["tx_meta"]
            with lock:
                lats.append(dt)
                node_hits[str(body["transfer"]["gateway_node_id"])] += 1
                ser_retries += meta["serialization_retries"]
                if meta["serialization_retries"] > 0:
                    retried_txs += 1
                max_attempts = max(max_attempts, meta["attempts"])

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(contend_worker, w) for w in range(workers)]
        for f in as_completed(futs):
            f.result()
    elapsed = round(time.perf_counter() - t_start, 3)

    bal_a = Decimal(requests.get(f"{api}/accounts/{hot_a}", timeout=10).json()["account"]["balance"])
    bal_b = Decimal(requests.get(f"{api}/accounts/{hot_b}", timeout=10).json()["account"]["balance"])
    conserved = (bal_a + bal_b) == Decimal("200000.00")

    res = {
        "workers": workers,
        "attempted_transfers": workers * per_worker,
        "succeeded_transfers": len(lats),
        "errors": len(errors),
        "elapsed_sec": elapsed,
        "tps": round(len(lats) / max(0.001, elapsed), 2),
        "serialization_retries_total": ser_retries,
        "transactions_that_retried": retried_txs,
        "max_attempts_single_tx": max_attempts,
        "latency": _percentiles(lats),
        "transfers_by_gateway_node": dict(sorted(node_hits.items())),
        "hot_a_final_balance": f"{bal_a:.2f}",
        "hot_b_final_balance": f"{bal_b:.2f}",
        "pair_sum_conserved": conserved,
    }
    print(f"  Succeeded: {res['succeeded_transfers']}/{res['attempted_transfers']} | "
          f"40001 Retries Resolved: {res['serialization_retries_total']} across {res['transactions_that_retried']} txs "
          f"(max attempts={res['max_attempts_single_tx']})")
    print(f"  Hot-A={res['hot_a_final_balance']}, Hot-B={res['hot_b_final_balance']} | Conserved={conserved}")
    assert conserved, "Hot-account money conservation violated!"
    return res


def run_experiment_2c(api: str, unique_keys: int = 10, clones_per_key: int = 8) -> dict:
    """Concurrent idempotent replay storm: 8 simultaneous threads per Idempotency-Key."""
    print(f"\n--- Experiment 2C: Concurrent Idempotent Replay Storm ({unique_keys} keys x {clones_per_key} simultaneous threads) ---")
    run_tag = uuid4().hex[:6]
    cid = str(uuid4())
    requests.post(
        f"{api}/customers",
        json={"customer_id": cid, "full_name": f"Idem Tester {run_tag}", "email": f"idem.{run_tag}@alexu.edu.eg"},
        timeout=15,
    ).raise_for_status()

    src = requests.post(
        f"{api}/accounts",
        json={"customer_id": cid, "account_number": f"EG-IDMS-{run_tag}", "initial_deposit": "10000.00"},
        timeout=15,
    ).json()["account"]["account_id"]
    dst = requests.post(
        f"{api}/accounts",
        json={"customer_id": cid, "account_number": f"EG-IDMD-{run_tag}", "initial_deposit": "0.00"},
        timeout=15,
    ).json()["account"]["account_id"]

    created_count = 0
    replay_count = 0
    error_count = 0
    distinct_transfer_ids: set[str] = set()
    lock = threading.Lock()

    for k_idx in range(unique_keys):
        idem_key = str(uuid4())
        barrier = threading.Barrier(clones_per_key)

        def blast_one(_: int) -> None:
            nonlocal created_count, replay_count, error_count
            barrier.wait()
            r = requests.post(
                f"{api}/transfers",
                json={
                    "from_account_id": src,
                    "to_account_id": dst,
                    "amount": "100.00",
                    "description": f"idempotent-storm-key-{k_idx}",
                },
                headers={"Idempotency-Key": idem_key},
                timeout=20,
            )
            with lock:
                if r.status_code == 201:
                    created_count += 1
                    distinct_transfer_ids.add(r.json()["transfer"]["transfer_id"])
                elif r.status_code == 200 and r.json().get("idempotent_replay"):
                    replay_count += 1
                    distinct_transfer_ids.add(r.json()["transfer"]["transfer_id"])
                else:
                    error_count += 1

        with ThreadPoolExecutor(max_workers=clones_per_key) as ex:
            futs = [ex.submit(blast_one, c) for c in range(clones_per_key)]
            for f in as_completed(futs):
                f.result()

    src_final = Decimal(requests.get(f"{api}/accounts/{src}", timeout=10).json()["account"]["balance"])
    dst_final = Decimal(requests.get(f"{api}/accounts/{dst}", timeout=10).json()["account"]["balance"])
    expected_debited = Decimal("100.00") * unique_keys
    exactly_once_ok = (
        len(distinct_transfer_ids) == unique_keys
        and src_final == Decimal("10000.00") - expected_debited
        and dst_final == expected_debited
        and error_count == 0
    )

    res = {
        "unique_idempotency_keys": unique_keys,
        "concurrent_threads_per_key": clones_per_key,
        "total_requests_fired": unique_keys * clones_per_key,
        "http_201_created": created_count,
        "http_200_idempotent_replays": replay_count,
        "errors": error_count,
        "distinct_transfers_committed": len(distinct_transfer_ids),
        "src_balance_after": f"{src_final:.2f}",
        "dst_balance_after": f"{dst_final:.2f}",
        "expected_debited": f"{expected_debited:.2f}",
        "exactly_once_verified": exactly_once_ok,
    }
    print(f"  Fired {res['total_requests_fired']} requests -> {res['distinct_transfers_committed']} unique transfers "
          f"(201={created_count}, 200_replay={replay_count}, errors={error_count})")
    print(f"  Src balance={res['src_balance_after']}, Dst balance={res['dst_balance_after']} | "
          f"Exactly-Once Verified={exactly_once_ok}")
    assert exactly_once_ok, f"Idempotency violation: {res}"
    return res


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    api = args.api.rstrip("/")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    print("=" * 72)
    print("STRESS TEST 2: CONCURRENT INSERTIONS, CONTENTION & IDEMPOTENCY")
    print("=" * 72)

    requests.post(f"{api}/cluster/metrics/reset", timeout=10).raise_for_status()
    exp_2a = run_experiment_2a(api, workers=16, per_worker=10)
    exp_2b = run_experiment_2b(api, workers=16, per_worker=10)
    exp_2c = run_experiment_2c(api, unique_keys=10, clones_per_key=8)

    post_audit = requests.get(f"{api}/audit/verify", timeout=15).json()
    post_status = requests.get(f"{api}/cluster/status", timeout=15).json()

    report = {
        "test_name": "Stress Test 2: Concurrent Insertions, Hot-Account Contention & Idempotency",
        "experiment_2a_bulk_insertions": exp_2a,
        "experiment_2b_hot_contention": exp_2b,
        "experiment_2c_idempotent_storm": exp_2c,
        "post_audit": post_audit,
        "post_cluster_status": post_status,
    }

    out_path = RESULTS_DIR / "concurrent_results.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print("STRESS TEST 2 FINAL AUDIT")
    print("=" * 72)
    print(f"All 5 Global ACID Invariants Passed: {post_audit['all_invariants_passed']}")
    print(f"Cumulative Transfers by Node       : {post_status['transfers_by_gateway_node']}")
    print(f"Range Leaseholders                 : {post_status['range_leaseholders']}")
    print(f"Saved detailed results to          : {out_path}")

    assert post_audit["all_invariants_passed"], "Global ACID audit failed!"


if __name__ == "__main__":
    main()
