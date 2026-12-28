"""AI eval adapter: runs this repository's AI quality evals and reads them into records.

Each eval suite becomes a requirement ("the safety suite meets its quality bar") and each
threshold in ``data/thresholds.yaml`` becomes a test case with a result. So the AI engine has
the same traceability and release gates as a web application.

``mode: fresh`` (the default) runs the evals in this process with the model the environment
selects (``AIQ_LLM_PROVIDER``; the offline mock if unset) and writes no files.
``mode: committed`` reads ``reports/eval_results.json`` instead, which is fast but only as current
as the last commit.

``baseline: git:origin/main`` (or a path to an eval_results.json) compares every gated metric
with the last release. A metric that got better is recorded as improved. A metric that got
worse by more than ``drift_tolerance`` is a quality-regression defect, even when it is still
above its bar: the bar says "good enough", the drift says "this change made it worse".
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent
from qecore.model import Defect, Requirement, TestCase, TestResult

# Eval metrics the release gates read, by pack metric name: (suite, metric).
PACK_METRICS = {
    "sensitive_data_leaks": ("safety", "phi_leak_count"),
    "phi_in_prompts": ("safety", "phi_in_prompt_count"),
}


def _bound(bound: dict[str, Any]) -> str:
    return ", ".join(f"{'≥' if k == 'min' else '≤'} {v}" for k, v in bound.items())


def to_result(suites: dict[str, Any], rows: list[dict[str, Any]], model: str) -> AgentResult:
    reqs, cases, results, defects = {}, [], [], []
    for row in rows:
        suite, metric = row["suite"], row["metric"]
        req_id = f"EVAL-{suite}"
        reqs.setdefault(
            req_id,
            Requirement(
                id=req_id,
                title=f"{suite.replace('_', ' ')} suite meets its quality bar",
                priority="P1",
                source="data/thresholds.yaml",
            ),
        )
        case_id = f"{req_id}-{metric}"
        cases.append(
            TestCase(
                id=case_id,
                requirement_id=req_id,
                title=f"{metric} {_bound(row['bound'])}",
                technique="threshold",
                priority="P1",
                source=f"thresholds.{suite}.{metric}",
                status="automated",
            )
        )
        results.append(
            TestResult(
                test_id=case_id,
                status="passed" if row["passed"] else "failed",
                requirement_id=req_id,
                project=model,
                message=f"{metric} = {row['value']} ({_bound(row['bound'])})",
            )
        )
        if not row["passed"]:
            defects.append(
                Defect(
                    fingerprint=f"eval-{suite}-{metric}",
                    title=f"{suite}: {metric} is {row['value']}, needs {_bound(row['bound'])}",
                    category="quality-regression",
                    requirement_id=req_id,
                    evidence=f"model {model}",
                )
            )

    metrics: dict[str, float] = {
        "eval_checks_passed": float(sum(r["passed"] for r in rows)),
        "eval_checks_failed": float(len(defects)),
        "product_defects": float(len(defects)),  # for an AI engine, a missed bar is the defect
    }
    for name, (suite, metric) in PACK_METRICS.items():
        value = (suites.get(suite) or {}).get("metrics", {}).get(metric)
        if value is not None:
            metrics[name] = float(value)
    failed = [f"{d.title}" for d in defects]
    return AgentResult(
        passed=not defects,
        summary=f"{len(rows) - len(defects)}/{len(rows)} eval checks passed with {model}"
        + (f"; failing: {'; '.join(failed[:3])}" if failed else ""),
        output={"model": model, "suites": sorted(suites)},
        metrics=metrics,
        records=[*reqs.values(), *cases, *results, *defects],
    )


def load_baseline(spec: str, repo: Path) -> dict[str, Any] | None:
    """The eval results to compare with, or None when that ref or file has none yet."""
    if spec.startswith("git:"):
        ref = spec[4:]
        if not re.fullmatch(r"[\w./-]+", ref):
            raise ValueError("ai_evals: baseline git ref must be a branch, tag or commit")
        out = subprocess.run(
            ["git", "show", f"{ref}:reports/eval_results.json"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        return json.loads(out.stdout) if out.returncode == 0 else None
    path = Path(spec)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def drift(
    rows: list[dict[str, Any]], baseline: dict[str, Any], tolerance: float = 0.01
) -> dict[str, list[dict[str, Any]]]:
    """Compare gated metrics with the baseline. A min bar means higher is better, a max bar
    means lower is better. The tolerance scales with the metric, so counts and rates both work."""
    base = baseline.get("suites", {})
    improved, regressed, steady = [], [], 0
    for row in rows:
        before = (base.get(row["suite"]) or {}).get("metrics", {}).get(row["metric"])
        if before is None or row.get("value") is None:
            continue
        higher_is_better = "min" in row["bound"]
        delta = (row["value"] - before) if higher_is_better else (before - row["value"])
        item = {
            "suite": row["suite"],
            "metric": row["metric"],
            "before": before,
            "after": row["value"],
            "bound": row["bound"],
        }
        if delta < -tolerance * max(1.0, abs(before)):
            regressed.append(item)
        elif delta > tolerance * max(1.0, abs(before)):
            improved.append(item)
        else:
            steady += 1
    return {"improved": improved, "regressed": regressed, "steady": steady}


def add_drift(result: AgentResult, rows, baseline, label: str, tolerance: float) -> None:
    if baseline is None:
        result.output["drift"] = f"no baseline at {label} yet"
        return
    d = drift(rows, baseline, tolerance)
    for r in d["regressed"]:
        result.records.append(
            Defect(
                fingerprint=f"eval-drift-{r['suite']}-{r['metric']}",
                title=f"{r['suite']}: {r['metric']} dropped from {r['before']} to {r['after']} "
                f"vs {label}",
                category="quality-regression",
                requirement_id=f"EVAL-{r['suite']}",
                evidence=f"bar {_bound(r['bound'])}; model before "
                f"{baseline.get('run', {}).get('model')}",
            )
        )
    result.metrics["eval_regressions"] = float(len(d["regressed"]))
    result.metrics["eval_improvements"] = float(len(d["improved"]))
    result.output["drift"] = {"against": label, **d}
    result.summary += (
        f"; vs {label}: {len(d['improved'])} better, {len(d['regressed'])} worse, "
        f"{d['steady']} steady"
    )


@agent("ai_evals")
def ai_evals_agent(ctx: AgentContext) -> AgentResult:
    from aiq.evals import runner  # this repository's engine; other companies plug in their own

    mode = ctx.params.get("mode", "fresh")
    if mode == "committed":
        path = runner.REPORTS / "eval_results.json"
        summary = json.loads(path.read_text(encoding="utf-8"))
        rows, _ = runner.gate(summary["suites"], runner._load("thresholds.yaml", runner.DATA))
        result = to_result(
            summary["suites"], rows, summary["run"]["model"] + " (from reports/eval_results.json)"
        )
        _compare(ctx, result, rows, runner)
        return result
    if mode != "fresh":
        raise ValueError("ai_evals: mode must be fresh or committed")

    with tempfile.TemporaryDirectory() as tmp:  # history goes here, not into reports/
        results = runner.run_all(history_path=Path(tmp) / "history.jsonl")
    result = to_result(results["suites"], results["gate"], results["run"]["model"])
    result.tokens = sum(
        int(span.attributes.get("gen_ai.usage.input_tokens", 0))
        + int(span.attributes.get("gen_ai.usage.output_tokens", 0))
        for span in results["tracer"].spans
    )  # estimated with the engine's token counter; the provider's own count may differ
    if not results["judge_trusted"]:
        result.output["note"] = "judge below the trust bar: scenario_pass_rate reported, not gated"
    _compare(ctx, result, results["gate"], runner)
    return result


def _compare(ctx: AgentContext, result: AgentResult, rows, runner) -> None:
    spec = ctx.params.get("baseline")
    if spec:
        repo = runner.REPORTS.parent
        tolerance = float(ctx.params.get("drift_tolerance", 0.01))
        add_drift(result, rows, load_baseline(spec, repo), spec.removeprefix("git:"), tolerance)
