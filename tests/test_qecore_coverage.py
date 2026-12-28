"""Phase 5: JUnit reports and a team's coverage map, the way ClaimStream keeps its 232 cases."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import yaml

from qecore.agents.coverage import parse_map
from qecore.agents.junit import find, index, keys_for, read
from qecore.orchestrator import Orchestrator
from qecore.store import Store

SUREFIRE = """<?xml version="1.0"?>
<testsuite name="com.acme.RulesTest" tests="5">
  <testcase name="firstDay(String, LocalDate)[1]" classname="com.acme.RulesTest" time="0.02"/>
  <testcase name="firstDay(String, LocalDate)[2]" classname="com.acme.RulesTest" time="0.01">
    <failure message="expected: PAID but was: DENIED">org.opentest4j.AssertionFailedError</failure>
  </testcase>
  <testcase name="deductible" classname="com.acme.RulesTest" time="0.01"/>
  <testcase name="retriedClaimIsOne" classname="com.acme.RulesTest" time="0.01">
    <flakyFailure message="timeout"/>
  </testcase>
  <testcase name="orphan" classname="com.acme.OtherTest" time="0.01">
    <failure message="boom in a test no case names"/>
  </testcase>
  <testcase name="needsDocker" classname="com.acme.ServiceTest" time="0">
    <skipped message="Docker is not available"/>
  </testcase>
</testsuite>
"""

PYTEST = """<?xml version="1.0"?>
<testsuites><testsuite name="pytest">
  <testcase classname="test_masking" name="test_ssn_is_masked[123]" time="0.001"/>
  <testcase classname="test_masking" name="test_ssn_is_masked[456]" time="0.001"/>
  <testcase classname="lifecycle.test_claims" name="test_paid" time="0.1"/>
  <testcase classname="test_api.TestLogin" name="test_bad_password" time="0.1"/>
</testsuite></testsuites>
"""

MAP = """# Coverage

Intro text that is not a table.

## Eligibility

| Case | What | State | Proof or reason |
|---|---|---|---|
| ELG-01 | First covered day | Automated | `RulesTest.firstDay` |
| ELG-02 | Deductible | Partly | `RulesTest.deductible`<br>`RulesTest.gone`<br>Year end untested |
| ELG-11 | Pended claims retried | Known failure | Nothing retries a pended claim yet |
| ELG-12 | Misleading message | Known failure | Says terminated before coverage started |
| ELG-20 | Needs the services | Automated | `ServiceTest.needsDocker` |

## Privacy

| Case | What | State | Proof |
|---|---|---|---|
| PHI-01 | SSN masked | Automated | `test_masking.py::test_ssn_is_masked` |
| PHI-02 | Paid claim | Automated | `lifecycle/test_claims.py::test_paid` |
| PHI-03 | Bad password | Automated | `test_api.py::TestLogin::test_bad_password` |
| PHI-04 | Answer about a denial | Live model | `golden:denied-01` |
| PHI-05 | Nobody checks this | No test yet | - |
| PHI-06 | Retry is one claim | Automated | `RulesTest.retriedClaimIsOne` |
"""


def project(tmp_path: Path, model: str = "fake-claims-llm") -> Path:
    root = tmp_path / "claims"
    (root / "engine/target/surefire-reports").mkdir(parents=True)
    (root / "engine/target/surefire-reports/TEST-RulesTest.xml").write_text(SUREFIRE)
    (root / "target/qe").mkdir(parents=True)
    (root / "target/qe/pytest.xml").write_text(PYTEST)
    (root / "docs").mkdir()
    (root / "docs/COVERAGE.md").write_text(MAP)
    (root / "runs").mkdir()
    run = {
        "started": "2026-12-28T10:00:00",
        "model": model,
        "results": [{"id": "denied-01", "status": "PASS"}],
    }
    (root / "runs/r1.json").write_text(json.dumps(run))
    return root


def test_each_test_is_found_under_every_name_a_person_writes_for_it():
    assert keys_for("com.acme.RulesTest", "m(String, int)[3]")[0] == "RulesTest.m"
    assert "com.acme.RulesTest.m" in keys_for("com.acme.RulesTest", "m")[1]
    assert keys_for("lifecycle.test_claims", "test_a[x]")[0] == "lifecycle/test_claims.py::test_a"
    assert keys_for("test_api.TestLogin", "test_b")[0] == "test_api.py::TestLogin::test_b"


def test_a_parameterised_test_keeps_its_worst_run_and_stale_reports_are_left_out(tmp_path):
    root = project(tmp_path)
    tests = index(read(sorted(root.glob("**/*.xml"))))
    assert tests["RulesTest.firstDay"].status == "failed"
    assert "DENIED" in tests["RulesTest.firstDay"].message
    assert tests["RulesTest.retriedClaimIsOne"].status == "flaky"
    assert tests["test_masking.py::test_ssn_is_masked"].status == "passed"

    old = root / "engine/target/surefire-reports/TEST-RulesTest.xml"
    week_ago = time.time() - 7 * 86400
    os.utime(old, (week_ago, week_ago))
    files, stale = find(root, ["**/*.xml"], max_age_minutes=180)
    assert [f.name for f in files] == ["pytest.xml"]
    assert stale == ["engine/target/surefire-reports/TEST-RulesTest.xml"]


def test_the_map_gives_sections_states_proofs_and_notes():
    rows = {r["id"]: r for r in parse_map(MAP)}
    assert len(rows) == 11
    assert rows["ELG-02"]["proofs"] == ["RulesTest.deductible", "RulesTest.gone"]
    assert rows["ELG-02"]["note"] == "Year end untested"
    assert (rows["PHI-05"]["section"], rows["PHI-05"]["state"]) == ("Privacy", "no test yet")


def run(tmp_path: Path, root: Path) -> tuple[Store, str]:
    path = tmp_path / "p.yaml"
    params = {
        "root": str(root),
        "map": "docs/COVERAGE.md",
        "results": ["*/target/surefire-reports/*.xml", "target/qe/pytest.xml"],
        "evals": ["runs/*.json"],
        "p1": ["ELG"],
    }
    path.write_text(
        yaml.safe_dump(
            {
                "name": "claims",
                "pack": "healthcare",
                "stages": [
                    {"name": "coverage", "agent": "coverage_map", "params": params},
                    {"name": "rca", "agent": "root_cause"},
                    {"name": "release", "agent": "release_readiness"},
                ],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    return store, Orchestrator(store, use_langfuse_env=False).run(path)


def test_cases_are_proven_only_by_tests_that_ran_and_known_failures_are_defects(tmp_path):
    store, run_id = run(tmp_path, project(tmp_path))
    out = {t["stage"]: t for t in store.tasks(run_id)}
    results = {r["test_id"]: r for r in store.records(run_id=run_id, kind="test_result")}

    assert results["ELG-01"]["status"] == "failed" and "DENIED" in results["ELG-01"]["message"]
    assert results["ELG-02"]["status"] == "passed"
    assert "1 of 2 proofs ran" in results["ELG-02"]["message"]
    assert "partly: Year end untested" in results["ELG-02"]["message"]
    assert results["PHI-06"]["status"] == "flaky"
    for case in ("PHI-01", "PHI-02", "PHI-03"):
        assert results[case]["status"] == "passed"
    # A skipped test, a stand-in model's answer and a case with no test prove nothing.
    for case in ("ELG-20", "PHI-04", "PHI-05"):
        assert case not in results
    unproven = out["coverage"]["output"]["unproven"]
    assert unproven["ServiceTest.needsDocker"] == "skipped: Docker is not available"
    assert "stand-in" in unproven["golden:denied-01"]

    # ELG-11 and ELG-12 differ only in digits: two defects, not one.
    defects = store.records(run_id=run_id, kind="defect")
    assert sorted(d["test_id"] for d in defects) == ["ELG-11", "ELG-12"]
    assert len({d["fingerprint"] for d in defects}) == 2
    assert all(results[c]["status"] == "failed" for c in ("ELG-11", "ELG-12"))

    m = out["coverage"]["output"]["metrics"]
    # ELG-01 fails, and so does a test that proves no case: both are unexpected.
    assert (m["unexpected_failures"], m["known_defects"], m["cases_not_automated"]) == (2, 2, 1)
    assert results["OtherTest.orphan"]["project"] == "junit, in no case of the map"
    assert m["cases_not_run"] == 2 and m["cases_only_on_stand_in_model"] == 1

    verdicts = {tuple(c["tests"]): c["verdict"] for c in out["rca"]["output"]["root_causes"]}
    assert verdicts[("ELG-11",)] == verdicts[("ELG-12",)] == "known"
    assert out["release"]["output"]["verdict"] == "NO-GO"
    failing = {g["gate"] for g in out["release"]["output"]["gates"] if g["state"] == "fail"}
    assert {"unexpected_failures", "p1_tests_failing", "known_defects"} <= failing


def test_an_eval_answered_by_the_real_model_counts(tmp_path):
    store, run_id = run(tmp_path, project(tmp_path, model="claude-live"))
    results = {r["test_id"]: r for r in store.records(run_id=run_id, kind="test_result")}
    assert results["PHI-04"]["status"] == "passed" and results["PHI-04"]["project"] == "evals"


def test_a_command_summary_can_skip_the_warning_a_tool_ends_with(tmp_path):
    script = (
        "import sys; print('3 passed in 1.2s'); print('DeprecationWarning: x', file=sys.stderr)"
    )
    path = tmp_path / "p.yaml"
    stage = {"name": "t", "agent": "command", "params": {"cmd": ["python", "-c", script]}}
    path.write_text(yaml.safe_dump({"name": "c", "stages": [stage]}))
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    plain = store.tasks(orch.run(path))[0]["summary"]
    stage["params"]["summary"] = r"^\d+ passed.*"
    path.write_text(yaml.safe_dump({"name": "c", "stages": [stage]}))
    picked = store.tasks(orch.run(path))[0]["summary"]
    assert (plain, picked) == ("exit 0: DeprecationWarning: x", "exit 0: 3 passed in 1.2s")


def test_only_this_run_leaves_out_reports_written_before_the_run_began(tmp_path):
    root = project(tmp_path)
    old = root / "engine/target/surefire-reports/TEST-RulesTest.xml"
    hour_ago = time.time() - 3600  # the last run's report: recent, but not this run's
    os.utime(old, (hour_ago, hour_ago))
    path = tmp_path / "p.yaml"
    params = {"root": str(root), "results": ["**/*.xml"], "only_this_run": True}
    stage = {"name": "unit", "agent": "junit_results", "params": params}
    path.write_text(yaml.safe_dump({"name": "j", "stages": [stage]}))
    # The build rewrites pytest.xml during the run; the engine's report is left from before.
    touch = {
        "name": "build",
        "agent": "command",
        "params": {
            "cmd": ["python", "-c", f"import os; os.utime({str(root / 'target/qe/pytest.xml')!r})"]
        },
    }
    path.write_text(yaml.safe_dump({"name": "j", "stages": [touch, stage]}))
    store = Store(tmp_path / "qe.db")
    run_id = Orchestrator(store, use_langfuse_env=False).run(path)
    out = next(t for t in store.tasks(run_id) if t["stage"] == "unit")["output"]
    assert out["stale"] == ["engine/target/surefire-reports/TEST-RulesTest.xml"]
    assert out["reports"] == 1


def test_a_section_named_by_a_requirement_links_its_cases(tmp_path):
    from qecore.agents.coverage import SECTION_REQ

    assert SECTION_REQ.match("REQ-1 Refund window").groups() == ("REQ-1", "Refund window")
    assert SECTION_REQ.match("Refund window") is None
