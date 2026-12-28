"""CareFlow adapter: runs the TypeScript QE agents and reads what they write into records.

Each CareFlow agent writes a JSON file (``.qe/*.json`` or ``reports/qe/*.json``). This adapter
runs one agent per stage, then turns its file into the common model, so the platform sees test
cases, results and defects rather than console text::

    - name: test-design
      agent: careflow
      params: {step: plan, root: ../qe-platform}

``run: false`` skips the command and only reads the files, to import a run made elsewhere (a CI
job's artifacts, for example). The commands are fixed in this file; a pipeline chooses a step,
never a command line.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent
from qecore.agents.builtin import run_command, tail_of
from qecore.model import AcceptanceCriterion, Defect, Requirement, TestCase, TestResult

TSX = ["npx", "tsx"]
STEPS: dict[str, list[str]] = {
    "impact": [*TSX, "agents/dev/atlas.ts"],
    "dev-gate": [*TSX, "agents/dev/sentinel.ts"],
    "plan": [*TSX, "agents/qa/scribe.ts"],
    "specs": [*TSX, "agents/qa/forge.ts", "--check"],
    "run": ["npx", "playwright", "test"],
    "triage": [*TSX, "agents/qa/medic.ts"],
    "report": [*TSX, "agents/qa/herald.ts"],
}
# Only these variables may be set from a pipeline: the CareFlow simulation switches and its port.
ENV_ALLOWED = re.compile(r"^(CAREFLOW_[A-Z_]+|QE_PORT|CI)$")
TC_ID = re.compile(r"\b(TC-(\d+)-\d+)\b")


def _read(root: Path, rel: str) -> Any:
    path = root / rel
    if not path.exists():
        raise FileNotFoundError(f"{rel} not found in {root}: did the step run?")
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(*parts: str) -> str:
    """The same root cause gives the same fingerprint, whatever the run, line or number."""
    text = "|".join(re.sub(r"\d+", "#", p.lower()).strip() for p in parts)
    return hashlib.sha1(text.encode()).hexdigest()[:12]


# --- readers: one per step, each turns a CareFlow file into an AgentResult ---------------------


def read_impact(root: Path) -> AgentResult:
    data = _read(root, ".qe/atlas.json")
    pw = (data.get("details") or {}).get("playwright") or {}
    return AgentResult(
        passed=data.get("status") != "fail",
        summary=data.get("summary", ""),
        output={
            "projects": pw.get("projects", []),
            "full_suite": pw.get("full", False),
            "changed_files": len((data.get("details") or {}).get("changed", [])),
        },
    )


def read_dev_gate(root: Path) -> AgentResult:
    data = _read(root, ".qe/sentinel.json")
    checks = data.get("details") or []
    failed = [c["name"] for c in checks if c.get("status") == "fail"]
    return AgentResult(
        passed=data.get("status") != "fail",
        summary=data.get("summary", ""),
        output={"checks": checks},
        metrics={"dev_gate_failures": len(failed)},
    )


def read_plan(root: Path) -> AgentResult:
    plan = _read(root, ".qe/plan.json")
    reqs = [
        Requirement(
            id=r["id"],
            title=r["title"],
            priority=r.get("priority", "P2"),
            source=r.get("file", ""),
            criteria=[
                AcceptanceCriterion(id=c["id"], text=c["text"]) for c in r.get("criteria", [])
            ],
            rules=r.get("rules", []),
        )
        for r in plan.get("requirements", [])
    ]
    cases = [
        TestCase(
            id=c["id"],
            requirement_id=c["requirement"],
            title=c["title"],
            technique=c.get("kind", "acceptance"),
            priority=c.get("priority", "P2"),
            source=c.get("source", ""),
            origin=c.get("origin", "rule-engine"),
        )
        for c in plan.get("cases", [])
    ]
    llm = sum(1 for c in cases if c.origin == "llm")
    by_kind = Counter(c.technique for c in cases)
    kinds = ", ".join(f"{n} {k}" for k, n in by_kind.most_common())
    return AgentResult(
        passed=bool(cases),
        summary=f"{len(cases)} test cases for {len(reqs)} requirements ({kinds})"
        + (f"; {llm} drafted by a model: review them" if llm else ""),
        output={
            "by_technique": dict(by_kind),
            "informational_rules": len(plan.get("informationalRules", [])),
        },
        metrics={"llm_drafted_cases": llm},
        records=[*reqs, *cases],
    )


def read_specs(root: Path) -> AgentResult:
    data = _read(root, ".qe/forge.json")
    gaps, drift = data.get("gaps", []), data.get("drift", [])
    problems = [f"{len(gaps)} steps with no definition"] if gaps else []
    problems += [f"{len(drift)} specs out of date with the plan"] if drift else []
    return AgentResult(
        passed=not gaps and not drift,
        summary="; ".join(problems) or f"{len(data.get('files', []))} spec files match the plan",
        output={"gaps": gaps, "drift": drift, "files": data.get("files", [])},
        metrics={"requirement_gaps": len(gaps), "spec_drift": len(drift)},
    )


def _flatten(suite: dict[str, Any]):
    for spec in suite.get("specs", []):
        for test in spec.get("tests", []):
            yield spec, test
    for child in suite.get("suites", []):
        yield from _flatten(child)


def read_run(root: Path, guard_mask) -> AgentResult:
    report = _read(root, "reports/qe/playwright-results.json")
    results, counts = [], Counter()
    for top in report.get("suites", []):
        for spec, test in _flatten(top):
            last = (test.get("results") or [{}])[-1]
            status = {"expected": "passed", "unexpected": "failed", "flaky": "flaky"}.get(
                test.get("status"), "skipped"
            )
            if status == "passed" and last.get("status") == "skipped":
                status = "skipped"
            counts[status] += 1
            match = TC_ID.search(spec.get("title", ""))
            if not match:
                continue  # setup and contract tests: counted, not traced to a case
            error = (last.get("error") or {}).get("message", "")
            plain = re.sub(r"\x1b\[[0-9;]*m", "", error).split("Call log:")[0]
            # The first line is generic ("expect(locator).toHaveText(expected) failed"); the
            # locator, expected and received values on the next lines say what actually broke.
            first = [" · ".join(x.strip() for x in plain.splitlines() if x.strip())][
                : 1 if plain.strip() else 0
            ]
            results.append(
                TestResult(
                    test_id=match[1],
                    status=status,
                    requirement_id=f"REQ-{match[2]}",
                    project=test.get("projectName", ""),
                    duration_ms=int(last.get("duration", 0)),
                    message=guard_mask(first[0][:300]) if first else "",
                )
            )
    # One result per case: a case run in several projects keeps its worst outcome.
    rank = {"failed": 3, "flaky": 2, "skipped": 1, "passed": 0}
    merged: dict[str, TestResult] = {}
    for r in results:
        seen = merged.get(r.test_id)
        if seen is None:
            merged[r.test_id] = r
            continue
        projects = ", ".join(sorted({*seen.project.split(", "), r.project}))
        worst = r if rank[r.status] > rank[seen.status] else seen
        merged[r.test_id] = worst.model_copy(update={"project": projects})
    results = list(merged.values())
    total = sum(counts.values())
    return AgentResult(
        passed=total > 0,  # failing tests are triage's to explain; no tests at all is a failure
        summary=f"{total} tests: {counts['passed']} passed, {counts['failed']} failed, "
        f"{counts['flaky']} flaky, {counts['skipped']} skipped",
        output={"stats": report.get("stats", {})},
        metrics={f"tests_{k}": float(counts[k]) for k in ("passed", "failed", "flaky", "skipped")},
        records=results,
    )


def read_triage(root: Path) -> AgentResult:
    data = _read(root, ".qe/medic.json")
    defects = [
        Defect(
            fingerprint=fingerprint(f["category"], f.get("requirement", ""), f.get("evidence", "")),
            title=f.get("title", ""),
            category=f["category"],
            requirement_id=f.get("requirement", ""),
            evidence=f"{f.get('evidence', '')} | {f.get('action', '')}",
        )
        for f in data.get("failures", [])
    ]
    unique = {d.fingerprint: d for d in defects}  # one root cause, one defect
    cats = Counter(d.category for d in unique.values())
    heals = [h for h in data.get("heals", []) if h.get("verified")]
    unexplained = cats["environment"] + cats["timing"]
    parts = [f"{n} {c}" for c, n in cats.most_common()] or ["no failures to explain"]
    return AgentResult(
        passed=unexplained == 0,
        summary=", ".join(parts) + (f"; {len(heals)} heals in {data['patch']}" if heals else ""),
        output={
            "categories": dict(cats),
            "heals": heals,
            "patch": data.get("patch"),
            "quarantine": data.get("quarantine", []),
        },
        metrics={
            "product_defects": float(cats["product-defect"]),
            "unexplained_failures": float(unexplained),
            "heals_awaiting_review": float(len(heals)),
        },
        records=list(unique.values()),
    )


def read_report(root: Path) -> AgentResult:
    data = _read(root, "reports/qe/summary.json")
    failing = [g["name"] for g in data.get("gates", []) if g.get("blocking") and not g.get("pass")]
    return AgentResult(
        passed=True,  # the report is made; the release decision is release_readiness's
        summary=f"Herald: {data.get('verdict')}"
        + (f" ({'; '.join(failing)})" if failing else "")
        + ". Report: reports/qe/quality-report.html",
        output={"herald_verdict": data.get("verdict"), "herald_gates": data.get("gates", [])},
    )


READERS = {
    "impact": read_impact,
    "dev-gate": read_dev_gate,
    "plan": read_plan,
    "specs": read_specs,
    "run": read_run,
    "triage": read_triage,
    "report": read_report,
}


@agent("careflow")
def careflow_agent(ctx: AgentContext) -> AgentResult:
    step = ctx.params.get("step")
    if step not in STEPS:
        raise ValueError(f"careflow: step must be one of {', '.join(STEPS)}")
    root = (ctx.workdir / ctx.params.get("root", "../qe-platform")).resolve()
    cmd = list(STEPS[step])
    if step == "impact" and ctx.params.get("full"):
        cmd.append("--full")
    if step == "triage" and not ctx.params.get("heal", False):
        cmd.append("--dry-run")  # healing edits test code: only when the pipeline asks for it
    env = {str(k): str(v) for k, v in (ctx.params.get("env") or {}).items()}
    if bad := [k for k in env if not ENV_ALLOWED.match(k)]:
        raise ValueError(f"careflow: env may not set {', '.join(bad)}")

    tail, code = "", 0
    if ctx.params.get("run", True):
        out, code = run_command(ctx, cmd, root, float(ctx.params.get("timeout", 900)), env=env)
        tail = tail_of(ctx, out, 15)
        ok_codes = [0, 1] if step == "run" else [0]  # Playwright exits 1 when a test fails
        if code not in ok_codes:
            return AgentResult(False, f"{' '.join(cmd[-2:])} exited {code}", {"tail": tail})
    reader = READERS[step]
    result = reader(root, ctx.guard.mask) if step == "run" else reader(root)
    result.output = {**result.output, "step": step, "exit_code": code, "tail": tail}
    return result
