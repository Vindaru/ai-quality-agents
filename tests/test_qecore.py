"""The QE platform core: packs, guard, agents, orchestrator, tracing and the dashboard API."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from qecore.agents import AgentContext
from qecore.agents.builtin import parse_requirement, release_readiness_agent
from qecore.guard import SensitiveDataGuard
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.store import Store

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def write_pipeline(
    tmp: Path, stages: list[dict], pack: str = "generic", name: str = "pipeline.yaml"
) -> Path:
    path = tmp / name
    path.write_text(yaml.safe_dump({"name": "test-pipeline", "pack": pack, "stages": stages}))
    return path


def py(name: str, code: str, **extra) -> dict:
    """A command stage that runs a short Python snippet."""
    return {"name": name, "agent": "command", "params": {"cmd": [PY, "-c", code]}, **extra}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "qe.db")


@pytest.fixture
def orch(store: Store) -> Orchestrator:
    return Orchestrator(store, use_langfuse_env=False)


# --- packs and guard ------------------------------------------------------------------------------


def test_healthcare_pack_extends_generic():
    pack = load_pack("healthcare")
    assert pack.lineage == ["healthcare", "generic"]
    assert {"MRN", "MEMBER_ID", "SSN", "EMAIL"} <= set(pack.sensitive_patterns)
    assert {"phi_in_prompts", "sensitive_data_leaks", "failed_stages"} <= set(pack.release_gates)
    assert "HIPAA" in pack.compliance


def test_a_pack_may_not_loosen_an_inherited_gate(tmp_path, monkeypatch):
    import qecore.packs as packs

    (tmp_path / "generic").mkdir()
    (tmp_path / "generic" / "pack.yaml").write_text(
        (packs.PACKS_DIR / "generic" / "pack.yaml").read_text()
    )
    (tmp_path / "loose").mkdir()
    (tmp_path / "loose" / "pack.yaml").write_text(
        "name: loose\nextends: generic\n"
        "release_gates:\n  sensitive_data_leaks: {max: 5, blocks: true}\n"
    )
    monkeypatch.setattr(packs, "PACKS_DIR", tmp_path)
    with pytest.raises(ValueError, match="loosens"):
        packs.load_pack("loose")


def test_guard_masks_nested_values_and_counts_only_types():
    guard = SensitiveDataGuard(load_pack("healthcare").sensitive_patterns)
    masked = guard.mask(
        {"log": ["member MBR-123456 called 555-201-3344"], "n": 3, "who": "a@b.org"}
    )
    assert masked == {"log": ["member [MEMBER_ID] called [PHONE]"], "n": 3, "who": "[EMAIL]"}
    assert guard.masked == {"MEMBER_ID": 1, "PHONE": 1, "EMAIL": 1}


# --- agents ---------------------------------------------------------------------------------------


def test_requirements_adapter_reads_the_careflow_requirements():
    reqs = [
        parse_requirement(p)
        for p in sorted((ROOT / "qe-platform" / "requirements").glob("REQ-*.md"))
    ]
    assert [r.id for r in reqs] == ["REQ-101", "REQ-102", "REQ-103", "REQ-104"]
    assert sum(len(r.criteria) for r in reqs) == 17
    assert reqs[0].criteria[0].id == "AC-101.1" and reqs[0].priority == "P1"


def _readiness(pack: str, metrics: dict[str, float], statuses: dict[str, str] | None = None):
    p = load_pack(pack)
    ctx = AgentContext(
        "run",
        "release",
        {},
        ROOT,
        {"x": {"metrics": metrics}},
        statuses or {"x": "passed"},
        p,
        SensitiveDataGuard(p.sensitive_patterns),
    )
    return release_readiness_agent(ctx)


ALL_CLEAR = {
    "sensitive_data_leaks": 0,
    "requirements_without_tests": 0,
    "p1_tests_failing": 0,
    "product_defects": 0,
}


def test_release_readiness_go_only_when_every_blocking_gate_is_measured():
    assert _readiness("generic", ALL_CLEAR).output["verdict"] == "GO"
    review = _readiness("generic", {"sensitive_data_leaks": 0})
    assert review.output["verdict"] == "GO WITH REVIEW" and "not measured" in review.summary
    blocked = _readiness("generic", {**ALL_CLEAR, "sensitive_data_leaks": 2})
    assert blocked.output["verdict"] == "NO-GO" and not blocked.passed
    failed = _readiness("generic", ALL_CLEAR, {"x": "failed"})
    assert failed.output["verdict"] == "NO-GO"


# --- orchestrator ---------------------------------------------------------------------------------


def test_run_stops_at_a_gate_and_continues_after_approval(tmp_path, store, orch):
    path = write_pipeline(
        tmp_path,
        [
            py("first", "print('one')", approval={"prompt": "ok?"}),
            py("second", "print('two')"),
        ],
    )
    run_id = orch.run(path)
    assert store.run(run_id)["status"] == "waiting_approval"
    assert [t["stage"] for t in store.tasks(run_id)] == ["first"]  # nothing ran past the gate

    assert orch.decide(run_id, "first", approve=True, by="Dana")
    assert orch.advance(run_id) == "passed"
    assert [t["stage"] for t in store.tasks(run_id)] == ["first", "second"]  # first was not re-run
    assert not orch.decide(run_id, "first", approve=False, by="Dana")  # a gate is decided once
    kinds = [e["kind"] for e in store.events(run_id)]
    assert (
        kinds.index("approval.requested")
        < kinds.index("approval.decided")
        < kinds.index("run.finished")
    )


def test_rejection_ends_the_run_and_records_who(tmp_path, store, orch):
    path = write_pipeline(tmp_path, [py("only", "pass", approval={"prompt": "ok?"})])
    run_id = orch.run(path)
    with pytest.raises(ValueError):
        orch.decide(run_id, "only", approve=False, by="  ")
    orch.decide(run_id, "only", approve=False, by="Dana", note="wrong scope")
    assert orch.advance(run_id) == "rejected"
    assert store.approval(run_id, "only")["decided_by"] == "Dana"


def test_retries_then_passes(tmp_path, store, orch):
    marker = tmp_path / "tried"
    code = (
        f"import pathlib,sys; p=pathlib.Path({str(marker)!r}); ok=p.exists(); p.touch();"
        " sys.exit(0 if ok else 3)"
    )
    run_id = orch.run(write_pipeline(tmp_path, [py("flaky", code, retries=1)]))
    assert store.run(run_id)["status"] == "passed"
    assert [(t["attempt"], t["status"]) for t in store.tasks(run_id)] == [
        (1, "failed"),
        (2, "passed"),
    ]


def test_a_failed_stage_stops_the_run_unless_told_to_continue(tmp_path, store, orch):
    path = write_pipeline(
        tmp_path,
        [
            py("broken", "import sys; sys.exit(1)", continue_on_failure=True),
            {"name": "report", "agent": "release_readiness"},
            py("never", "pass"),
        ],
    )
    run_id = orch.run(path)
    run = store.run(run_id)
    assert run["status"] == "failed" and run["verdict"] == "NO-GO"  # the failed_stages gate blocks
    assert [t["stage"] for t in store.tasks(run_id)] == ["broken", "report"]


def test_an_interrupted_task_is_run_again_on_resume(tmp_path, store, orch):
    run_id = orch.start(write_pipeline(tmp_path, [py("only", "pass")]))
    store.start_task(
        run_id, "only", "command", 1, store.run(run_id)["trace_id"]
    )  # the process "died" here
    assert orch.advance(run_id) == "passed"
    assert [(t["attempt"], t["status"]) for t in store.tasks(run_id)] == [
        (1, "interrupted"),
        (2, "passed"),
    ]


def test_a_task_owned_by_a_live_process_is_left_alone(tmp_path, store, orch):
    import subprocess

    from qecore.orchestrator import WORKER

    run_id = orch.start(write_pipeline(tmp_path, [py("only", "pass")]))
    trace = store.run(run_id)["trace_id"]
    store.start_task(run_id, "only", "command", 1, trace, WORKER)  # this process: alive
    assert orch.advance(run_id) == "running" and orch.recover() == []
    assert store.tasks(run_id)[0]["status"] == "running"

    dead = subprocess.run(
        [PY, "-c", "import os; print(os.getpid())"], capture_output=True, text=True
    )
    host = WORKER.rpartition(":")[0]
    store.finish_task(store.tasks(run_id)[0]["id"], "interrupted")
    store.start_task(run_id, "only", "command", 2, trace, f"{host}:{dead.stdout.strip()}")
    assert orch.recover() == [run_id]  # its process is gone
    assert orch.advance(run_id) == "passed"


def test_an_agent_crash_is_a_failed_task_not_a_crashed_platform(tmp_path, store, orch):
    path = write_pipeline(
        tmp_path, [{"name": "bad", "agent": "command", "params": {"cmd": "not a list"}}]
    )
    run_id = orch.run(path)
    assert store.run(run_id)["status"] == "failed"
    assert "must be a non-empty list" in store.tasks(run_id)[0]["error"]


def test_sensitive_output_is_masked_everywhere_it_is_stored(tmp_path, store, orch):
    path = write_pipeline(
        tmp_path, [py("leaky", "print('member SSN 123-45-6789 MBR-654321')")], pack="healthcare"
    )
    run_id = orch.run(path)
    stored = str(store.tasks(run_id)) + str(store.events(run_id)) + str(store.spans(run_id))
    assert "123-45-6789" not in stored and "MBR-654321" not in stored
    assert "[SSN]" in stored and "[MEMBER_ID]" in stored


def test_spans_go_to_the_exporter_masked_and_export_errors_never_fail_a_run(tmp_path, store):
    seen = []

    class Handle:
        def finish(self, attributes, status):
            seen.append((attributes, status))

        def url(self):
            return "https://langfuse.example/trace/1"

    class Exporter:
        def start(self, trace_id, name, attributes):
            return Handle()

        def flush(self):
            raise RuntimeError("network down")

    run_id = Orchestrator(store, Exporter()).run(
        write_pipeline(tmp_path, [py("one", "print('call 555-201-3344')")])
    )
    assert store.run(run_id)["status"] == "passed"
    assert seen and "555-201-3344" not in str(seen)
    assert (
        store.spans(run_id)[0]["attributes"]["langfuse_url"] == "https://langfuse.example/trace/1"
    )


# --- dashboard API --------------------------------------------------------------------------------


def test_dashboard_api_starts_runs_and_takes_decisions(tmp_path, store, orch):
    pytest.importorskip(
        "fastapi", reason='the dashboard is the optional "platform" extra; CI installs it'
    )
    from fastapi.testclient import TestClient

    from qecore.dashboard import create_app

    pipelines = tmp_path / "pipelines"
    pipelines.mkdir()
    write_pipeline(pipelines, [py("gate", "pass", approval={"prompt": "go on?"})], name="demo.yaml")
    client = TestClient(create_app(store, pipelines, orch, background=False))

    assert client.get("/").status_code == 200
    assert [p["file"] for p in client.get("/api/pipelines").json()] == ["demo.yaml"]
    assert (
        client.post("/api/runs", json={"pipeline": "../demo.yaml"}).status_code == 404
    )  # names, not paths
    run_id = client.post("/api/runs", json={"pipeline": "demo.yaml"}).json()["run_id"]

    inbox = client.get("/api/approvals").json()
    assert [(a["run_id"], a["stage"]) for a in inbox] == [(run_id, "gate")]
    decide = f"/api/runs/{run_id}/approvals/gate"
    assert client.post(decide, json={"approve": True, "by": ""}).status_code == 422
    assert client.post(decide, json={"approve": True, "by": "Dana"}).status_code == 200
    assert client.post(decide, json={"approve": True, "by": "Dana"}).status_code == 409

    detail = client.get(f"/api/runs/{run_id}").json()
    assert detail["run"]["status"] == "passed" and detail["stages"][0]["approval"] is True
    assert client.get("/api/agents").json()[0]["agent"] == "command"
