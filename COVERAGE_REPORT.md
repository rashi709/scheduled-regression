# SchedPay & Scheduled-Regression QE Coverage Report

## 1. Execution Summary
- **Command:** `pytest --cov=app --cov-report=term-missing -v`
- **Python Path:** `.;C:\Users\Rashi\Documents\agentic-ai-QE\src`
- **Result:** **10 passed** in `27.02s`
- **Application Statement Coverage:** **100%** (`209` statements, `0` missed)

| Module | Statements | Missed | Coverage |
|---|---:|---:|---:|
| `app/__init__.py` | 0 | 0 | 100% |
| `app/db.py` | 112 | 0 | 100% |
| `app/main.py` | 97 | 0 | 100% |
| **TOTAL** | **209** | **0** | **100%** |

## 2. Test Suite Breakdown
### API, Database, Security & Boundary Tests (`tests/test_schedpay_api_db.py`)
1. `test_health_and_seeded_db` — Verifies `/health` and seeded SQLite users/accounts (`alice`, `bob`).
2. `test_registration_login_logout_and_security` — Registration validation, PBKDF2-HMAC-SHA256 login, logout/session invalidation, and SQL injection login attempts.
3. `test_account_isolation_and_transfer_boundaries` — Cross-user account isolation, `0 < amount <= 10000.00` bounds, self-transfer, insufficient funds, and missing recipient handling.
4. `test_transaction_search_pagination_and_sqli_safety` — Transaction filtering, pagination, and SQL injection safety on search queries.
5. `test_fault_modes_for_qe_defect_and_stuck_simulation` — `/admin/fault-mode` (`none`, `app_defect_500`, `slow_timeout`) for deterministic QE defect and timeout simulation.
6. `test_uncovered_branches_slow_timeout_and_db_guards` — Covers slow timeout path and database-level guard branches.

### Playwright Browser E2E (`tests/test_schedpay_playwright_ui.py`)
7. `test_playwright_login_transfer_xss_safety_and_logout` — Live Chromium run against `uvicorn` covering invalid login, valid login, UTF-8 + XSS-safe transfer rendering, insufficient funds error handling, and logout.

### Agentic QE Platform Workflow (`tests/test_qe_platform_workflow.py`)
8. `test_qe_platform_schedule_pack_and_overnight_window_edge_cases` — Validates schedule pack selection, disabled schedules, and overnight execution windows.
9. `test_qe_platform_stages_1_to_6_healing_escalation_and_utf8_report` — Exercises Stages 1–6, `CodeFixAgent`, `EscalationAgent` (ServiceNow/Teams payloads), `QualityGateAgent`, UTF-8 `ReportingAgent`, and `ScmClient` MR handling.
10. `test_qe_platform_r04_r05_scheduler_and_api_endpoints` — Verifies R04 `reap_stuck_runs` and R05 `/scheduler/status`, `/schedules/trend`, `/migrations/status`, and `/summaries/notify` endpoints.

## 3. Uncovered / External Scope (Not Exercised Live Here)
- **Live GitHub Actions runner execution:** `.github/workflows/scheduled-qe.yml` requires running inside GitHub Actions with `QE_API_URL` and `QE_API_KEY` repository secrets configured.
- **External SaaS / Integration endpoints:** Live ServiceNow, Microsoft Teams webhooks, GitLab scheduled pipelines, and AWS EventBridge delivery are validated via local/dry-run/mocked adapters rather than external production tenants.
