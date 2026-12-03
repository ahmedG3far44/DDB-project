"""
Lightweight TCP Round-Robin Load Balancer (HAProxy-compatible local runner).

Used when running the 3-node CockroachDB v23.1 cluster natively on Windows
without Docker. In Docker environments, HAProxy 3.4 (haproxy/haproxy.cfg)
performs the exact same role on ports 26257 and 8404.
"""
from __future__ import annotations

import asyncio
import json
import signal
import sys
import time
import urllib.request
from dataclasses import dataclass, field


@dataclass
class Backend:
    name: str
    host: str
    sql_port: int
    http_port: int
    healthy: bool = False
    consecutive_ok: int = 0
    consecutive_fail: int = 0
    total_connections: int = 0
    active_connections: int = 0
    failed_connects: int = 0
    last_check_ts: float = 0.0
    active_writers: set = field(default_factory=set)


BACKENDS = [
    Backend("roach1", "127.0.0.1", 26258, 8080),
    Backend("roach2", "127.0.0.1", 26259, 8081),
    Backend("roach3", "127.0.0.1", 26260, 8082),
]

_rr_index = 0
_start_time = time.time()


def _probe_http_health(host: str, port: int) -> bool:
    url = f"http://{host}:{port}/health?ready=1"
    try:
        with urllib.request.urlopen(url, timeout=1.2) as resp:
            return resp.status == 200
    except Exception:
        return False


async def health_check_loop() -> None:
    """Mimics HAProxy `inter 1s fall 2 rise 2` against /health?ready=1."""
    loop = asyncio.get_running_loop()
    # Initial fast probe so ready backends are marked UP immediately on startup
    for b in BACKENDS:
        ok = await loop.run_in_executor(None, _probe_http_health, b.host, b.http_port)
        b.last_check_ts = time.time()
        if ok:
            b.healthy = True
            b.consecutive_ok = 2
            b.consecutive_fail = 0

    while True:
        await asyncio.sleep(1.0)
        for b in BACKENDS:
            ok = await loop.run_in_executor(None, _probe_http_health, b.host, b.http_port)
            b.last_check_ts = time.time()
            if ok:
                b.consecutive_ok += 1
                b.consecutive_fail = 0
                if not b.healthy and b.consecutive_ok >= 2:
                    b.healthy = True
                    print(f"[lb] Backend {b.name} ({b.host}:{b.sql_port}) is UP", flush=True)
            else:
                b.consecutive_fail += 1
                b.consecutive_ok = 0
                if b.healthy and b.consecutive_fail >= 2:
                    b.healthy = False
                    print(f"[lb] Backend {b.name} ({b.host}:{b.sql_port}) is DOWN", flush=True)
                    # Drop stalled client sockets bound to the dead backend
                    for w in list(b.active_writers):
                        try:
                            w.close()
                        except Exception:
                            pass


def _pick_backend() -> Backend | None:
    global _rr_index
    healthy = [b for b in BACKENDS if b.healthy]
    if not healthy:
        # Fallback: try all backends round-robin if health check hasn't converged yet
        healthy = BACKENDS
    chosen = healthy[_rr_index % len(healthy)]
    _rr_index += 1
    return chosen


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle_sql_client(
    client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
) -> None:
    backend = None
    upstream_reader = None
    upstream_writer = None

    # Try up to len(BACKENDS) backends in case one just died between health checks
    for _ in range(len(BACKENDS)):
        cand = _pick_backend()
        if cand is None:
            break
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(cand.host, cand.sql_port), timeout=2.0
            )
            backend = cand
            break
        except Exception:
            cand.failed_connects += 1
            cand.healthy = False
            cand.consecutive_fail = 2

    if backend is None or upstream_reader is None or upstream_writer is None:
        client_writer.close()
        return

    backend.total_connections += 1
    backend.active_connections += 1
    backend.active_writers.add(client_writer)
    backend.active_writers.add(upstream_writer)
    try:
        await asyncio.gather(
            _pipe(client_reader, upstream_writer),
            _pipe(upstream_reader, client_writer),
            return_exceptions=True,
        )
    finally:
        backend.active_connections -= 1
        backend.active_writers.discard(client_writer)
        backend.active_writers.discard(upstream_writer)
        for w in (client_writer, upstream_writer):
            try:
                w.close()
            except Exception:
                pass


async def handle_stats_http(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    try:
        req_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
        path = "/"
        parts = req_line.decode("utf-8", errors="ignore").split()
        if len(parts) >= 2:
            path = parts[1]
        # Drain headers
        while True:
            line = await asyncio.wait_for(reader.readline(), timeout=1.0)
            if not line or line == b"\r\n":
                break

        payload = {
            "uptime_seconds": round(time.time() - _start_time, 1),
            "algorithm": "roundrobin",
            "backends": [
                {
                    "name": b.name,
                    "sql_addr": f"{b.host}:{b.sql_port}",
                    "http_addr": f"{b.host}:{b.http_port}",
                    "status": "UP" if b.healthy else "DOWN",
                    "total_connections": b.total_connections,
                    "active_connections": b.active_connections,
                    "failed_connects": b.failed_connects,
                }
                for b in BACKENDS
            ],
        }

        if path.startswith("/stats.json"):
            body = json.dumps(payload, indent=2).encode("utf-8")
            ctype = "application/json"
        else:
            rows = "".join(
                f"<tr><td>{b['name']}</td><td>{b['sql_addr']}</td>"
                f"<td style='color:{'green' if b['status']=='UP' else 'red'};font-weight:bold'>{b['status']}</td>"
                f"<td>{b['total_connections']}</td><td>{b['active_connections']}</td><td>{b['failed_connects']}</td></tr>"
                for b in payload["backends"]
            )
            html = (
                "<!doctype html><html><head><title>CockroachDB LB Stats</title>"
                "<meta http-equiv='refresh' content='3'>"
                "<style>body{font-family:sans-serif;margin:24px}table{border-collapse:collapse}"
                "th,td{border:1px solid #ccc;padding:8px 14px;text-align:left}th{background:#f3f4f6}</style>"
                "</head><body><h2>CockroachDB Load Balancer (Round-Robin)</h2>"
                "<table><tr><th>Backend</th><th>SQL Addr</th><th>Status</th><th>Total Conns</th>"
                f"<th>Active Conns</th><th>Failed Connects</th></tr>{rows}</table></body></html>"
            )
            body = html.encode("utf-8")
            ctype = "text/html; charset=utf-8"

        header = (
            f"HTTP/1.1 200 OK\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(header + body)
        await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()


async def main() -> None:
    sql_server = await asyncio.start_server(handle_sql_client, ("127.0.0.1", "::1"), 26257)
    stats_server = await asyncio.start_server(handle_stats_http, ("127.0.0.1", "::1"), 8404)
    checker = asyncio.create_task(health_check_loop())
    print("[lb] Listening on localhost:26257 (SQL) and localhost:8404 (Stats)", flush=True)
    try:
        await asyncio.gather(
            sql_server.serve_forever(),
            stats_server.serve_forever(),
            checker,
        )
    except asyncio.CancelledError:
        pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
