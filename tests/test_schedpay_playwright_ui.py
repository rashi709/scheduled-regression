"""Real Playwright Chromium browser E2E tests for SchedPay UI."""
from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import sync_playwright

from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture()
def live_schedpay_url(tmp_path):
    port = _free_port()
    app = create_app(db_path=tmp_path / "ui_schedpay.db", fault_mode="none")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10.0
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5.0)


def test_playwright_login_transfer_xss_safety_and_logout(live_schedpay_url):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(live_schedpay_url, wait_until="networkidle")

        # 1. Negative login check
        page.get_by_test_id("login-username").fill("alice")
        page.get_by_test_id("login-password").fill("wrong-password")
        page.get_by_test_id("login-submit").click()
        page.get_by_test_id("login-error").wait_for(state="visible")
        assert "Invalid username or password" in page.get_by_test_id("login-error").inner_text()

        # 2. Positive login + dashboard balance
        page.get_by_test_id("login-password").fill("AlicePass#2026")
        page.get_by_test_id("login-submit").click()
        page.get_by_test_id("dashboard-balance").wait_for(state="visible")
        assert page.get_by_test_id("account-id").inner_text() == "ACC-ALICE-01"
        assert page.get_by_test_id("dashboard-balance").inner_text() == "$5000.00"

        # 3. Valid transfer with UTF-8 + XSS payload rendered safely as text
        xss_memo = "<script>window.__xss=1</script> ₹125.50 ✓"
        page.get_by_test_id("transfer-to").fill("ACC-BOB-01")
        page.get_by_test_id("transfer-amount").fill("125.50")
        page.get_by_test_id("transfer-memo").fill(xss_memo)
        page.get_by_test_id("transfer-submit").click()

        page.wait_for_function("document.querySelector('[data-testid=\"dashboard-balance\"]').textContent === '$4874.50'")
        assert page.evaluate("window.__xss === undefined")
        assert "₹125.50 ✓" in page.get_by_test_id("tx-table").inner_text()

        # 4. Negative transfer (insufficient funds) shows error and keeps balance unchanged
        page.get_by_test_id("transfer-amount").fill("6000")
        page.get_by_test_id("transfer-submit").click()
        page.wait_for_function("document.querySelector('[data-testid=\"transfer-status\"]').textContent.includes('insufficient funds')")
        assert page.get_by_test_id("dashboard-balance").inner_text() == "$4874.50"

        # 5. Logout returns to login card
        page.get_by_test_id("logout-btn").click()
        page.get_by_test_id("login-submit").wait_for(state="visible")
        browser.close()
