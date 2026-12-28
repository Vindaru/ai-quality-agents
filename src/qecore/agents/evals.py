"""AI eval adapter: runs this repository's AI quality evals and reads them into records.

Each eval suite becomes a requirement ("the safety suite meets its quality bar") and each
threshold in ``data/thresholds.yaml`` becomes a test case with a result. So the AI engine has
the same traceability and release gates as a web application.

``mode: fresh`` (the default) runs the evals in this process with the model the environment
selects (``AIQ_LLM_PROVIDER``; the offline mock if unset) and writes no files.
``mode: committed`` reads ``reports/eval_results.json`` instead, which is fast but only as current
as the last commit.
"""

from __future__ import annotations

import json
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


@agent("ai_evals")
def ai_evals_agent(ctx: AgentContext) -> AgentResult:
    from aiq.evals import runner  # this repository's engine; other companies plug in their own

    mode = ctx.params.get("mode", "fresh")
    if mode == "committed":
        path = runner.REPORTS / "eval_results.json"
        summary = json.loads(path.read_text(encoding="utf-8"))
        rows, _ = runner.gate(summary["suites"], runner._load("thresholds.yaml", runner.DATA))
        return to_result(
            summary["suites"], rows, summary["run"]["model"] + " (from reports/eval_results.json)"
        )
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
    return result
