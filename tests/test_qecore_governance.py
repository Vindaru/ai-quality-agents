"""The spine: governance profiles, role reviews, send-back, baselines, usage and the ledger."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from qecore import ledger
from qecore.agents import AgentContext, AgentResult, agent
from qecore.governance import Governance, Review, required_roles
from qecore.model import Question, Requirement, TestCase, record_key, record_kind
from qecore.orchestrator import Orchestrator
from qecore.pipeline import Stage, load_pipeline
from qecore.store import Store

PY = sys.executable


@agent("test_designer")
def designer(ctx: AgentContext) -> AgentResult:
    """Stands in for Scribe: designs cases, says who authored them, and reads feedback."""
    rnd = len(ctx.feedback) + 1
    cases = [
        TestCase(id=f"TC-{i}", requirement_id="REQ-1", title=f"case {i}") for i in range(rnd + 2)
    ]
    ctx.progress(len(cases), len(cases))
    return AgentResult(
        passed=True,
        summary=f"{len(cases)} cases (round {rnd})",
        output={"feedback": ctx.feedback},
        author=ctx.params.get("author", ""),
        metrics={"p1_cases": float(ctx.params.get("p1", 0))},
        records=cases,
        tokens_in=1200,
        tokens_out=300,
        cost_usd=0.01,
        tool_calls={"read_requirements": 2, "write_cases": 1},
        tool_failures=1,
        work_done=len(cases),
        work_planned=len(cases) + 1,
    )


@agent("test_brief")
def brief(ctx: AgentContext) -> AgentResult:
    """Stands in for Brief: requirements with their source, and one open question."""
    return AgentResult(
        passed=True,
        summary="1 requirement, 1 question",
        records=[
            Requirement(id="REQ-1", title="Refund within 30 days", source="prd.md#refunds"),
            Question(id="Q-1", text="Calendar or working days?", requirement_ids=["REQ-1"]),
        ],
    )


def write(tmp: Path, stages: list[dict], governance: dict | None = None) -> Path:
    path = tmp / "governed.yaml"
    body = {"name": "governed", "stages": stages}
    if governance is not None:
        body["governance"] = governance
    path.write_text(yaml.safe_dump(body))
    return path


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "qe.db")


@pytest.fixture
def orch(store: Store) -> Orchestrator:
    return Orchestrator(store, use_langfuse_env=False)


def roles(profile: str, kind: str, risk: str = "medium", discipline: str = "qa", **metrics):
    return required_roles(
        Governance(profile=profile),
        Review(kind=kind, risk=risk, discipline=discipline, high_when=["p1_cases"]),
        metrics,
    )


# --- the profile table ----------------------------------------------------------------------------


def test_profiles_set_who_confirms_by_risk():
    assert roles("lean", "design", "medium") == ["owner"]
    assert roles("lean", "design", "high") == ["qa_lead"]
    assert roles("lean", "design", "high", "security") == ["security_lead"]
    assert roles("standard", "design", "low") == ["owner"]
    assert roles("standard", "design", "medium") == ["qa_lead"]
    assert roles("standard", "design", "high") == ["qa_lead", "security_lead"]
    assert roles("regulated", "design", "low") == ["qa_lead"]
    # P1 cases make the same stage high risk.
    assert roles("standard", "design", "medium", p1_cases=3) == ["qa_lead", "security_lead"]


def test_the_manager_reviews_the_release_gate_only():
    assert roles("lean", "release") == ["qa_lead"]
    assert roles("standard", "release") == ["qa_lead", "security_lead"]
    assert roles("strict", "release") == ["qa_lead", "security_lead", "qa_manager"]
    assert roles("strict", "design", "high") == ["qa_lead", "security_lead"]  # no manager
    assert roles("regulated", "release") == ["qa_lead", "security_lead", "qa_manager", "compliance"]
    assert roles("standard", "clarification") == ["product_owner"]
    assert roles("standard", "planning") == ["qa_lead", "security_lead"]
    assert roles("regulated", "handoff") == ["stakeholder", "uat", "compliance"]


def test_an_open_critical_security_finding_needs_the_security_lead_even_when_lean():
    assert roles("lean", "release") == ["qa_lead"]
    assert roles("lean", "release", ai_attacks_succeeded=1) == ["qa_lead", "security_lead"]


def test_overrides_and_stage_roles_replace_the_profile():
    gov = Governance(
        profile="lean",
        overrides={"design": {"high": ["qa_lead", "security_lead"]}, "release": ["qa_manager"]},
    )
    assert required_roles(gov, Review(kind="design", risk="high"), {}) == [
        "qa_lead",
        "security_lead",
    ]
    assert required_roles(gov, Review(kind="design", risk="low"), {}) == ["owner"]
    assert required_roles(gov, Review(kind="release"), {}) == ["qa_manager"]
    assert required_roles(gov, Review(kind="design", roles=["uat"]), {}) == ["uat"]


def test_bad_governance_is_refused_when_the_pipeline_loads(tmp_path):
    with pytest.raises(ValidationError, match="unknown role"):
        Governance(team={"cto": ["a@b.c"]})
    with pytest.raises(ValidationError, match="unknown review kind"):
        Governance(overrides={"deploy": ["qa_lead"]})
    with pytest.raises(ValidationError, match="cannot be turned off"):
        Governance(rules={"author_cannot_approve": False})
    with pytest.raises(ValidationError, match="either approval or review"):
        Stage(name="x", agent="command", approval={"prompt": "?"}, review={"kind": "design"})
    with pytest.raises(ValidationError, match="profile"):
        load_pipeline(write(tmp_path, [{"name": "a", "agent": "command"}], {"profile": "loose"}))


def test_new_records_have_kinds_and_keys():
    q = Question(id="Q-1", text="?")
    assert (record_kind(q), record_key(q)) == ("question", "Q-1")


# --- review gates in a run ------------------------------------------------------------------------


def design_pipeline(tmp_path: Path, profile: str = "standard", p1: int = 1) -> Path:
    return write(
        tmp_path,
        [
            {
                "name": "test-design",
                "agent": "test_designer",
                "params": {"author": "Sam", "p1": p1},
                "review": {"kind": "design", "risk": "medium", "high_when": ["p1_cases"]},
            },
            {"name": "next", "agent": "command", "params": {"cmd": [PY, "-c", "pass"]}},
        ],
        {"profile": profile},
    )


def test_a_high_risk_design_needs_both_leads_one_person_each(tmp_path, store, orch):
    run_id = orch.run(design_pipeline(tmp_path))
    gate = store.approval(run_id, "test-design")
    assert store.run(run_id)["status"] == "waiting_approval"
    assert gate["roles"] == ["qa_lead", "security_lead"]

    with pytest.raises(ValueError, match="say which role"):
        orch.decide(run_id, "test-design", approve=True, by="Ana")
    with pytest.raises(ValueError, match="author"):
        orch.decide(run_id, "test-design", approve=True, by="sam (cli, unverified)", role="qa_lead")
    with pytest.raises(ValueError, match="does not need"):
        orch.decide(run_id, "test-design", approve=True, by="Ana", role="qa_manager")

    assert orch.decide(run_id, "test-design", approve=True, by="Ana", role="qa_lead")
    assert not orch.decide(run_id, "test-design", approve=True, by="Bo", role="qa_lead")
    assert "security_lead" in store.run(run_id)["summary"]
    with pytest.raises(ValueError, match="one person, one role"):
        orch.decide(run_id, "test-design", approve=True, by="Ana (unverified)")
    # The only open role needs no --role.
    assert orch.decide(run_id, "test-design", approve=True, by="Bo")
    assert orch.advance(run_id) == "passed"
    assert store.approval(run_id, "test-design")["decided_by"] == "Ana, Bo"

    book = ledger.ledger(store, run_id, ["test-design", "next"])
    design = book["stages"][0]
    assert design["review"]["decisions"]["qa_lead"]["by"] == "Ana"
    assert design["handed_off"] and design["to"] == "next"
    assert design["handoff"]["records"] == {"test_case": 3}
    assert design["usage"]["tokens"] == 1500
    assert design["usage"]["tool_calls"] == {"read_requirements": 2, "write_cases": 1}
    assert design["usage"]["tool_failures"] == 1
    assert design["progress"] == {"percent": 75, "done": 3, "planned": 4}
    assert book["stages"][1]["usage"]["tool_calls"] == {Path(PY).name: 1}
    assert book["totals"]["stages_handed_off"] == 2 and book["waiting"] == []
    assert "test-design" in ledger.text(book)


def test_lean_low_risk_work_is_confirmed_by_its_owner(tmp_path, store, orch):
    run_id = orch.run(design_pipeline(tmp_path, profile="lean", p1=0))
    assert store.approval(run_id, "test-design")["roles"] == ["owner"]
    assert orch.decide(run_id, "test-design", approve=True, by="Lee")
    assert orch.advance(run_id) == "passed"


def test_sent_back_work_runs_again_with_the_comments(tmp_path, store, orch):
    run_id = orch.run(design_pipeline(tmp_path, p1=0))  # medium: the QA Lead
    with pytest.raises(ValueError, match="what to change"):
        orch.decide(run_id, "test-design", approve=False, by="Ana", send_back=True)
    assert orch.decide(
        run_id,
        "test-design",
        approve=False,
        by="Ana",
        note="add the 31-day case",
        send_back=True,
    )
    assert orch.advance(run_id) == "waiting_approval"
    gate = store.approval(run_id, "test-design")
    assert gate["round"] == 2 and gate["status"] == "pending"
    task = store.last_task(run_id, "test-design")
    assert task["attempt"] == 2 and task["summary"] == "4 cases (round 2)"
    assert task["output"]["feedback"][0]["note"] == "add the 31-day case"
    assert len(store.records(run_id, "test_case")) == 4  # the new round replaced the old cases

    # Round 2 is a fresh decision: Ana may confirm the reworked cases.
    assert orch.decide(run_id, "test-design", approve=True, by="Ana")
    assert orch.advance(run_id) == "passed"
    assert [r["decision"] for r in store.reviews(run_id, "test-design")] == [
        "sent_back",
        "approved",
    ]
    assert ledger.ledger(store, run_id)["stages"][0]["sent_back"] == 1


def test_a_rejection_ends_the_run(tmp_path, store, orch):
    run_id = orch.run(design_pipeline(tmp_path, p1=0))
    assert orch.decide(run_id, "test-design", approve=False, by="Ana", note="wrong scope")
    assert store.run(run_id)["status"] == "rejected"


def test_a_confirmed_clarification_makes_the_requirements_baseline(tmp_path, store, orch):
    path = write(
        tmp_path,
        [{"name": "clarify", "agent": "test_brief", "review": {"kind": "clarification"}}],
    )
    run_id = orch.run(path)
    assert store.approval(run_id, "clarify")["roles"] == ["product_owner"]
    assert orch.decide(run_id, "clarify", approve=True, by="Priya")
    baseline = [e for e in store.events(run_id) if e["kind"] == "baseline.created"]
    assert list(baseline[0]["data"]["requirements"]) == ["REQ-1"]
    assert [q["id"] for q in store.records(run_id, "question")] == ["Q-1"]


def test_plain_approval_gates_can_send_work_back_too(tmp_path, store, orch):
    path = write(
        tmp_path,
        [
            {
                "name": "gate",
                "agent": "command",
                "params": {"cmd": [PY, "-c", "pass"]},
                "approval": {"prompt": "ok?"},
            }
        ],
    )
    run_id = orch.run(path)
    assert orch.decide(run_id, "gate", approve=False, by="Dana", note="rerun", send_back=True)
    assert orch.advance(run_id) == "waiting_approval"
    assert store.approval(run_id, "gate")["round"] == 2


# --- the dashboard ------------------------------------------------------------------------------


def test_dashboard_checks_the_role_holder_and_shows_the_ledger(tmp_path, store, orch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from qecore.auth import AuthConfig
    from qecore.dashboard import create_app

    secret = "s" * 20
    folder = tmp_path / "pipelines"
    folder.mkdir()
    path = write(
        folder,
        [
            {
                "name": "test-design",
                "agent": "test_designer",
                "params": {"author": "sam@example.com"},
                "review": {"kind": "design", "risk": "high"},
            }
        ],
        {"team": {"qa_lead": ["ana@example.com"], "security_lead": ["group:security"]}},
    )
    client = TestClient(
        create_app(store, folder, orch, background=False, auth=AuthConfig("proxy", secret))
    )

    def who(user: str, groups: str = "") -> dict[str, str]:
        return {
            "X-QE-Proxy-Secret": secret,
            "X-Forwarded-Email": user,
            "X-Forwarded-Groups": groups,
        }

    run_id = client.post("/api/runs", json={"pipeline": path.name}, headers=who("ana@example.com"))
    run_id = run_id.json()["run_id"]
    queue = client.get("/api/approvals", headers=who("ana@example.com")).json()
    assert queue[0]["waiting_for"] == ["qa_lead", "security_lead"]
    url = f"/api/runs/{run_id}/approvals/test-design"
    assert (
        client.post(url, json={"approve": True}, headers=who("ana@example.com")).status_code == 422
    )
    body = {"approve": True, "role": "qa_lead"}
    assert client.post(url, json=body, headers=who("bo@example.com")).status_code == 403
    assert client.post(url, json=body, headers=who("ana@example.com")).status_code == 200
    # Ana is in the security group too, but one person fills one role per gate.
    sec = {"approve": True, "role": "security_lead"}
    resp = client.post(url, json=sec, headers=who("ana@example.com", "security"))
    assert resp.status_code == 409 and "one role" in resp.json()["detail"]
    assert client.post(url, json=sec, headers=who("sam@example.com", "security")).status_code == 409
    assert client.post(url, json=sec, headers=who("kim@example.com", "security")).status_code == 200

    detail = client.get(f"/api/runs/{run_id}", headers=who("ana@example.com")).json()
    assert detail["run"]["status"] == "passed"
    assert detail["governance"]["profile"] == "standard"
    stage = detail["ledger"]["stages"][0]
    assert stage["review"]["decisions"]["security_lead"]["by"] == "kim@example.com"
    assert (
        client.get(f"/api/runs/{run_id}/ledger", headers=who("ana@example.com")).json()["totals"][
            "tokens"
        ]
        == 1500
    )
