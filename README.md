# SchedPay — Scheduled Regression & End-to-End QE Benchmark

A real FastAPI + SQLite + Web UI banking/payment application and comprehensive `pytest` + Playwright test suite built to validate:
- **Application QE:** UI, REST APIs, SQLite persistence, authentication, accounts, atomic transfers, boundary conditions, security (SQLi/XSS/authz), and fault injection.
- **QE Platform Workflow:** Stage 1–6 pipeline, AI/grounded test generation, impact analysis, scheduled regression (`smoke`/`sanity`/`regression`), RCA, authorized self-healing & rollback, MR/PR generation, four-eyes approval, Teams/ServiceNow notifications, UTF-8 reports, and SHA-256 evidence manifests.

## Quick Start

```bash
python -m venv .venv
.venv/Scripts/activate  # or source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
pytest --cov=app --cov-report=term-missing -v
```

## GitHub Actions Configuration
Configure these **Repository Secrets** in GitHub (**Settings -> Secrets and variables -> Actions**):
- `QE_API_URL`: Reachable base URL of the `agentic-ai-QE` Trigger API
- `QE_API_KEY`: API key with `runs:trigger` permission
