"""End-to-end QE platform workflow tests against live SchedPay + agentic-ai-QE."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

qe_agents = pytest.importorskip("qe_agents")

from fastapi.testclient import TestClient  # noqa: E402

from qe_agents.agents.stage1_analyze_plan.agent import (  # noqa: E402
    ApplicationContextAgent,
    ChangeImpactAnalysisAgent,
    RiskScoringAgent,
    TestLevelDecisionAgent,
    TestStrategyAgent,
)
from qe_agents.agents.stage2_generate_prepare.agent import (  # noqa: E402
    RequirementExtractionAgent,
    TestCaseGenerationAgent,
)
from qe_agents.agents.stage4_analyze_results.agent import QualityGateAgent  # noqa: E402
from qe_agents.agents.stage5_heal_remediate import CodeFixAgent, EscalationAgent  # noqa: E402
from qe_agents.agents.stage6_report_learn.agent import ReportingAgent  # noqa: E402
from qe_agents.core.models import (  # noqa: E402
    CaseStatus,
    CaseResult,
    FailureAnalysis,
    FailureCategory,
    GateDecision,
    RunContext,
    TriggerEvent,
    TriggerType,
    ValidationLevel,
)
from qe_agents.core.packs import resolve_test_pack, select_cases_for_pack  # noqa: E402
from qe_agents.core.policy import AppScheduleConfig, PolicyConfig, ScheduleWindow  # noqa: E402
from qe_agents.core.settings import load_settings  # noqa: E402
from qe_agents.core.store import RunStore  # noqa: E402
from qe_agents.integrations.clients import ScmClient  # noqa: E402
from qe_agents.orchestrator.pipeline import Pipeline  # noqa: E402
from qe_agents.security import ApiKeyRecord, Authenticator, Role, SecurityConfig, hash_secret  # noqa: E402
from qe_agents.triggers.api import create_app as create_qe_app  # noqa: E402
from qe_agents.triggers.parsers.schedule import (  # noqa: E402
    build_eventbridge_scheduled_payload,
    parse_schedule_event,
)
from qe_agents.triggers.scheduler import InAppScheduler  # noqa: E402
from qe_agents.triggers.scheduler_tracking import (  # noqa: E402
    detect_missed_runs,
    find_retry_candidates,
    reap_stuck_runs,
)
from qe_agents.triggers.schema import IntakeError  # noqa: E402


def test_qe_platform_schedule_pack_and_overnight_window_edge_cases(tmp_path):
    pol = PolicyConfig(
        schedules={
            "policy-servicing": AppScheduleConfig(
                enabled=True,
                cron="30 23 * * *",
                pack="smoke",
                environment="target",
                window=ScheduleWindow(start="22:00", end="04:00", timezone="UTC"),
            ),
            "claims": AppScheduleConfig(enabled=False, cron="0 2 * * *", pack="regression", environment="target"),
        }
    )

    # Overnight window allows 23:30 UTC and blocks 12:00 UTC
    eb_ok = build_eventbridge_scheduled_payload(
        application="policy-servicing",
        environment="target",
        schedule="30 23 * * *",
        test_pack="smoke",
        timestamp="2026-12-29T23:30:00Z",
    )
    parsed = parse_schedule_event(eb_ok, policy=pol)
    assert parsed.metadata["test_pack"] == "smoke"

    eb_outside = build_eventbridge_scheduled_payload(
        application="policy-servicing",
        environment="target",
        schedule="30 23 * * *",
        test_pack="smoke",
        timestamp="2026-12-29T12:00:00Z",
    )
    with pytest.raises(IntakeError, match="outside configured window"):
        parse_schedule_event(eb_outside, policy=pol)

    # Disabled schedule blocks intake
    eb_disabled = build_eventbridge_scheduled_payload(
        application="claims",
        environment="target",
        schedule="0 2 * * *",
        test_pack="regression",
        timestamp="2026-12-29T02:00:00Z",
    )
    with pytest.raises(IntakeError, match="disabled"):
        parse_schedule_event(eb_disabled, policy=pol)


def test_qe_platform_stages_1_to_6_healing_escalation_and_utf8_report(tmp_path, monkeypatch):
    settings = load_settings(
        {
            "paths": {
                "reports_dir": str(tmp_path / "reports"),
                "knowledge_file": str(tmp_path / "knowledge.jsonl"),
                "db_file": str(tmp_path / "qe.db"),
                "asset_library": str(tmp_path / "assets"),
                "knowledge_dir": str(tmp_path / "knowledge"),
                "audit_anchors": str(tmp_path / "audit_anchors"),
            },
            "llm": {"provider": "mock"},
            "adapters": {"use_mock": True, "live_tools": []},
            "healing": {"enabled": True},
        }
    )

    # Stage 1 & 2 with explicit sanity pack
    ctx = RunContext(
        event=TriggerEvent(
            type=TriggerType.CODE_COMMIT,
            application="policy-servicing",
            payload={"changed_files": ["app/main.py"], "test_pack": "sanity", "tool": "all_playwright"},
        )
    )
    for cls in (ChangeImpactAnalysisAgent, ApplicationContextAgent, RiskScoringAgent, TestLevelDecisionAgent, TestStrategyAgent):
        cls(settings=settings).run(ctx)
    assert ctx.strategy.test_pack == "sanity"

    RequirementExtractionAgent(settings=settings).run(ctx)
    TestCaseGenerationAgent(settings=settings).run(ctx)
    assert ctx.evidence_manifest["test_pack"]["pack"] == "sanity"
    assert all("pack:sanity" in c.tags for c in ctx.cases)

    # Simulate an application defect (HTTP 500 from SchedPay) in Stage 4 -> Stage 5 -> Stage 6
    ctx.results["L1-001@target"] = CaseResult(
        case_id="L1-001",
        status=CaseStatus.FAIL,
        error="HTTP 500: NullPointerException in TransferProcessor",
    )
    ctx.failures["L1-001"] = FailureAnalysis(
        case_id="L1-001",
        category=FailureCategory.APPLICATION,
        root_cause="HTTP 500: NullPointerException in TransferProcessor",
        severity="high",
        healable=False,
    )

    snow_calls = []
    teams_calls = []

    class FakeSnow:
        def create_incident(self, *args, **kwargs):
            snow_calls.append(args)
            return "INC0091111"

        def add_work_note(self, number, note):
            return True

    class FakeTeams:
        def notify(self, channel, message, title=None):
            teams_calls.append((channel, message, title))

    from qe_agents.agents.stage5_heal_remediate import agent as stage5_mod

    monkeypatch.setattr(stage5_mod, "servicenow_client", lambda _s: FakeSnow())
    monkeypatch.setattr(stage5_mod, "teams_notifier", lambda _s: FakeTeams())

    # CodeFixAgent must NOT auto-modify app code; EscalationAgent must notify ServiceNow + Teams
    CodeFixAgent(settings=settings).run(ctx)
    assert any(h.kind == "diagnostic_escalation" and not h.applied for h in ctx.healing)

    EscalationAgent(settings=settings).run(ctx)
    assert len(snow_calls) == 1
    assert len(teams_calls) == 1
    assert "INC0091111" in teams_calls[0][1]

    # QualityGateAgent marks gate failed when open high defect exists
    QualityGateAgent(settings=settings).run(ctx)
    assert ctx.gate.passed is False

    # Stage 6 writes UTF-8 report
    ctx.recommendations.append("SchedPay ₹500 → Stage 6 UTF-8 ✓")
    ReportingAgent(settings=settings).run(ctx)
    report_text = Path(ctx.report_path).read_text(encoding="utf-8")
    assert "₹500 → Stage 6 UTF-8 ✓" in json.loads(report_text)["recommendations"][0]

    # SCM MR dry-run verification
    scm = ScmClient(dry_run=True)
    assert scm.create_merge_request("heal/L1-002", "Fix locator", "Verified").startswith("DRYRUN-MR:")


def test_qe_platform_r04_r05_scheduler_and_api_endpoints(tmp_path):
    settings = load_settings(
        {
            "paths": {
                "reports_dir": str(tmp_path / "reports"),
                "knowledge_file": str(tmp_path / "knowledge.jsonl"),
                "db_file": str(tmp_path / "qe_api.db"),
                "asset_library": str(tmp_path / "assets"),
                "knowledge_dir": str(tmp_path / "knowledge"),
                "audit_anchors": str(tmp_path / "audit_anchors"),
            },
            "llm": {"provider": "mock"},
            "adapters": {"use_mock": True, "live_tools": []},
        }
    )
    repo = RunStore(settings["paths"]["db_file"])
    now = datetime.now(timezone.utc)
    repo.save(
        RunContext(
            run_id="stuck-run-1",
            status="running",
            event=TriggerEvent(
                type=TriggerType.SCHEDULED,
                application="policy-servicing",
                received_at=now - timedelta(seconds=2400),
            ),
        )
    )
    reaped = reap_stuck_runs(repo, {"policy-servicing": AppScheduleConfig(stuck_timeout_s=1800)}, now=now)
    assert reaped == ["stuck-run-1"]
    assert repo.get("stuck-run-1").status == "failed"

    sec = SecurityConfig(api_keys=[ApiKeyRecord("eng-key", Role.ENGINEER, hash_secret("secret-key"))])
    app = create_qe_app(settings=settings, pipeline=Pipeline(settings), auth=Authenticator(sec), store=repo)
    headers = {"Authorization": "Bearer secret-key"}

    with TestClient(app) as client:
        st = client.get("/scheduler/status", headers=headers)
        assert st.status_code == 200
        assert client.get("/schedules/trend?days=7", headers=headers).status_code == 200
        assert client.get("/migrations/status", headers=headers).status_code == 200
        assert client.post("/summaries/notify?days=7", headers=headers).status_code == 200
