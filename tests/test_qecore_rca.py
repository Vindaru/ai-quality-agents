"""Phase 3: root cause analysis over run history, and the release risk score."""

from __future__ import annotations

from pathlib import Path

import yaml

from qecore.agents import AgentResult, agent
from qecore.agents.rca import analyse, group, signature
from qecore.agents.risk import DEFAULT_WEIGHTS, factors, score
from qecore.model import Defect, TestResult
from qecore.orchestrator import Orchestrator
from qecore.store import Store


def res(test_id: str, status: str, message: str = "", req: str = "REQ-1") -> dict:
    return {"test_id": test_id, "status": status, "message": message, "requirement_id": req}


def test_signatures_ignore_what_changes_between_runs():
    a = signature(
        "Timeout 5000ms exceeded at /app/src/claims.ts:41 for id "
        "3f2a9c1e-77aa-4b1c-9d0e-1234567890ab"
    )
    b = signature(
        "Timeout 30000ms exceeded at /app/src/claims.ts:97 for id "
        "0b1c2d3e-0000-4b1c-9d0e-ba9876543210"
    )
    assert a == b == "Timeout <n>ms exceeded at <path> for id <id>"


def test_different_wrong_values_are_different_causes():
    groups = group(
        [
            res("T1", "failed", 'expected "approved", received "denied"'),
            res("T2", "failed", 'expected "approved", received "denied"'),
            res("T3", "failed", 'expected "approved", received "pending"'),
        ]
    )
    assert sorted(len(g["results"]) for g in groups) == [1, 2]


HISTORY = [  # newest run first, as the store returns it
    {**res("TC-NEW", "passed"), "_run": "run_2"},
    {**res("TC-OLD", "failed", "expected 3 rows, got 2"), "_run": "run_2"},
    {**res("TC-FLIP", "passed"), "_run": "run_2"},
    {**res("TC-NEW", "passed"), "_run": "run_1"},
    {**res("TC-OLD", "failed", "expected 3 rows, got 2"), "_run": "run_1"},
    {**res("TC-FLIP", "failed", "element not visible"), "_run": "run_1"},
    {**res("TC-OLD", "passed"), "_run": "run_0"},
]


def test_history_says_whether_a_failure_is_new_known_flaky_or_infrastructure():
    now = [
        res("TC-NEW", "failed", 'expected "approved", received "denied"', "REQ-102"),
        res("TC-OLD", "failed", "expected 4 rows, got 2"),
        res("TC-FLIP", "failed", "element not visible after 5000ms"),
        res("TC-DB", "failed", "connect ECONNREFUSED 127.0.0.1:5433"),
        res("TC-OK", "passed"),
    ]
    cases = {"TC-NEW": {"title": "reviewer approves a prior authorization request"}}
    changed = ["web/src/claims/approve.ts", "docs/README.md", "web/src/authorization/review.ts"]
    defects = [
        {"requirement_id": "REQ-102", "category": "product-defect", "tracker_key": "CARE-105"}
    ]
    causes = {c["tests"][0]: c for c in analyse(now, cases, defects, HISTORY, changed)}

    new = causes["TC-NEW"]
    assert new["verdict"] == "new" and new["tracker"] == ["CARE-105"]
    assert {s["file"] for s in new["suspects"]} == {
        "web/src/claims/approve.ts",
        "web/src/authorization/review.ts",
    }  # never the README
    assert new["suspects"][0]["file"] in new["next_step"]

    old = causes["TC-OLD"]
    assert (old["verdict"], old["since"], old["failing_runs"]) == ("recurring", "run_1", 2)
    assert old["suspects"] == []  # a known failure is not blamed on this change

    assert causes["TC-FLIP"]["verdict"] == "flaky" and causes["TC-FLIP"]["flips"] == 2
    assert causes["TC-DB"]["verdict"] == "environment"


FAILS = {"now": "passed"}


@agent("test_suite_run")
def suite_agent(ctx) -> AgentResult:
    status = FAILS["now"]
    metrics = {"product_defects": 1.0 if status == "failed" else 0.0}
    return AgentResult(
        True,
        status,
        metrics=metrics,
        records=[
            TestResult(
                test_id="TC-1",
                status=status,
                requirement_id="REQ-7",
                message="" if status == "passed" else "expected 200, got 500",
            ),
            TestResult(test_id="TC-2", status="passed", requirement_id="REQ-7"),
        ]
        + (
            [
                Defect(
                    fingerprint="f1", title="500", category="product-defect", requirement_id="REQ-7"
                )
            ]
            if status == "failed"
            else []
        ),
    )


def test_root_cause_and_risk_use_earlier_runs_of_the_same_pipeline(tmp_path: Path):
    path = tmp_path / "p.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "p",
                "pack": "healthcare",
                "stages": [
                    {"name": "tests", "agent": "test_suite_run"},
                    {"name": "rca", "agent": "root_cause"},
                    {"name": "risk", "agent": "release_risk"},
                    {"name": "release", "agent": "release_readiness"},
                ],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    FAILS["now"] = "passed"
    orch.run(path)
    FAILS["now"] = "failed"
    first_fail = orch.run(path)
    second_fail = orch.run(path)

    def stage(run_id, name):
        return next(t for t in store.tasks(run_id) if t["stage"] == name)

    rca = stage(first_fail, "rca")["output"]["root_causes"]
    assert [c["verdict"] for c in rca] == ["new"] and rca[0]["triage"] == ["product-defect"]
    again = stage(second_fail, "rca")["output"]["root_causes"][0]
    assert (again["verdict"], again["since"]) == ("recurring", first_fail)

    risk = stage(second_fail, "risk")["output"]["risk"]
    names = {f["factor"]: f for f in risk["factors"]}
    assert names["failing_tests"]["value"] == 1.0  # 1 of 2 failing
    assert names["track_record"]["why"] == "1 of the last 2 runs failed"
    assert "security" in risk["not_measured"] and risk["confidence"] < 1


def test_risk_is_a_weighted_average_of_what_was_measured():
    found = factors(
        metrics={
            "open_security_findings_high": 0,
            "security_findings_medium": 2,
            "requirements_without_tests": 1,
            "requirements": 4,
        },
        shield={
            "changed_files": ["a.py"] * 10,
            "changed_lines": 500,
            "review": [{"area": "auth or permissions"}, {"area": "dependencies"}],
        },
        rca={"root_causes": []},
        results=[res("T1", "passed")] * 20,
        past_runs=[{"status": "passed", "verdict": "GO"}] * 4,
        unmeasured=(0, 7),
    )
    result = score(found, DEFAULT_WEIGHTS)
    by = {f["factor"]: f for f in result["factors"]}
    assert by["security"]["value"] == 0.5 and by["sensitive_areas"]["value"] == 0.5
    assert by["coverage_gaps"]["why"] == "1 requirements without tests"
    assert result["not_measured"] == ["ai_quality"]
    assert result["score"] == round(sum(f["points"] for f in result["factors"]))
    assert result["level"] == "low" and result["factors"][0]["factor"] == "security"

    heavier = score(found, {**DEFAULT_WEIGHTS, "security": 10})
    assert heavier["score"] > result["score"]  # a pack can make security count for more
