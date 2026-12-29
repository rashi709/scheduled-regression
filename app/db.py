"""SQLite persistence and atomic banking operations for SchedPay."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_TRANSFER_AMOUNT = 10000.00


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, expected = stored.split("$", 1)
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return hmac.compare_digest(actual, expected)


def get_conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | Path) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with get_conn(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'customer',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS accounts (
                account_id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                balance REAL NOT NULL DEFAULT 0.0,
                currency TEXT NOT NULL DEFAULT 'USD',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS transactions (
                tx_id TEXT PRIMARY KEY,
                from_account TEXT NOT NULL,
                to_account TEXT NOT NULL,
                amount REAL NOT NULL,
                memo TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'completed',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )


def seed_demo_data(db_path: str | Path) -> None:
    init_db(db_path)
    now = _now_iso()
    demos = [
        ("alice", "alice@schedpay.local", "AlicePass#2026", "ACC-ALICE-01", 5000.00),
        ("bob", "bob@schedpay.local", "BobPass#2026", "ACC-BOB-01", 1500.00),
    ]
    with get_conn(db_path) as conn:
        for username, email, pw, acc_id, bal in demos:
            row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users (username, email, password_hash, role, created_at) VALUES (?, ?, ?, 'customer', ?)",
                    (username, email, hash_password(pw), now),
                )
                conn.execute(
                    "INSERT INTO accounts (account_id, username, balance, currency, updated_at) VALUES (?, ?, ?, 'USD', ?)",
                    (acc_id, username, bal, now),
                )


def register_user(db_path: str | Path, username: str, email: str, password: str, initial_balance: float = 1000.0) -> dict[str, Any]:
    now = _now_iso()
    acc_id = f"ACC-{username.upper()[:10]}-{secrets.token_hex(2).upper()}"
    with get_conn(db_path) as conn:
        existing = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            raise ValueError("username already exists")
        conn.execute(
            "INSERT INTO users (username, email, password_hash, role, created_at) VALUES (?, ?, ?, 'customer', ?)",
            (username, email, hash_password(password), now),
        )
        conn.execute(
            "INSERT INTO accounts (account_id, username, balance, currency, updated_at) VALUES (?, ?, ?, 'USD', ?)",
            (acc_id, username, round(float(initial_balance), 2), now),
        )
    return {"username": username, "email": email, "account_id": acc_id, "balance": round(float(initial_balance), 2)}


def create_session(db_path: str | Path, username: str) -> str:
    token = secrets.token_urlsafe(32)
    with get_conn(db_path) as conn:
        conn.execute(
            "INSERT INTO sessions (token, username, created_at) VALUES (?, ?, ?)",
            (token, username, _now_iso()),
        )
    return token


def get_session_user(db_path: str | Path, token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with get_conn(db_path) as conn:
        row = conn.execute(
            """
            SELECT u.username, u.email, u.role, a.account_id, a.balance, a.currency
            FROM sessions s
            JOIN users u ON u.username = s.username
            JOIN accounts a ON a.username = u.username
            WHERE s.token = ?
            """,
            (token,),
        ).fetchone()
        return dict(row) if row else None


def delete_session(db_path: str | Path, token: str) -> None:
    with get_conn(db_path) as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def authenticate_user(db_path: str | Path, username: str, password: str) -> dict[str, Any] | None:
    with get_conn(db_path) as conn:
        row = conn.execute("SELECT username, email, password_hash, role FROM users WHERE username = ?", (username,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            return None
        return {"username": row["username"], "email": row["email"], "role": row["role"]}


def execute_transfer(
    db_path: str | Path,
    from_username: str,
    to_account: str,
    amount: float,
    memo: str = "",
) -> dict[str, Any]:
    amt = round(float(amount), 2)
    if amt <= 0:
        raise ValueError("amount must be positive")
    if amt > MAX_TRANSFER_AMOUNT:
        raise ValueError(f"amount exceeds single-transfer limit of {MAX_TRANSFER_AMOUNT:.2f}")

    now = _now_iso()
    tx_id = f"TX-{secrets.token_hex(6).upper()}"

    conn = get_conn(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        src = conn.execute("SELECT account_id, balance FROM accounts WHERE username = ?", (from_username,)).fetchone()
        if src is None:
            raise LookupError("source account not found")
        if src["account_id"] == to_account:
            raise ValueError("cannot transfer to your own account")
        dst = conn.execute("SELECT account_id, balance FROM accounts WHERE account_id = ?", (to_account,)).fetchone()
        if dst is None:
            raise LookupError("recipient account not found")
        if src["balance"] < amt:
            raise PermissionError("insufficient funds")

        conn.execute(
            "UPDATE accounts SET balance = ROUND(balance - ?, 2), updated_at = ? WHERE account_id = ?",
            (amt, now, src["account_id"]),
        )
        conn.execute(
            "UPDATE accounts SET balance = ROUND(balance + ?, 2), updated_at = ? WHERE account_id = ?",
            (amt, now, dst["account_id"]),
        )
        conn.execute(
            "INSERT INTO transactions (tx_id, from_account, to_account, amount, memo, status, created_at) VALUES (?, ?, ?, ?, ?, 'completed', ?)",
            (tx_id, src["account_id"], dst["account_id"], amt, memo[:200], now),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "tx_id": tx_id,
        "from_account": src["account_id"],
        "to_account": to_account,
        "amount": amt,
        "memo": memo[:200],
        "status": "completed",
        "created_at": now,
    }


def list_user_transactions(
    db_path: str | Path,
    account_id: str,
    *,
    search: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    with get_conn(db_path) as conn:
        query = """
            SELECT tx_id, from_account, to_account, amount, memo, status, created_at
            FROM transactions
            WHERE (from_account = ? OR to_account = ?)
        """
        params: list[Any] = [account_id, account_id]
        if search.strip():
            query += " AND (memo LIKE ? OR to_account LIKE ? OR from_account LIKE ?)"
            pat = f"%{search.strip()}%"
            params.extend([pat, pat, pat])
        query += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(limit, 200)), max(0, offset)])
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]
