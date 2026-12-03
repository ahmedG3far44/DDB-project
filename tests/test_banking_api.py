"""
End-to-end integration tests for the Simple Banking Transfer System
against the live 3-node CockroachDB v23.1 cluster.
"""
from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.api import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health_and_three_live_nodes(client: TestClient):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "v23.1" in body["cluster"]["version"]

    st = client.get("/cluster/status")
    assert st.status_code == 200
    nodes = st.json()["nodes"]
    live_nodes = [n for n in nodes if n["is_live"]]
    assert len(live_nodes) >= 3, f"Expected 3 live nodes, got {nodes}"


def test_customer_and_account_idempotent_creation(client: TestClient):
    cid = str(uuid4())
    email = f"test_{cid[:8]}@alexu.edu.eg"
    payload = {"customer_id": cid, "full_name": "Test User", "email": email, "phone": "+201000000001"}

    r1 = client.post("/customers", json=payload)
    assert r1.status_code == 201
    assert r1.json()["idempotent_replay"] is False

    # Replay same customer_id -> idempotent 200 OK
    r2 = client.post("/customers", json=payload)
    assert r2.status_code == 200
    assert r2.json()["idempotent_replay"] is True
    assert r2.json()["customer"]["customer_id"] == cid

    aid = str(uuid4())
    acc_payload = {
        "account_id": aid,
        "customer_id": cid,
        "account_number": f"EG-TEST-{aid[:8]}",
        "account_type": "CHECKING",
        "currency": "EGP",
        "initial_deposit": "1000.00",
    }
    a1 = client.post("/accounts", json=acc_payload)
    assert a1.status_code == 201
    assert a1.json()["idempotent_replay"] is False

    # Replay same account_id -> idempotent 200 OK (no double OPENING_DEPOSIT)
    a2 = client.post("/accounts", json=acc_payload)
    assert a2.status_code == 200
    assert a2.json()["idempotent_replay"] is True

    ledger = client.get(f"/accounts/{aid}/ledger").json()
    assert ledger["count"] == 1
    assert ledger["ledger_entries"][0]["entry_type"] == "OPENING_DEPOSIT"


def test_transfer_idempotency_and_double_entry(client: TestClient):
    # Create two isolated test accounts
    cid = str(uuid4())
    client.post(
        "/customers",
        json={"customer_id": cid, "full_name": "Transfer Tester", "email": f"tx_{cid[:8]}@alexu.edu.eg"},
    )
    a_src = client.post(
        "/accounts",
        json={
            "customer_id": cid,
            "account_number": f"EG-SRC-{uuid4().hex[:8]}",
            "initial_deposit": "2000.00",
        },
    ).json()["account"]["account_id"]
    a_dst = client.post(
        "/accounts",
        json={
            "customer_id": cid,
            "account_number": f"EG-DST-{uuid4().hex[:8]}",
            "initial_deposit": "500.00",
        },
    ).json()["account"]["account_id"]

    idem_key = str(uuid4())
    req = {
        "from_account_id": a_src,
        "to_account_id": a_dst,
        "amount": "250.50",
        "description": "Tuition transfer",
    }

    # First execution -> 201 Created
    t1 = client.post("/transfers", json=req, headers={"Idempotency-Key": idem_key})
    assert t1.status_code == 201
    b1 = t1.json()
    assert b1["idempotent_replay"] is False
    assert b1["updated_balances"]["from_account_balance"] == "1749.50"
    assert b1["updated_balances"]["to_account_balance"] == "750.50"

    # Replay with identical Idempotency-Key -> 200 OK, NO second debit
    t2 = client.post("/transfers", json=req, headers={"Idempotency-Key": idem_key})
    assert t2.status_code == 200
    b2 = t2.json()
    assert b2["idempotent_replay"] is True
    assert b2["transfer"]["transfer_id"] == b1["transfer"]["transfer_id"]

    # Reuse same Idempotency-Key with DIFFERENT amount -> 409 Conflict
    bad_req = {**req, "amount": "999.00"}
    t3 = client.post("/transfers", json=bad_req, headers={"Idempotency-Key": idem_key})
    assert t3.status_code == 409

    # Confirm balances were debited ONLY once
    src_bal = Decimal(client.get(f"/accounts/{a_src}").json()["account"]["balance"])
    dst_bal = Decimal(client.get(f"/accounts/{a_dst}").json()["account"]["balance"])
    assert src_bal == Decimal("1749.50")
    assert dst_bal == Decimal("750.50")

    # Confirm exact double-entry ledger entries for the transfer
    tx_detail = client.get(f"/transfers/{b1['transfer']['transfer_id']}").json()
    entries = {e["entry_type"]: e for e in tx_detail["ledger_entries"]}
    assert set(entries.keys()) == {"DEBIT", "CREDIT"}
    assert entries["DEBIT"]["amount"] == "250.50"
    assert entries["CREDIT"]["amount"] == "250.50"


def test_overdraft_and_self_transfer_rejected(client: TestClient):
    cid = str(uuid4())
    client.post(
        "/customers",
        json={"customer_id": cid, "full_name": "Guard Tester", "email": f"gd_{cid[:8]}@alexu.edu.eg"},
    )
    a1 = client.post(
        "/accounts",
        json={"customer_id": cid, "account_number": f"EG-G1-{uuid4().hex[:8]}", "initial_deposit": "100.00"},
    ).json()["account"]["account_id"]
    a2 = client.post(
        "/accounts",
        json={"customer_id": cid, "account_number": f"EG-G2-{uuid4().hex[:8]}", "initial_deposit": "100.00"},
    ).json()["account"]["account_id"]

    # Self-transfer
    r_self = client.post(
        "/transfers",
        json={"from_account_id": a1, "to_account_id": a1, "amount": "10.00"},
    )
    assert r_self.status_code == 422

    # Overdraft
    r_over = client.post(
        "/transfers",
        json={"from_account_id": a1, "to_account_id": a2, "amount": "500.00"},
    )
    assert r_over.status_code == 422


def test_global_acid_invariants(client: TestClient):
    audit = client.get("/audit/verify")
    assert audit.status_code == 200
    data = audit.json()
    assert data["all_invariants_passed"] is True, f"Invariant failure: {data}"
