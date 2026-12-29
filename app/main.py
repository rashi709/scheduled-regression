"""FastAPI web & REST API server for SchedPay."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app.db import (
    authenticate_user,
    create_session,
    delete_session,
    execute_transfer,
    get_conn,
    get_session_user,
    list_user_transactions,
    register_user,
    seed_demo_data,
)

UI_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>SchedPay Banking Portal</title>
  <style>
    body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 32px; }
    .card { max-width: 680px; margin: 0 auto 20px; background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 20px; }
    input, button { padding: 8px 12px; border-radius: 6px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; }
    button { background: #4f46e5; border-color: #4f46e5; cursor: pointer; font-weight: 600; }
    button.secondary { background: #334155; border-color: #475569; }
    .row { display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 10px; }
    .error { color: #fb7185; margin-top: 8px; }
    .success { color: #34d399; margin-top: 8px; }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.9rem; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid #334155; }
    .hidden { display: none; }
  </style>
</head>
<body>
  <div id="login-card" class="card">
    <h2>SchedPay Login</h2>
    <div class="row">
      <input id="login-username" data-testid="login-username" placeholder="Username" />
      <input id="login-password" data-testid="login-password" type="password" placeholder="Password" />
      <button id="login-submit" data-testid="login-submit" onclick="doLogin()">Sign In</button>
    </div>
    <div id="login-error" data-testid="login-error" class="error"></div>
  </div>

  <div id="app-card" class="card hidden">
    <div style="display:flex;justify-content:space-between;align-items:center;">
      <h2>Account Dashboard</h2>
      <button id="logout-btn" data-testid="logout-btn" class="secondary" onclick="doLogout()">Logout</button>
    </div>
    <p>Account: <strong data-testid="account-id" id="account-id"></strong> |
       Balance: <strong data-testid="dashboard-balance" id="dashboard-balance"></strong></p>

    <h3>Send Money</h3>
    <div class="row">
      <input id="transfer-to" data-testid="transfer-to" placeholder="Recipient Account (e.g. ACC-BOB-01)" />
      <input id="transfer-amount" data-testid="transfer-amount" type="number" step="0.01" placeholder="Amount" />
      <input id="transfer-memo" data-testid="transfer-memo" placeholder="Memo" />
      <button id="transfer-submit" data-testid="transfer-submit" onclick="doTransfer()">Transfer</button>
    </div>
    <div id="transfer-status" data-testid="transfer-status"></div>

    <h3>Transaction History</h3>
    <table data-testid="tx-table">
      <thead><tr><th>ID</th><th>From</th><th>To</th><th>Amount</th><th>Memo</th></tr></thead>
      <tbody id="tx-body"></tbody>
    </table>
  </div>

<script>
let token = null;

async function api(path, opts = {}) {
  const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
  if (token) headers['Authorization'] = 'Bearer ' + token;
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
  return data;
}

async function doLogin() {
  const u = document.getElementById('login-username').value;
  const p = document.getElementById('login-password').value;
  document.getElementById('login-error').textContent = '';
  try {
    const res = await api('/api/login', { method: 'POST', body: JSON.stringify({ username: u, password: p }) });
    token = res.token;
    document.getElementById('login-card').classList.add('hidden');
    document.getElementById('app-card').classList.remove('hidden');
    await refreshDashboard();
  } catch (e) {
    document.getElementById('login-error').textContent = e.message;
  }
}

async function refreshDashboard() {
  const me = await api('/api/me');
  document.getElementById('account-id').textContent = me.account_id;
  document.getElementById('dashboard-balance').textContent = '$' + Number(me.balance).toFixed(2);
  const txs = await api('/api/transactions');
  const tbody = document.getElementById('tx-body');
  tbody.textContent = '';
  for (const tx of txs.items || []) {
    const tr = document.createElement('tr');
    for (const val of [tx.tx_id, tx.from_account, tx.to_account, '$' + Number(tx.amount).toFixed(2), tx.memo]) {
      const td = document.createElement('td');
      td.textContent = String(val ?? '');
      tr.appendChild(td);
    }
    tbody.appendChild(tr);
  }
}

async function doTransfer() {
  const st = document.getElementById('transfer-status');
  st.className = '';
  st.textContent = '';
  try {
    const res = await api('/api/transfer', {
      method: 'POST',
      body: JSON.stringify({
        to_account: document.getElementById('transfer-to').value,
        amount: Number(document.getElementById('transfer-amount').value),
        memo: document.getElementById('transfer-memo').value,
      }),
    });
    st.className = 'success';
    st.textContent = 'Transfer complete: ' + res.tx_id;
    await refreshDashboard();
  } catch (e) {
    st.className = 'error';
    st.textContent = e.message;
  }
}

async function doLogout() {
  try { await api('/api/logout', { method: 'POST' }); } catch {}
  token = null;
  document.getElementById('app-card').classList.add('hidden');
  document.getElementById('login-card').classList.remove('hidden');
}
</script>
</body>
</html>
"""


class RegisterRequest(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    email: str = Field(min_length=5, max_length=120)
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class TransferRequest(BaseModel):
    to_account: str = Field(min_length=3)
    amount: float
    memo: str = Field(default="", max_length=200)


class FaultModeRequest(BaseModel):
    mode: str = Field(pattern="^(none|app_defect_500|slow_timeout)$")


def create_app(db_path: str | Path | None = None, fault_mode: str | None = None) -> FastAPI:
    resolved_db = str(db_path or os.getenv("SCHEDPAY_DB_PATH", "data/schedpay.db"))
    seed_demo_data(resolved_db)

    app = FastAPI(title="SchedPay", version="1.0.0")
    app.state.fault_mode = fault_mode or os.getenv("SCHEDPAY_FAULT_MODE", "none")

    def current_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Authentication required")
        token = authorization.split(" ", 1)[1].strip()
        user = get_session_user(resolved_db, token)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid or expired session token")
        user["_token"] = token
        return user

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return UI_HTML

    @app.get("/health")
    def health() -> dict[str, Any]:
        with get_conn(resolved_db) as conn:
            conn.execute("SELECT 1").fetchone()
        return {"status": "ok", "service": "schedpay", "fault_mode": app.state.fault_mode}

    @app.post("/api/register", status_code=201)
    def register(body: RegisterRequest) -> dict[str, Any]:
        try:
            return register_user(resolved_db, body.username.strip(), body.email.strip(), body.password)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/login")
    def login(body: LoginRequest) -> dict[str, Any]:
        user = authenticate_user(resolved_db, body.username.strip(), body.password)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid username or password")
        token = create_session(resolved_db, user["username"])
        return {"token": token, "username": user["username"], "role": user["role"]}

    @app.post("/api/logout")
    def logout(user: dict[str, Any] = Depends(current_user)) -> dict[str, str]:
        delete_session(resolved_db, user["_token"])
        return {"status": "logged_out"}

    @app.get("/api/me")
    def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return {k: v for k, v in user.items() if k != "_token"}

    @app.get("/api/accounts")
    def accounts(
        account_id: str | None = None,
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        if account_id and account_id != user["account_id"]:
            raise HTTPException(status_code=403, detail="Access to another user's account is forbidden")
        return {
            "account_id": user["account_id"],
            "balance": user["balance"],
            "currency": user["currency"],
        }

    @app.post("/api/transfer")
    def transfer(
        body: TransferRequest,
        user: dict[str, Any] = Depends(current_user),
    ) -> Any:
        if app.state.fault_mode == "app_defect_500":
            return JSONResponse(
                status_code=500,
                content={"detail": "NullPointerException in TransferProcessor: feeSchedule is null"},
            )
        if app.state.fault_mode == "slow_timeout":
            time.sleep(2.5)
        try:
            return execute_transfer(
                resolved_db,
                user["username"],
                body.to_account.strip(),
                body.amount,
                body.memo,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/transactions")
    def transactions(
        search: str = "",
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        user: dict[str, Any] = Depends(current_user),
    ) -> dict[str, Any]:
        items = list_user_transactions(resolved_db, user["account_id"], search=search, limit=limit, offset=offset)
        return {"items": items, "count": len(items)}

    @app.post("/admin/fault-mode")
    def set_fault_mode(
        body: FaultModeRequest,
        x_admin_key: str | None = Header(default=None),
    ) -> dict[str, str]:
        expected = os.getenv("SCHEDPAY_ADMIN_KEY", "schedpay-admin-key")
        if x_admin_key != expected:
            raise HTTPException(status_code=403, detail="Forbidden")
        app.state.fault_mode = body.mode
        return {"fault_mode": app.state.fault_mode}

    return app


app = create_app()
