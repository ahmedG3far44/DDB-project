"""
Stress Test Case 1: Node Failure & Automatic Failover Under Live Load
=====================================================================
Demonstrates:
  1. Continuous concurrent banking transfers routed across all 3 CockroachDB nodes.
  2. Abrupt termination of node `roach2` while the API is actively serving traffic.
  3. Automatic connection failover (HAProxy/LB health check + psycopg pool eviction +
     run_transaction retry with Idempotency-Key).
  4. Zero permanent transaction loss, zero duplicate debits, and 100% ACID conservation
     of money across Phase 1 (3 nodes), Phase 2 (2 nodes), and Phase 3 (node rejoined).

Usage:
  python loadtest/stress_test_failover.py --api http://127.0.0.1:8000 --mode local
  python loadtest/stress_test_failover.py --api http://127.0.0.1:8000 --mode docker
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from uuid import uuid4

import requests

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "loadtest" / "results"


def _node_action(mode: str, action: str, node: str) -> None:
    if mode == "docker":
        cmd = ["docker", "compose", "kill" if action == "kill" else "start", node]
    else:
        cmd = [sys.executable, str(ROOT / "scripts" / "local_cluster.py"), action, node]
    print(f"\n>>> [FAULT INJECTOR] Running: {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, cwd=str(ROOT), check=True)


def _fetch_lb_stats() -> dict | None:
    try:
        r = requests.get("http://127.0.0.1:8404/stats.json", timeout=2)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    parser.add_argument("--mode", choices=["local", "docker"], default="local")
    parser.add_argument("--target-node", default="roach2")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--phase1-sec", type=float, default=10.0)
    parser.add_argument("--phase2-sec", type=float, default=14.0)
    parser.add_argument("--phase3-sec", type=float, default=12.0)
    args = parser.parse_args()

    api = args.api.rstrip("/")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    # Reset server metrics & capture initial state
    requests.post(f"{api}/cluster/metrics/reset", timeout=10).raise_for_status()
    pre_audit = requests.get(f"{api}/audit/verify", timeout=10).json()
    pre_status = requests.get(f"{api}/cluster/status", timeout=10).json()
    accounts_resp = requests.get(f"{api}/accounts?limit=20", timeout=10).json()
    # Use the 6 seeded accounts (EG-ALEX-100001 .. 100006)
    seed_accounts = [
        a["account_id"] for a in accounts_resp["accounts"] if a["account_number"].startswith("EG-ALEX-")
    ]
    if len(seed_accounts) < 2:
        seed_accounts = [a["account_id"] for a in accounts_resp["accounts"][:6]]

    print("=" * 72)
    print("STRESS TEST 1: LIVE NODE FAILURE & AUTOMATIC FAILOVER")
    print("=" * 72)
    print(f"API: {api} | Workers: {args.workers} | Target Node: {args.target_node}")
    print(f"Initial total money supply: {pre_audit['summary']['total_account_balance']} EGP")
    print(f"Initial live nodes: {[n['node_id'] for n in pre_status['nodes'] if n['is_live']]}")

    stop_event = threading.Event()
    phase_lock = threading.Lock()
    current_phase = {"name": "phase1_healthy_3_nodes"}
    records: list[dict] = []
    rec_lock = threading.Lock()
    t0 = time.perf_counter()

    def worker(worker_id: int) -> None:
        session = requests.Session()
        rng = random.Random(1000 + worker_id)
        while not stop_event.is_set():
            src, dst = rng.sample(seed_accounts, 2)
            amount = f"{rng.uniform(5.0, 45.0):.2f}"
            idem_key = str(uuid4())
            with phase_lock:
                phase_name = current_phase["name"]

            req_start = time.perf_counter()
            rel_ts = round(req_start - t0, 3)

            # Client-side idempotent retry in case of transient HTTP 5xx during node kill
            last_err = None
            client_retries = 0
            resp_json = None
            status_code = 0
            for attempt in range(4):
                try:
                    r = session.post(
                        f"{api}/transfers",
                        json={
                            "from_account_id": src,
                            "to_account_id": dst,
                            "amount": amount,
                            "description": f"failover-w{worker_id}-{phase_name}",
                        },
                        headers={"Idempotency-Key": idem_key},
                        timeout=15,
                    )
                    status_code = r.status_code
                    if status_code in (200, 201):
                        resp_json = r.json()
                        last_err = None
                        break
                    last_err = r.text[:200]
                except Exception as exc:
                    last_err = str(exc)[:200]
                client_retries += 1
                time.sleep(0.15)

            latency_ms = round((time.perf_counter() - req_start) * 1000.0, 2)
            entry = {
                "t_sec": rel_ts,
                "phase": phase_name,
                "worker": worker_id,
                "status_code": status_code,
                "ok": resp_json is not None,
                "latency_ms": latency_ms,
                "client_retries": client_retries,
                "gateway_node_id": resp_json["transfer"]["gateway_node_id"] if resp_json else None,
                "db_attempts": resp_json["tx_meta"]["attempts"] if resp_json else None,
                "serialization_retries": resp_json["tx_meta"]["serialization_retries"] if resp_json else 0,
                "failover_retries": resp_json["tx_meta"]["failover_retries"] if resp_json else 0,
                "idempotent_replay": resp_json["idempotent_replay"] if resp_json else False,
                "error": last_err,
            }
            with rec_lock:
                records.append(entry)
            time.sleep(0.06)

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(args.workers)]
    for th in threads:
        th.start()

    # Phase 1: Healthy 3-node baseline
    print(f"\n[t=0.0s] Phase 1: Healthy 3-node baseline ({args.phase1_sec}s)...", flush=True)
    time.sleep(args.phase1_sec)

    # Fault Injection: Kill target node
    kill_t = round(time.perf_counter() - t0, 2)
    with phase_lock:
        current_phase["name"] = "phase2_degraded_2_nodes"
    _node_action(args.mode, "kill", args.target_node)
    print(f"[t={kill_t}s] Phase 2: {args.target_node} KILLED — continuing live transfers ({args.phase2_sec}s)...", flush=True)

    # Sample cluster & LB status midway through degraded operation
    time.sleep(min(5.0, args.phase2_sec / 2))
    mid_lb = _fetch_lb_stats()
    try:
        mid_cluster = requests.get(f"{api}/cluster/status", timeout=10).json()
    except Exception as exc:
        mid_cluster = {"error": str(exc)}
    time.sleep(max(0.0, args.phase2_sec - 5.0))

    # Recovery: Revive target node
    revive_t = round(time.perf_counter() - t0, 2)
    with phase_lock:
        current_phase["name"] = "phase3_recovered_3_nodes"
    _node_action(args.mode, "revive", args.target_node)
    print(f"[t={revive_t}s] Phase 3: {args.target_node} REVIVED — verifying rejoin & rebalancing ({args.phase3_sec}s)...", flush=True)
    time.sleep(args.phase3_sec)

    stop_event.set()
    for th in threads:
        th.join(timeout=20)

    total_elapsed = round(time.perf_counter() - t0, 2)
    post_audit = requests.get(f"{api}/audit/verify", timeout=15).json()
    post_status = requests.get(f"{api}/cluster/status", timeout=15).json()
    post_lb = _fetch_lb_stats()

    # Summarize per phase
    phase_summary = {}
    for phase in ("phase1_healthy_3_nodes", "phase2_degraded_2_nodes", "phase3_recovered_3_nodes"):
        sub = [r for r in records if r["phase"] == phase]
        ok_sub = [r for r in sub if r["ok"]]
        lats = sorted(r["latency_ms"] for r in ok_sub)
        node_counts = Counter(str(r["gateway_node_id"]) for r in ok_sub)
        phase_summary[phase] = {
            "total_requests": len(sub),
            "succeeded": len(ok_sub),
            "failed": len(sub) - len(ok_sub),
            "success_rate_pct": round(100.0 * len(ok_sub) / len(sub), 2) if sub else 0.0,
            "db_failover_retries": sum(r["failover_retries"] for r in ok_sub),
            "db_serialization_retries": sum(r["serialization_retries"] for r in ok_sub),
            "client_retries": sum(r["client_retries"] for r in sub),
            "idempotent_replays": sum(1 for r in ok_sub if r["idempotent_replay"]),
            "p50_ms": lats[len(lats) // 2] if lats else 0.0,
            "p95_ms": lats[int(len(lats) * 0.95)] if lats else 0.0,
            "max_ms": lats[-1] if lats else 0.0,
            "requests_by_gateway_node": dict(sorted(node_counts.items())),
        }

    report = {
        "test_name": "Stress Test 1: Live Node Failure & Automatic Failover",
        "config": vars(args),
        "events": {"kill_t_sec": kill_t, "revive_t_sec": revive_t, "total_duration_sec": total_elapsed},
        "overall": {
            "total_requests": len(records),
            "succeeded": sum(1 for r in records if r["ok"]),
            "failed": sum(1 for r in records if not r["ok"]),
            "success_rate_pct": round(100.0 * sum(1 for r in records if r["ok"]) / max(1, len(records)), 2),
            "total_db_failover_retries": sum(r["failover_retries"] for r in records),
            "total_db_serialization_retries": sum(r["serialization_retries"] for r in records),
            "total_client_retries": sum(r["client_retries"] for r in records),
        },
        "phases": phase_summary,
        "pre_audit": pre_audit,
        "post_audit": post_audit,
        "mid_degraded_lb": mid_lb,
        "mid_degraded_cluster_nodes": mid_cluster.get("nodes") if isinstance(mid_cluster, dict) else None,
        "post_cluster_status": post_status,
        "post_lb": post_lb,
        "timeline_records": records,
    }

    out_path = RESULTS_DIR / "failover_results.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print("\n" + "=" * 72)
    print("STRESS TEST 1 SUMMARY")
    print("=" * 72)
    print(f"Total Transfers Executed : {report['overall']['succeeded']}/{report['overall']['total_requests']} "
          f"({report['overall']['success_rate_pct']}%)")
    print(f"DB Failover Retries      : {report['overall']['total_db_failover_retries']}")
    print(f"DB Serialization Retries : {report['overall']['total_db_serialization_retries']}")
    print(f"Client Idempotent Retries: {report['overall']['total_client_retries']}")
    for p, s in phase_summary.items():
        print(f"  {p:26s} ok={s['succeeded']:3d}/{s['total_requests']:3d} "
              f"p50={s['p50_ms']:6.1f}ms p95={s['p95_ms']:6.1f}ms nodes={s['requests_by_gateway_node']}")
    print(f"Money Supply Before -> After: {pre_audit['summary']['total_account_balance']} -> "
          f"{post_audit['summary']['total_account_balance']} EGP")
    print(f"All 5 ACID Invariants Passed: {post_audit['all_invariants_passed']}")
    print(f"Saved detailed results to: {out_path}")

    assert post_audit["all_invariants_passed"], "ACID invariants failed after failover!"
    assert (
        pre_audit["summary"]["total_account_balance"]
        == post_audit["summary"]["total_account_balance"]
    ), "Total money supply changed during failover!"


if __name__ == "__main__":
    main()
