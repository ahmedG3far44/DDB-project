"""
Native Windows 3-node CockroachDB v23.1.28 cluster manager (alternative to Docker).

Ports mirror docker-compose.yml identically:
  - roach1: SQL 127.0.0.1:26258, HTTP Admin UI 127.0.0.1:8080
  - roach2: SQL 127.0.0.1:26259, HTTP Admin UI 127.0.0.1:8081
  - roach3: SQL 127.0.0.1:26260, HTTP Admin UI 127.0.0.1:8082
  - load balancer: SQL 127.0.0.1:26257, Stats 127.0.0.1:8404

Usage:
  python scripts/local_cluster.py start
  python scripts/local_cluster.py init-schema
  python scripts/local_cluster.py status
  python scripts/local_cluster.py kill roach2
  python scripts/local_cluster.py revive roach2
  python scripts/local_cluster.py stop
  python scripts/local_cluster.py reset
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLUSTER_DIR = ROOT / ".local-cluster"
PIDS_FILE = CLUSTER_DIR / "pids.json"
COCKROACH_EXE = Path(
    os.getenv(
        "COCKROACH_BIN",
        str(Path(os.getenv("LOCALAPPDATA", "")) / "cockroach-v23.1.28" / "cockroach.exe"),
    )
)

NODES = {
    "roach1": {"sql_port": 26258, "http_port": 8080},
    "roach2": {"sql_port": 26259, "http_port": 8081},
    "roach3": {"sql_port": 26260, "http_port": 8082},
}
JOIN_LIST = ",".join(f"127.0.0.1:{cfg['sql_port']}" for cfg in NODES.values())


def _load_pids() -> dict[str, int]:
    if PIDS_FILE.exists():
        return json.loads(PIDS_FILE.read_text(encoding="utf-8"))
    return {}


def _save_pids(pids: dict[str, int]) -> None:
    CLUSTER_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_FILE.write_text(json.dumps(pids, indent=2), encoding="utf-8")


def _is_pid_running(pid: int) -> bool:
    try:
        import psutil
        return psutil.pid_exists(pid) and psutil.Process(pid).is_running()
    except Exception:
        return False


def _kill_pid(pid: int) -> None:
    try:
        import psutil
        proc = psutil.Process(pid)
        proc.kill()
        proc.wait(timeout=5)
    except Exception:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)


def _node_ready(http_port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/health?ready=1", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def _spawn_node(name: str) -> int:
    if not COCKROACH_EXE.exists():
        raise FileNotFoundError(f"CockroachDB binary not found at {COCKROACH_EXE}")
    cfg = NODES[name]
    store = CLUSTER_DIR / f"{name}-data"
    log_path = CLUSTER_DIR / f"{name}.log"
    store.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "ab")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    proc = subprocess.Popen(
        [
            str(COCKROACH_EXE),
            "start",
            "--insecure",
            f"--store={store}",
            f"--listen-addr=127.0.0.1:{cfg['sql_port']}",
            f"--http-addr=127.0.0.1:{cfg['http_port']}",
            f"--join={JOIN_LIST}",
            "--cache=.10",
            "--max-sql-memory=.10",
        ],
        stdout=log_file,
        stderr=log_file,
        creationflags=creationflags,
    )
    return proc.pid


def _spawn_lb() -> int:
    log_path = CLUSTER_DIR / "lb.log"
    log_file = open(log_path, "ab")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "scripts" / "tcp_load_balancer.py")],
        stdout=log_file,
        stderr=log_file,
        creationflags=creationflags,
    )
    return proc.pid


def cmd_start() -> None:
    CLUSTER_DIR.mkdir(parents=True, exist_ok=True)
    pids = _load_pids()
    already_initialized = (CLUSTER_DIR / ".initialized").exists()

    for name in NODES:
        if name in pids and _is_pid_running(pids[name]):
            print(f"[cluster] {name} already running (PID {pids[name]})")
        else:
            pid = _spawn_node(name)
            pids[name] = pid
            print(f"[cluster] Started {name} (PID {pid})")

    _save_pids(pids)
    time.sleep(2.5)

    if not already_initialized:
        print("[cluster] Initializing 3-node Raft cluster...")
        for attempt in range(10):
            res = subprocess.run(
                [str(COCKROACH_EXE), "init", "--insecure", "--host=127.0.0.1:26258"],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 or "already been initialized" in res.stderr:
                (CLUSTER_DIR / ".initialized").write_text("ok", encoding="utf-8")
                print("[cluster] Cluster initialized.")
                break
            time.sleep(1.5)
        else:
            raise RuntimeError(f"Cluster init failed: {res.stderr}")

    # Wait for all 3 nodes to report /health?ready=1
    deadline = time.time() + 30
    while time.time() < deadline:
        ready = {n: _node_ready(cfg["http_port"]) for n, cfg in NODES.items()}
        if all(ready.values()):
            print("[cluster] All 3 nodes are READY:", ready)
            break
        time.sleep(1.0)
    else:
        print("[cluster] Warning: not all nodes became ready in 30s:", ready)

    if "lb" in pids and _is_pid_running(pids["lb"]):
        print(f"[cluster] Load balancer already running (PID {pids['lb']})")
    else:
        pids["lb"] = _spawn_lb()
        _save_pids(pids)
        time.sleep(1.0)
        print(f"[cluster] Started TCP load balancer on :26257 & stats on :8404 (PID {pids['lb']})")


def cmd_init_schema() -> None:
    import psycopg

    dsn = "postgresql://root@127.0.0.1:26257/defaultdb?sslmode=disable"
    schema_sql = (ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    seed_sql = (ROOT / "db" / "seed.sql").read_text(encoding="utf-8")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(schema_sql)
        print("[cluster] Applied db/schema.sql")
        conn.execute(seed_sql)
        print("[cluster] Applied db/seed.sql")


def cmd_kill(node_name: str) -> None:
    if node_name not in NODES:
        raise ValueError(f"Unknown node '{node_name}'. Choose from {list(NODES)}")
    # Prefer supervisor HTTP control plane if running
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8405/kill/{node_name}", timeout=5) as r:
            print(r.read().decode("utf-8"), flush=True)
            return
    except Exception:
        pass
    pids = _load_pids()
    pid = pids.get(node_name)
    if pid and _is_pid_running(pid):
        _kill_pid(pid)
        print(f"[cluster] Abruptly killed {node_name} (PID {pid})")
    else:
        print(f"[cluster] {node_name} is not running.")


def cmd_revive(node_name: str) -> None:
    if node_name not in NODES:
        raise ValueError(f"Unknown node '{node_name}'. Choose from {list(NODES)}")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8405/revive/{node_name}", timeout=30) as r:
            print(r.read().decode("utf-8"), flush=True)
            return
    except Exception:
        pass
    pids = _load_pids()
    if node_name in pids and _is_pid_running(pids[node_name]):
        print(f"[cluster] {node_name} is already running (PID {pids[node_name]})")
        return
    pid = _spawn_node(node_name)
    pids[node_name] = pid
    _save_pids(pids)
    deadline = time.time() + 25
    while time.time() < deadline:
        if _node_ready(NODES[node_name]["http_port"]):
            print(f"[cluster] Revived {node_name} (PID {pid}) — READY and rejoined cluster")
            return
        time.sleep(0.5)
    print(f"[cluster] Started {node_name} (PID {pid}), still warming up...")


def cmd_serve() -> None:
    """Start the 3-node cluster + LB and stay alive serving control endpoints on :8405."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    cmd_start()

    class ControlHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):
            parts = self.path.strip("/").split("/")
            if len(parts) == 2 and parts[0] in ("kill", "revive") and parts[1] in NODES:
                action, node = parts
                pids = _load_pids()
                if action == "kill":
                    pid = pids.get(node)
                    if pid and _is_pid_running(pid):
                        _kill_pid(pid)
                        msg = f"[cluster] Abruptly killed {node} (PID {pid})"
                    else:
                        msg = f"[cluster] {node} is not running."
                else:
                    if node in pids and _is_pid_running(pids[node]):
                        msg = f"[cluster] {node} already running (PID {pids[node]})"
                    else:
                        pid = _spawn_node(node)
                        pids[node] = pid
                        _save_pids(pids)
                        deadline = time.time() + 25
                        while time.time() < deadline:
                            if _node_ready(NODES[node]["http_port"]):
                                break
                            time.sleep(0.4)
                        msg = f"[cluster] Revived {node} (PID {pid}) — READY and rejoined cluster"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(msg.encode("utf-8"))
                print(msg, flush=True)
            else:
                self.send_response(404)
                self.end_headers()

    server = HTTPServer(("127.0.0.1", 8405), ControlHandler)
    print("[cluster] Supervisor running (control plane on http://127.0.0.1:8405)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        cmd_stop()


def cmd_stop() -> None:
    pids = _load_pids()
    for name, pid in list(pids.items()):
        if _is_pid_running(pid):
            _kill_pid(pid)
            print(f"[cluster] Stopped {name} (PID {pid})")
    if PIDS_FILE.exists():
        PIDS_FILE.unlink()


def cmd_reset() -> None:
    cmd_stop()
    time.sleep(1.0)
    if CLUSTER_DIR.exists():
        shutil.rmtree(CLUSTER_DIR, ignore_errors=True)
    print("[cluster] Removed local cluster data directory.")


def cmd_status() -> None:
    pids = _load_pids()
    for name, cfg in NODES.items():
        pid = pids.get(name)
        running = bool(pid and _is_pid_running(pid))
        ready = _node_ready(cfg["http_port"])
        print(f"  {name:8s} pid={str(pid):>7s} running={str(running):5s} ready={ready} sql=:{cfg['sql_port']} http=:{cfg['http_port']}")
    lb_pid = pids.get("lb")
    print(f"  {'lb':8s} pid={str(lb_pid):>7s} running={str(bool(lb_pid and _is_pid_running(lb_pid))):5s} sql=:26257 stats=:8404")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "start":
        cmd_start()
    elif cmd == "serve":
        cmd_serve()
    elif cmd == "init-schema":
        cmd_init_schema()
    elif cmd == "status":
        cmd_status()
    elif cmd == "kill" and len(sys.argv) == 3:
        cmd_kill(sys.argv[2])
    elif cmd == "revive" and len(sys.argv) == 3:
        cmd_revive(sys.argv[2])
    elif cmd == "stop":
        cmd_stop()
    elif cmd == "reset":
        cmd_reset()
    else:
        print(__doc__)
        sys.exit(1)
