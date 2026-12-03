"""
Generate publication-grade matplotlib figures from real Stress Test 1 & 2 JSON results.

Outputs:
  - docs/chart_failover_timeline.png
  - docs/chart_node_utilization.png
  - docs/chart_latency_percentiles.png
  - docs/chart_resilience_summary.png
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "loadtest" / "results"
DOCS_DIR = ROOT / "docs"

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "axes.titlesize": 12,
    "axes.titleweight": "bold",
    "axes.labelsize": 10,
    "axes.edgecolor": "#cbd5e1",
    "axes.linewidth": 0.9,
    "grid.color": "#e2e8f0",
    "grid.linestyle": "--",
    "grid.linewidth": 0.7,
    "figure.facecolor": "#ffffff",
    "axes.facecolor": "#ffffff",
})

NODE_COLORS = {
    "1": "#2563eb",  # Blue (roach1)
    "2": "#0d9488",  # Teal (roach3)
    "3": "#d97706",  # Amber (roach2 - fault target)
}
NODE_LABELS = {
    "1": "Node 1 (roach1 :26258)",
    "2": "Node 2 (roach3 :26260)",
    "3": "Node 3 (roach2 :26259 — Target)",
}


def plot_failover_timeline(failover: dict) -> None:
    records = failover["timeline_records"]
    kill_t = failover["events"]["kill_t_sec"]
    revive_t = failover["events"]["revive_t_sec"]
    max_t = int(math.ceil(max(r["t_sec"] for r in records)))

    # Bin transfers per 1-second interval by gateway node
    bins = list(range(0, max_t + 1))
    counts = {nid: [0] * len(bins) for nid in ("1", "2", "3")}
    lat_t, lat_v, retry_t, retry_v = [], [], [], []

    for r in records:
        if not r["ok"]:
            continue
        sec = min(max_t, max(0, int(r["t_sec"])))
        nid = str(r["gateway_node_id"])
        if nid in counts:
            counts[nid][sec] += 1
        lat_t.append(r["t_sec"])
        lat_v.append(r["latency_ms"])
        if r["failover_retries"] > 0 or r["serialization_retries"] > 0:
            retry_t.append(r["t_sec"])
            retry_v.append(r["latency_ms"])

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(11, 6.4), sharex=True, gridspec_kw={"height_ratios": [1.35, 1]})

    # Top panel: stacked bar of throughput per second by node
    x = np.array(bins)
    b1 = np.array(counts["1"])
    b2 = np.array(counts["2"])
    b3 = np.array(counts["3"])

    ax1.bar(x, b1, width=0.82, color=NODE_COLORS["1"], label=NODE_LABELS["1"], alpha=0.92)
    ax1.bar(x, b2, width=0.82, bottom=b1, color=NODE_COLORS["2"], label=NODE_LABELS["2"], alpha=0.92)
    ax1.bar(x, b3, width=0.82, bottom=b1 + b2, color=NODE_COLORS["3"], label=NODE_LABELS["3"], alpha=0.92)

    # Shaded degraded window
    ax1.axvspan(kill_t, revive_t, color="#fee2e2", alpha=0.35, zorder=0)
    ax1.axvline(kill_t, color="#dc2626", linestyle="--", linewidth=1.8)
    ax1.axvline(revive_t, color="#16a34a", linestyle="--", linewidth=1.8)

    ymax = max(b1 + b2 + b3) * 1.28
    ax1.set_ylim(0, ymax)
    ax1.text(kill_t + 0.4, ymax * 0.93, f"roach2 KILLED (t={kill_t:.1f}s)\nDegraded 2-Node Quorum",
             color="#b91c1c", fontsize=8.8, fontweight="bold", va="top")
    ax1.text(revive_t + 0.4, ymax * 0.93, f"roach2 REVIVED (t={revive_t:.1f}s)\nRejoined & Rebalancing",
             color="#15803d", fontsize=8.8, fontweight="bold", va="top")

    ax1.set_ylabel("Committed Transfers / sec")
    ax1.set_title(
        "Stress Test 1: Live Node Failure & Automatic Failover (1,934 / 1,934 Transfers Committed — 0% Loss)",
        fontsize=11.5, pad=34,
    )
    ax1.grid(True, axis="y")
    ax1.legend(
        loc="upper center", bbox_to_anchor=(0.5, 1.15), ncol=3,
        frameon=True, facecolor="#ffffff", edgecolor="#cbd5e1", fontsize=8.6,
    )

    # Bottom panel: request latency + retried transactions highlighted
    ax2.axvspan(kill_t, revive_t, color="#fee2e2", alpha=0.35, zorder=0)
    ax2.axvline(kill_t, color="#dc2626", linestyle="--", linewidth=1.8)
    ax2.axvline(revive_t, color="#16a34a", linestyle="--", linewidth=1.8)
    ax2.scatter(lat_t, lat_v, s=10, color="#64748b", alpha=0.45, label="Normal Commit Latency")
    if retry_t:
        ax2.scatter(retry_t, retry_v, s=46, color="#dc2626", marker="D", edgecolor="#ffffff", linewidth=0.7,
                    zorder=5, label=f"Auto-Retried (Failover / 40001) [{len(retry_t)} txs]")

    ax2.set_xlabel("Elapsed Time (seconds)")
    ax2.set_ylabel("End-to-End Latency (ms)")
    ax2.grid(True)
    ax2.legend(loc="upper right", frameon=True, facecolor="#ffffff", edgecolor="#cbd5e1", fontsize=8.8)

    fig.tight_layout()
    out = DOCS_DIR / "chart_failover_timeline.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"[charts] Saved {out.name}")


def plot_node_utilization(concurrent: dict) -> None:
    exp2a = concurrent["experiment_2a_bulk_insertions"]
    ranges = concurrent["post_cluster_status"]["range_leaseholders"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.4, 4.7))

    # Left: Write Ops by Gateway Node in Exp 2A
    nodes = ["1", "2", "3"]
    x = np.arange(len(nodes))
    w = 0.25
    c_vals = [exp2a["customers_by_node"].get(n, 0) for n in nodes]
    a_vals = [exp2a["accounts_by_node"].get(n, 0) for n in nodes]
    t_vals = [exp2a["transfers_by_node"].get(n, 0) for n in nodes]

    b1 = ax1.bar(x - w, c_vals, width=w, color="#1e3a8a", label="Customers (160)")
    b2 = ax1.bar(x,     a_vals, width=w, color="#0d9488", label="Accounts + Opening Ledger (160)")
    b3 = ax1.bar(x + w, t_vals, width=w, color="#d97706", label="Transfers + Double Ledger (320)")

    for bars in (b1, b2, b3):
        for bar in bars:
            h = bar.get_height()
            ax1.text(bar.get_x() + bar.get_width() / 2, h + 2.5, str(int(h)),
                     ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#1e293b")

    totals = [exp2a["ops_by_gateway_node"].get(n, 0) for n in nodes]
    pcts = [100.0 * t / max(1, sum(totals)) for t in totals]
    ax1.set_xticks(x)
    ax1.set_xticklabels([f"Node {n}\n({totals[i]} ops / {pcts[i]:.1f}%)" for i, n in enumerate(nodes)])
    ax1.set_ylabel("Committed Write Transactions")
    ax1.set_title("SQL Gateway Load Balance (640 Concurrent Writes)", fontsize=10.5, pad=10)
    ax1.set_ylim(0, max(t_vals) * 1.44)
    ax1.grid(True, axis="y")
    ax1.legend(loc="upper left", fontsize=8.1, frameon=True, facecolor="#ffffff")

    # Right: Raft Range Leaseholders across the 3 nodes by table
    tables = ["customers", "accounts", "transfers", "ledger_entries"]
    t_colors = ["#1e3a8a", "#0d9488", "#d97706", "#7c3aed"]
    grid = {tb: {n: 0 for n in nodes} for tb in tables}
    for row in ranges:
        tb = row["table_name"]
        lh = str(row["lease_holder"])
        if tb in grid and lh in grid[tb]:
            grid[tb][lh] = int(row["range_count"])

    bottoms = np.zeros(len(nodes))
    for tb, col in zip(tables, t_colors):
        vals = np.array([grid[tb][n] for n in nodes])
        ax2.bar(x, vals, width=0.52, bottom=bottoms, color=col, label=tb, alpha=0.92)
        for i, v in enumerate(vals):
            if v > 0:
                ax2.text(x[i], bottoms[i] + v / 2, f"{v}", ha="center", va="center",
                         color="#ffffff", fontweight="bold", fontsize=9.5)
        bottoms += vals

    ax2.set_xticks(x)
    ax2.set_xticklabels([f"Node {n}\n({int(bottoms[i])} leaseholders)" for i, n in enumerate(nodes)])
    ax2.set_ylabel("Pre-Split Raft Range Leaseholders")
    ax2.set_title("Storage Layer: Raft Range Leaseholder Spread", fontsize=10.5, pad=10)
    ax2.set_ylim(0, max(bottoms) + 2.4)
    ax2.grid(True, axis="y")
    ax2.legend(loc="upper right", fontsize=8.3, title="Table (3 shards each)", title_fontsize=8.3)

    fig.tight_layout(w_pad=2.4)
    out = DOCS_DIR / "chart_node_utilization.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"[charts] Saved {out.name}")


def plot_latency_percentiles(concurrent: dict) -> None:
    exp2a = concurrent["experiment_2a_bulk_insertions"]
    exp2b = concurrent["experiment_2b_hot_contention"]

    categories = [
        "2A: Customers\n(16 threads)",
        "2A: Accounts\n(+Opening Ledger)",
        "2A: Transfers\n(Distinct Accounts)",
        "2B: Hot-Account\nContention (2 Accts)",
    ]
    series = [
        exp2a["customer_latency"],
        exp2a["account_latency"],
        exp2a["transfer_latency"],
        exp2b["latency"],
    ]

    p50 = [s["p50_ms"] for s in series]
    avg = [s["avg_ms"] for s in series]
    p95 = [s["p95_ms"] for s in series]
    p99 = [s["p99_ms"] for s in series]

    x = np.arange(len(categories))
    w = 0.20

    fig, ax = plt.subplots(figsize=(10.5, 4.3))
    bars_list = [
        ax.bar(x - 1.5 * w, p50, width=w, color="#16a34a", label="p50 (Median)"),
        ax.bar(x - 0.5 * w, avg, width=w, color="#2563eb", label="Mean"),
        ax.bar(x + 0.5 * w, p95, width=w, color="#f59e0b", label="p95"),
        ax.bar(x + 1.5 * w, p99, width=w, color="#dc2626", label="p99"),
    ]
    for bars in bars_list:
        for bar in bars:
            h = bar.get_height()
            ax.text(bar.get_x() + bar.get_width() / 2, h + 4, f"{h:.0f}",
                    ha="center", va="bottom", fontsize=8, fontweight="bold", color="#1e293b")

    ax.set_xticks(x)
    ax.set_xticklabels(categories)
    ax.set_ylabel("End-to-End API Latency (ms)")
    ax.set_title("Stress Test 2: End-to-End Latency Distribution Across Concurrent Workloads (16 Synchronized Threads)")
    ax.set_ylim(0, max(p99) * 1.22)
    ax.grid(True, axis="y")
    ax.legend(loc="upper left", ncol=4, frameon=True)

    fig.tight_layout()
    out = DOCS_DIR / "chart_latency_percentiles.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"[charts] Saved {out.name}")


def plot_resilience_summary(concurrent: dict) -> None:
    exp2b = concurrent["experiment_2b_hot_contention"]
    exp2c = concurrent["experiment_2c_idempotent_storm"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.4, 4.3))

    # Left: Exp 2B Contention outcomes
    first_try = exp2b["succeeded_transfers"] - exp2b["transactions_that_retried"]
    retried_ok = exp2b["transactions_that_retried"]
    failed = exp2b["errors"]
    labels1 = ["Committed\n1st Attempt", "Auto-Recovered\n40001 Retry", "Permanent\nFailures"]
    vals1 = [first_try, retried_ok, failed]
    cols1 = ["#0d9488", "#f59e0b", "#dc2626"]
    bars1 = ax1.bar(labels1, vals1, color=cols1, width=0.50)
    for bar, v in zip(bars1, vals1):
        ax1.text(bar.get_x() + bar.get_width() / 2, v + 3, str(v),
                 ha="center", va="bottom", fontsize=10, fontweight="bold")
    ax1.set_ylim(0, max(vals1) * 1.24)
    ax1.set_ylabel("Number of Transfers")
    ax1.set_title(
        f"Exp 2B: Hot Contention ({exp2b['serialization_retries_total']} Total 40001 Retries)",
        fontsize=10.5, pad=10,
    )
    ax1.grid(True, axis="y")

    # Right: Exp 2C Idempotency Storm
    labels2 = ["Total Requests\nFired", "HTTP 201\nCreated (1x)", "HTTP 200\nReplayed", "Errors /\nDuplicates"]
    vals2 = [
        exp2c["total_requests_fired"],
        exp2c["http_201_created"],
        exp2c["http_200_idempotent_replays"],
        exp2c["errors"],
    ]
    cols2 = ["#334155", "#16a34a", "#2563eb", "#dc2626"]
    bars2 = ax2.bar(labels2, vals2, color=cols2, width=0.50)
    for bar, v in zip(bars2, vals2):
        ax2.text(bar.get_x() + bar.get_width() / 2, v + 1.8, str(v),
                 ha="center", va="bottom", fontsize=10, fontweight="bold")
    ax2.set_ylim(0, max(vals2) * 1.24)
    ax2.set_ylabel("HTTP Requests")
    ax2.set_title("Exp 2C: Idempotency Storm (10 Keys × 8 Threads)", fontsize=10.5, pad=10)
    ax2.grid(True, axis="y")

    fig.tight_layout(w_pad=2.4)
    out = DOCS_DIR / "chart_resilience_summary.png"
    fig.savefig(out, dpi=220)
    plt.close(fig)
    print(f"[charts] Saved {out.name}")


def main() -> None:
    failover = json.loads((RESULTS_DIR / "failover_results.json").read_text(encoding="utf-8"))
    concurrent = json.loads((RESULTS_DIR / "concurrent_results.json").read_text(encoding="utf-8"))

    plot_failover_timeline(failover)
    plot_node_utilization(concurrent)
    plot_latency_percentiles(concurrent)
    plot_resilience_summary(concurrent)


if __name__ == "__main__":
    main()
