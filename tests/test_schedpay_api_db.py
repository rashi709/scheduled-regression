"""Comprehensive API, DB, boundary, security, and fault-mode tests for SchedPay."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import get_conn
from app.main import create_app


@pytest.fixture()
def schedpay(tmp_path):
    db_file = tmp_path / "schedpay_test.db"
    app = create_app(db_path=db_file, fault_mode="none")
    return TestClient(app), db_file, app


def _login(client: TestClient, username: str = "alice", password: str = "AlicePass#2026") -> dict[str, str]:
    res = client.post("/api/login", json={"username": username, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['token']}"}


def test_health_and_seeded_db(schedpay):
    client, db_file, _ = schedpay
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "service": "schedpay", "fault_mode": "none"}
    with get_conn(db_file) as conn:
        users = conn.execute("SELECT username FROM users ORDER BY username").fetchall()
        assert [u["username"] for u in users] == ["alice", "bob"]


def test_registration_login_logout_and_security(schedpay):
    client, _, _ = schedpay
    # Register new user
    reg = client.post("/api/register", json={"username": "charlie", "email": "c@schedpay.local", "password": "Secret#99"})
    assert reg.status_code == 201
    assert reg.json()["balance"] == 1000.0

    # Duplicate registration rejected
    dup = client.post("/api/register", json={"username": "charlie", "email": "c@schedpay.local", "password": "Secret#99"})
    assert dup.status_code == 409

    # SQL injection login attempt rejected
    sqli = client.post("/api/login", json={"username": "alice' OR '1'='1", "password": "x"})
    assert sqli.status_code == 401

    # Wrong password rejected
    bad = client.post("/api/login", json={"username": "alice", "password": "wrong"})
    assert bad.status_code == 401

    # Valid login + /api/me does not leak password_hash
    headers = _login(client)
    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    assert "password_hash" not in me.json()
    assert me.json()["account_id"] == "ACC-ALICE-01"

    # Logout invalidates token
    out = client.post("/api/logout", headers=headers)
    assert out.status_code == 200
    assert client.get("/api/me", headers=headers).status_code == 401
    assert client.get("/api/me").status_code == 401


def test_account_isolation_and_transfer_boundaries(schedpay):
    client, db_file, _ = schedpay
    headers = _login(client, "alice", "AlicePass#2026")

    # Cross-account access forbidden
    assert client.get("/api/accounts?account_id=ACC-BOB-01", headers=headers).status_code == 403
    assert client.get("/api/accounts?account_id=ACC-ALICE-01", headers=headers).status_code == 200

    # Negative / zero / over-limit / self-transfer / unknown recipient / insufficient funds
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 0}, headers=headers).status_code == 422
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": -5}, headers=headers).status_code == 422
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 10000.01}, headers=headers).status_code == 422
    assert client.post("/api/transfer", json={"to_account": "ACC-ALICE-01", "amount": 10}, headers=headers).status_code == 422
    assert client.post("/api/transfer", json={"to_account": "ACC-NOPE-99", "amount": 10}, headers=headers).status_code == 404
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 6000}, headers=headers).status_code == 400
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 10}).status_code == 401

    # Valid boundary transfer (0.01) + UTF-8 memo
    tx = client.post(
        "/api/transfer",
        json={"to_account": "ACC-BOB-01", "amount": 0.01, "memo": "₹0.01 → Boundary §1 ✓"},
        headers=headers,
    )
    assert tx.status_code == 200
    assert tx.json()["amount"] == 0.01

    # Verify atomic DB balances
    with get_conn(db_file) as conn:
        alice_bal = conn.execute("SELECT balance FROM accounts WHERE account_id = 'ACC-ALICE-01'").fetchone()["balance"]
        bob_bal = conn.execute("SELECT balance FROM accounts WHERE account_id = 'ACC-BOB-01'").fetchone()["balance"]
        assert alice_bal == 4999.99
        assert bob_bal == 1500.01


def test_transaction_search_pagination_and_sqli_safety(schedpay):
    client, _, _ = schedpay
    headers = _login(client)
    for i in range(4):
        assert client.post(
            "/api/transfer",
            json={"to_account": "ACC-BOB-01", "amount": 10 + i, "memo": f"Invoice #{i} ₹"},
            headers=headers,
        ).status_code == 200

    page1 = client.get("/api/transactions?limit=2&offset=0", headers=headers)
    page2 = client.get("/api/transactions?limit=2&offset=2", headers=headers)
    assert page1.status_code == 200 and len(page1.json()["items"]) == 2
    assert page2.status_code == 200 and len(page2.json()["items"]) == 2

    filtered = client.get("/api/transactions?search=Invoice+%232", headers=headers)
    assert filtered.status_code == 200 and filtered.json()["count"] == 1

    # Parameterized SQLi search returns 0 rows safely
    sqli = client.get("/api/transactions?search=' OR 1=1 --", headers=headers)
    assert sqli.status_code == 200 and sqli.json()["count"] == 0


def test_fault_modes_for_qe_defect_and_stuck_simulation(schedpay):
    client, _, _ = schedpay
    headers = _login(client)

    # Unauthorized fault toggle rejected
    assert client.post("/admin/fault-mode", json={"mode": "app_defect_500"}).status_code == 403

    # Enable HTTP 500 application defect
    ok = client.post(
        "/admin/fault-mode",
        json={"mode": "app_defect_500"},
        headers={"X-Admin-Key": "schedpay-admin-key"},
    )
    assert ok.status_code == 200

    err = client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 25}, headers=headers)
    assert err.status_code == 500
    assert "NullPointerException" in err.json()["detail"]

    # Reset back to healthy
    client.post("/admin/fault-mode", json={"mode": "none"}, headers={"X-Admin-Key": "schedpay-admin-key"})
    assert client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 25}, headers=headers).status_code == 200


def test_uncovered_branches_slow_timeout_and_db_guards(schedpay):
    client, db_file, _ = schedpay
    from app.db import execute_transfer, get_session_user, verify_password

    # Invalid stored hash format & empty token guard
    assert verify_password("pw", "malformed_hash_without_dollar") is False
    assert get_session_user(db_file, "") is None
    with pytest.raises(LookupError, match="source account not found"):
        execute_transfer(db_file, "ghost_user", "ACC-BOB-01", 10.0)

    # slow_timeout fault mode (triggers stuck/timeout simulation)
    headers = _login(client)
    client.post("/admin/fault-mode", json={"mode": "slow_timeout"}, headers={"X-Admin-Key": "schedpay-admin-key"})
    res = client.post("/api/transfer", json={"to_account": "ACC-BOB-01", "amount": 5}, headers=headers)
    assert res.status_code == 200
