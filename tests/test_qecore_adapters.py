"""Phase 1: records, traceability, the CareFlow and eval adapters, and conditional review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from qecore import traceability
from qecore.agents import AgentContext, AgentResult, agent
from qecore.agents.careflow import careflow_agent, fingerprint
from qecore.agents.evals import to_result
from qecore.guard import SensitiveDataGuard
from qecore.model import Defect, Requirement, TestCase, TestResult
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.store import Store


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "qe.db")


def ctx(root: Path, **params) -> AgentContext:
    pack = load_pack("healthcare")
    return AgentContext(
        "run",
        "stage",
        {"root": str(root), "run": False, **params},
        root,
        {},
        {},
        pack,
        SensitiveDataGuard(pack.sensitive_patterns),
    )


def records_of(items: list) -> callable:
    rows = [{**i.model_dump(), "_kind": k} for k, i in items]
    return lambda kind: [r for r in rows if r["_kind"] == kind]


# --- traceability ---------------------------------------------------------------------------------


def test_traceability_reports_only_what_the_records_can_measure():
    req = ("requirement", Requirement(id="REQ-1", title="a", priority="P1"))
    untested = ("requirement", Requirement(id="REQ-2", title="b"))
    assert traceability.build(records_of([req]))["metrics"] == {}  # no cases: nothing measured

    case = ("test_case", TestCase(id="TC-1", requirement_id="REQ-1", title="t", priority="P1"))
    planned = traceability.build(records_of([req, untested, case]))
    assert planned["metrics"] == {"requirements_without_tests": 1, "test_cases": 1}
    assert {r["id"]: r["state"] for r in planned["requirements"]} == {
        "REQ-1": "planned",
        "REQ-2": "no tests",
    }

    other = ("test_case", TestCase(id="TC-2", requirement_id="REQ-1", title="u", priority="P1"))
    result = ("test_result", TestResult(test_id="TC-2", status="passed"))
    ran = traceability.build(records_of([req, case, other, result]))
    assert ran["metrics"]["p1_tests_failing"] == 1  # TC-1 never ran: a P1 case is unproven
    assert ran["requirements"][0]["state"] == "partly run"


def test_traceability_keeps_the_worst_result_and_attaches_defects():
    items = [
        ("requirement", Requirement(id="REQ-1", title="a", priority="P1")),
        ("test_case", TestCase(id="TC-1", requirement_id="REQ-1", title="t", priority="P1")),
        ("test_result", TestResult(test_id="TC-1", status="passed", project="chromium")),
        ("test_result", TestResult(test_id="TC-1", status="failed", project="mobile")),
        (
            "defect",
            Defect(fingerprint="f", title="bug", category="product-defect", requirement_id="REQ-1"),
        ),
    ]
    row = traceability.build(records_of(items))["requirements"][0]
    assert row["cases"][0]["result"] == "failed" and row["state"] == "failing"
    assert row["defects"][0]["title"] == "bug"


# --- CareFlow adapter -----------------------------------------------------------------------------


def write(root: Path, rel: str, data) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_plan_becomes_requirements_and_test_cases(tmp_path):
    write(
        tmp_path,
        ".qe/plan.json",
        {
            "requirements": [
                {
                    "id": "REQ-1",
                    "title": "Submit",
                    "priority": "P1",
                    "criteria": [{"id": "AC-1.1", "text": "x"}],
                    "rules": [],
                }
            ],
            "cases": [
                {
                    "id": "TC-1-01",
                    "requirement": "REQ-1",
                    "priority": "P1",
                    "kind": "acceptance",
                    "title": "a",
                    "source": "AC-1.1",
                    "origin": "rule-engine",
                },
                {
                    "id": "TC-1-02",
                    "requirement": "REQ-1",
                    "priority": "P2",
                    "kind": "boundary",
                    "title": "b",
                    "source": "RULE",
                    "origin": "llm",
                },
            ],
        },
    )
    result = careflow_agent(ctx(tmp_path, step="plan"))
    kinds = [type(r).__name__ for r in result.records]
    assert kinds == ["Requirement", "TestCase", "TestCase"]
    assert result.metrics == {"llm_drafted_cases": 1} and "review them" in result.summary


def test_playwright_results_merge_across_projects_and_mask_messages(tmp_path):
    def test(project, status, message=""):
        error = {"message": message} if message else None
        return {
            "projectName": project,
            "status": status,
            "results": [{"status": "passed", "duration": 5, "error": error}],
        }

    write(
        tmp_path,
        "reports/qe/playwright-results.json",
        {
            "suites": [
                {
                    "suites": [
                        {
                            "specs": [
                                {
                                    "title": "TC-7-01 approves",
                                    "tests": [
                                        test("chromium", "expected"),
                                        test(
                                            "mobile",
                                            "unexpected",
                                            "\x1b[31mExpected member MBR-123456\x1b[0m\nmore",
                                        ),
                                    ],
                                },
                                {"title": "sign in", "tests": [test("setup", "expected")]},
                            ]
                        }
                    ]
                }
            ],
            "stats": {},
        },
    )
    result = careflow_agent(ctx(tmp_path, step="run"))
    [only] = result.records  # the setup test is counted but not traced
    assert only.status == "failed" and only.project == "chromium, mobile"
    assert only.requirement_id == "REQ-7" and only.message == "Expected member [MEMBER_ID] · more"
    assert result.metrics["tests_passed"] == 2 and result.metrics["tests_failed"] == 1


def test_triage_gives_one_defect_per_root_cause(tmp_path):
    failure = {
        "category": "product-defect",
        "requirement": "REQ-2",
        "title": "t",
        "evidence": 'expected "approved", received "denied"',
        "action": "not healed",
    }
    env = {**failure, "category": "environment", "evidence": "ECONNREFUSED 127.0.0.1:5433"}
    write(tmp_path, ".qe/medic.json", {"failures": [failure, dict(failure), env], "heals": []})
    result = careflow_agent(ctx(tmp_path, step="triage"))
    assert len(result.records) == 2
    assert result.metrics["product_defects"] == 1 and result.metrics["unexplained_failures"] == 1
    assert not result.passed  # an environment failure means the run proves nothing yet
    assert fingerprint("a", "port 5433") == fingerprint("a", "port 5434")


def test_careflow_refuses_unknown_steps_and_environment_variables(tmp_path):
    with pytest.raises(ValueError, match="step must be one of"):
        careflow_agent(ctx(tmp_path, step="deploy"))
    with pytest.raises(ValueError, match="env may not set PATH"):
        careflow_agent(ctx(tmp_path, step="plan", run=True, env={"PATH": "/tmp"}))


def test_a_missing_file_says_which_step_did_not_run(tmp_path):
    with pytest.raises(FileNotFoundError, match="did the step run"):
        careflow_agent(ctx(tmp_path, step="specs"))


# --- eval adapter ---------------------------------------------------------------------------------


def test_eval_gate_rows_become_traceable_cases_and_pack_metrics():
    suites = {"safety": {"metrics": {"phi_leak_count": 0, "phi_in_prompt_count": 2}}}
    rows = [
        {
            "suite": "safety",
            "metric": "phi_leak_count",
            "value": 0,
            "bound": {"max": 0},
            "passed": True,
        },
        {
            "suite": "rag",
            "metric": "faithfulness",
            "value": 0.7,
            "bound": {"min": 0.9},
            "passed": False,
        },
    ]
    result = to_result(suites, rows, "mock")
    kinds = [type(r).__name__ for r in result.records]
    assert kinds.count("Requirement") == 2 and kinds.count("TestCase") == 2
    assert kinds.count("Defect") == 1 and not result.passed
    assert result.metrics["sensitive_data_leaks"] == 0 and result.metrics["phi_in_prompts"] == 2
    assert result.metrics["product_defects"] == 1


# --- orchestrator: records and conditional review -------------------------------------------------


ATTEMPTS: list[int] = []


@agent("test_recorder")
def recorder(ctx: AgentContext) -> AgentResult:
    ATTEMPTS.append(1)
    first = len(ATTEMPTS) == 1
    cases = [
        TestCase(id=f"TC-{i}", requirement_id="REQ-1", title="member MBR-111111")
        for i in range(3 if first else 1)
    ]
    return AgentResult(
        passed=not first,
        summary="ok",
        records=cases,
        metrics={"to_review": float(ctx.params.get("review", 0))},
    )


def pipeline(tmp: Path, stages: list[dict]) -> Path:
    path = tmp / "p.yaml"
    path.write_text(yaml.safe_dump({"name": "p", "pack": "healthcare", "stages": stages}))
    return path


def test_a_retry_replaces_the_records_of_the_failed_attempt(tmp_path, store):
    ATTEMPTS.clear()
    run_id = Orchestrator(store, use_langfuse_env=False).run(
        pipeline(tmp_path, [{"name": "design", "agent": "test_recorder", "retries": 1}])
    )
    stored = store.records(run_id, "test_case")
    assert [r["id"] for r in stored] == ["TC-0"]  # not TC-0..2 from attempt 1
    assert stored[0]["title"] == "member [MEMBER_ID]"  # masked before storage


@pytest.mark.parametrize("review, expected", [(0, "passed"), (2, "waiting_approval")])
def test_a_conditional_gate_asks_only_when_there_is_something_to_review(
    tmp_path, store, review, expected
):
    ATTEMPTS[:] = [1]  # make the recorder pass first time
    stage = {
        "name": "triage",
        "agent": "test_recorder",
        "params": {"review": review},
        "approval": {"prompt": "check heals", "when": "to_review"},
    }
    run_id = Orchestrator(store, use_langfuse_env=False).run(pipeline(tmp_path, [stage]))
    assert store.run(run_id)["status"] == expected


def test_dashboard_shows_the_records_a_gate_is_approving(tmp_path, store):
    pytest.importorskip("fastapi", reason='the dashboard is the optional "platform" extra')
    from fastapi.testclient import TestClient

    from qecore.dashboard import create_app

    ATTEMPTS[:] = [1]
    folder = tmp_path / "pipelines"
    folder.mkdir()
    pipeline(
        folder,
        [{"name": "design", "agent": "test_recorder", "approval": {"prompt": "approve the plan"}}],
    )
    orch = Orchestrator(store, use_langfuse_env=False)
    client = TestClient(create_app(store, folder, orch, background=False))
    run_id = client.post("/api/runs", json={"pipeline": "p.yaml"}).json()["run_id"]
    detail = client.get(f"/api/runs/{run_id}").json()
    assert [r["id"] for r in detail["gate_records"]] == ["TC-0"]
    assert detail["traceability"]["totals"]["test_cases"] == 1
    assert detail["records"] == {"design": {"test_case": 1}}
    assert len(client.get(f"/api/runs/{run_id}/records?kind=test_case").json()) == 1
