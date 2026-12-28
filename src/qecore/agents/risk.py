"""Release risk: how likely this release is to hurt, as one score with the reasons behind it.

The gates answer "may this ship?" with yes or no. Risk answers "how careful should we be?": two
releases that both pass every gate can differ a lot (ten lines in a README against two thousand
lines in the claims approval code with a new dependency).

Each factor is a number from 0 to 1 with a sentence that says where it came from. The score is
their weighted average, 0 to 100, over the factors this run could measure. Weights come from the
pack (``risk_weights``), so healthcare can weigh PHI-touching areas more than a retail pack.
``confidence`` is the share of the total weight that was measured: a low score with low
confidence means "we don't know", not "safe".
"""

from __future__ import annotations

from typing import Any

from qecore import traceability
from qecore.agents import AgentContext, AgentResult, agent

DEFAULT_WEIGHTS = {
    "failing_tests": 3.0,
    "new_regressions": 3.0,
    "security": 3.0,
    "sensitive_areas": 2.0,
    "coverage_gaps": 2.0,
    "ai_quality": 2.0,
    "change_size": 1.0,
    "flakiness": 1.0,
    "track_record": 1.0,
    "unmeasured_gates": 1.0,
}
LEVELS = [(25, "low"), (50, "medium"), (75, "high"), (101, "critical")]


def _find(outputs: dict[str, dict[str, Any]], key: str) -> dict[str, Any] | None:
    return next((o for o in outputs.values() if key in o), None)


def factors(
    metrics: dict[str, float],
    shield: dict[str, Any] | None,
    rca: dict[str, Any] | None,
    results: list[dict[str, Any]],
    past_runs: list[dict[str, Any]],
    unmeasured: tuple[int, int],
) -> dict[str, tuple[float, str] | None]:
    """Each factor as (0..1, why), or None when this run has nothing to measure it with."""
    out: dict[str, tuple[float, str] | None] = dict.fromkeys(DEFAULT_WEIGHTS)

    if results:
        failed = sum(1 for r in results if r["status"] == "failed")
        p1 = metrics.get("p1_tests_failing", 0)
        value = 1.0 if p1 else min(1.0, 10 * failed / len(results))
        out["failing_tests"] = (
            value,
            f"{failed} of {len(results)} tests failing; {p1:g} P1 cases failing or not run",
        )
        flaky = sum(1 for r in results if r["status"] == "flaky")
        flaky += metrics.get("flaky_tests", 0)
        out["flakiness"] = (min(1.0, 10 * flaky / len(results)), f"{flaky:g} flaky tests")
    elif "eval_checks_failed" in metrics:
        value = 1.0 if metrics["eval_checks_failed"] else 0.0
        out["failing_tests"] = (value, f"{metrics['eval_checks_failed']:g} eval checks failing")

    if rca is not None:
        new = [c for c in rca["root_causes"] if c["verdict"] == "new"]
        why = f"{len(new)} failure{'s' if len(new) != 1 else ''} started with this change"
        if new and new[0]["suspects"]:
            why += f" (first suspect {new[0]['suspects'][0]['file']})"
        out["new_regressions"] = (min(1.0, len(new) / 2), why)

    if "open_security_findings_high" in metrics:  # release shield, red team, or both
        high = metrics["open_security_findings_high"]
        medium = metrics.get("security_findings_medium", 0) + metrics.get("ai_attacks_succeeded", 0)
        value = 1.0 if high else min(1.0, 0.25 * medium)
        out["security"] = (value, f"{high:g} high and {medium:g} medium security findings")
    if shield is not None:
        areas = [r["area"].split(":")[0] for r in shield.get("review", [])]
        out["sensitive_areas"] = (
            min(1.0, len(areas) / 4),
            "touches " + ", ".join(areas) if areas else "touches no sensitive area",
        )
        lines, files = shield.get("changed_lines", 0), len(shield.get("changed_files", []))
        out["change_size"] = (min(1.0, lines / 2000), f"{lines} added lines in {files} files")

    if "requirements" in metrics or "requirements_without_tests" in metrics:
        gaps = metrics.get("requirements_without_tests", 0)
        total = max(1.0, metrics.get("requirements", gaps))
        out["coverage_gaps"] = (min(1.0, gaps / total), f"{gaps:g} requirements without tests")

    if "eval_checks_passed" in metrics:
        failed = metrics.get("eval_checks_failed", 0)
        drops = metrics.get("eval_regressions", 0)
        value = 1.0 if failed else min(1.0, drops / 3)
        why = f"{failed:g} AI bars missed, {drops:g} AI metrics worse than the last release"
        out["ai_quality"] = (value, why)

    if past_runs:
        bad = sum(1 for r in past_runs if r["status"] != "passed" or r["verdict"] == "NO-GO")
        out["track_record"] = (
            bad / len(past_runs),
            f"{bad} of the last {len(past_runs)} runs failed",
        )

    missing, blocking = unmeasured
    if blocking:
        out["unmeasured_gates"] = (
            missing / blocking,
            f"{missing} of {blocking} blocking gates not measured",
        )
    return out


def score(found: dict[str, tuple[float, str] | None], weights: dict[str, float]) -> dict[str, Any]:
    measured = {k: v for k, v in found.items() if v is not None and weights.get(k, 0) > 0}
    total = sum(w for w in weights.values() if w > 0)
    used = sum(weights[k] for k in measured)
    value = round(100 * sum(weights[k] * v[0] for k, v in measured.items()) / used) if used else 0
    rows = sorted(
        (
            {
                "factor": k,
                "value": round(v[0], 2),
                "weight": weights[k],
                "points": round(100 * weights[k] * v[0] / used, 1),
                "why": v[1],
            }
            for k, v in measured.items()
        ),
        key=lambda r: -r["points"],
    )
    return {
        "score": value,
        "level": next(name for top, name in LEVELS if value < top),
        "confidence": round(used / total, 2) if total else 0.0,
        "factors": rows,
        "not_measured": sorted(k for k in found if k not in measured and weights.get(k, 0) > 0),
    }


@agent("release_risk")
def release_risk_agent(ctx: AgentContext) -> AgentResult:
    metrics: dict[str, float] = {}
    for out in ctx.outputs.values():
        for name, value in (out.get("metrics") or {}).items():
            metrics[name] = metrics.get(name, 0) + value
    trace = traceability.build(ctx.records)
    metrics.update(trace["metrics"])
    if trace["totals"]["requirements"]:
        metrics["requirements"] = float(trace["totals"]["requirements"])
    blocking = [g for g in ctx.pack.release_gates.values() if g.blocks]
    missing = sum(1 for g in blocking if g.metric not in metrics and g.metric != "failed_stages")

    found = factors(
        metrics,
        _find(ctx.outputs, "changed_files"),
        _find(ctx.outputs, "root_causes"),
        ctx.records("test_result"),
        ctx.past_runs(),
        (missing, len(blocking)),
    )
    weights = {**DEFAULT_WEIGHTS, **ctx.pack.risk_weights, **ctx.params.get("weights", {})}
    result = score(found, weights)
    top = (
        "; ".join(f["why"] for f in result["factors"][:3] if f["points"] > 0) or "nothing raised it"
    )
    return AgentResult(
        passed=True,  # risk informs the people and the gates; it does not fail the run itself
        summary=f"risk {result['score']}/100 ({result['level']}, confidence "
        f"{result['confidence']:.0%}): {top}",
        output={"risk": result},
        metrics={"release_risk_score": float(result["score"])},
    )
