"""The benchmark: planted problems, how they are scored, and that a weaker platform is caught."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from qecore import benchmark
from qecore.agents import shield
from qecore.agents.junit import Test, index, keys_for


def test_markers_are_stripped_and_their_lines_kept():
    text, found = benchmark.strip_markers(
        "a = 1\nb = 2  # @planted SEC-X\n| row | <!-- @planted COV-Y -->\n"
    )
    assert text == "a = 1\nb = 2\n| row |\n"
    assert found == {"SEC-X": 2, "COV-Y": 3}


@pytest.fixture(scope="module")
def result(tmp_path_factory) -> dict:
    return benchmark.run(workspace=tmp_path_factory.mktemp("bench") / "ws")


def test_every_problem_agents_can_detect_today_is_caught(result):
    assert result["detectable"] >= 9
    missed = [c["id"] for c in result["cases"] if c["detectable"] and not c["detected"]]
    assert missed == []
    assert result["evidence_good"] == result["detected"]
    assert result["false_alarms"] == 0, result["false_alarm_list"]
    # The clean product is not blocked: unmeasured gates go to review, nothing fails.
    assert result["clean_run"]["verdict"] == "GO WITH REVIEW"
    # Problems no agent can detect yet still count, as missed, with the step that will.
    later = {c["id"]: c["note"] for c in result["cases"] if not c["detectable"]}
    assert "step 4" in later["CLAR-CONFLICT"] and "step 7" in later["BATCH-RERUN"]
    assert result["detection_rate"] < result["detection_rate_detectable"] == 1.0


def test_nothing_in_the_workspace_says_what_was_planted(result):
    ws = Path(result["workspace"])
    for path in ws.rglob("*"):
        if path.is_file() and ".git" not in path.parts and ".qe" not in path.parts:
            assert not re.search(r"planted", path.read_text(errors="ignore"), re.I), path
    log = (ws / ".git" / "logs" / "HEAD").read_text()
    assert "planted" not in log.lower()


def test_the_baseline_matches_today(result):
    baseline = json.loads((benchmark.BENCH_DIR / "baseline.json").read_text())
    assert benchmark.compare(result, baseline) == []


def test_a_weaker_platform_is_caught(tmp_path, monkeypatch, result):
    # Take away the shield's SQL rule: the planted SQL injection goes unseen.
    monkeypatch.setattr(shield, "RULES", [r for r in shield.RULES if r.id != "SQL-STRING"])
    weaker = benchmark.run(workspace=tmp_path / "ws")
    sql = next(c for c in weaker["cases"] if c["id"] == "SEC-SQL")
    assert not sql["detected"]
    worse = benchmark.compare(weaker, benchmark.baseline_of(result))
    assert worse and worse[0].startswith("detected")
    assert "Worse than the baseline" in benchmark.text(weaker, benchmark.baseline_of(result))


def test_short_pytest_paths_match_and_ambiguous_ones_do_not():
    name, keys = keys_for("product.test_refunds", "test_day_30")
    assert name == "product/test_refunds.py::test_day_30"
    assert "test_refunds.py::test_day_30" in keys
    a = Test(name, "passed", keys=keys)
    other_name, other_keys = keys_for("billing.test_refunds", "test_day_30")
    b = Test(other_name, "failed", keys=other_keys)
    found = index({a.name: a, b.name: b})
    assert "test_refunds.py::test_day_30" not in found  # two tests share it: never guess
    assert found["product/test_refunds.py::test_day_30"] is a
    assert index({a.name: a})["test_refunds.py::test_day_30"] is a
