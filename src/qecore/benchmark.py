"""The benchmark: a sample product with planted problems, and how many the platform catches.

    python -m qecore benchmark                    # score, and fail if it got worse
    python -m qecore benchmark --update-baseline  # after an improvement, keep the new scores

It builds a throwaway git repository from ``benchmark/base`` (the clean product, tagged
``base``) and runs the benchmark pipeline once, so the platform has a passing history. Then it
applies ``benchmark/change`` (the planted problems) and runs it again, and scores that run
against ``benchmark/cases.yaml``:

- **detection:** planted problems the platform reported, by stage. Problems no agent can catch
  yet stay in the count as missed, with the build step that will catch them.
- **false alarms:** what it reported that nobody planted.
- **evidence:** of the problems detected, how many it pinned to the right line or file.
- **cost:** time, tokens and tool calls.

The planted lines carry ``@planted ID`` markers. They are stripped when the workspace is built,
and their line numbers are kept for scoring, so no agent can read which lines were planted. A
change to the platform must not lower the detection or evidence counts, or raise the false
alarms, below ``benchmark/baseline.json``.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from qecore import ledger, traceability
from qecore.orchestrator import Orchestrator
from qecore.store import Store

BENCH_DIR = Path(__file__).resolve().parents[2] / "benchmark"
MARKER = re.compile(r"\s*(?:#|<!--)\s*@planted\s+([A-Z0-9-]+)\s*(?:-->)?\s*$")
PIPELINE = "qe-benchmark.yaml"  # where the pipeline is copied in the workspace, untracked
STALE_REPORT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="1" failures="1">
<testcase classname="product.test_refunds" name="test_legacy_rounding" time="0.01">
<failure message="assert 10.0 == 10.01">old run</failure></testcase>
</testsuite></testsuites>
"""


def strip_markers(text: str) -> tuple[str, dict[str, int]]:
    """The text without its markers, and the line each marked case is on (from 1)."""
    lines, found = [], {}
    for number, line in enumerate(text.splitlines(), 1):
        match = MARKER.search(line)
        if match:
            found[match[1]] = number
            line = line[: match.start()]
        lines.append(line)
    return "\n".join(lines) + ("\n" if text.endswith("\n") else ""), found


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=benchmark",
            "-c",
            "user.email=benchmark@example.com",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=repo,
        check=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )


def _copy(src: Path, dst: Path, planted: dict[str, dict[str, Any]], token: str) -> None:
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(src).as_posix()
        text, marks = strip_markers(path.read_text(encoding="utf-8"))
        text = text.replace("{{PLANTED_TOKEN}}", token)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        for case, line in marks.items():
            planted[case] = {"file": rel, "line": line}


def build(workspace: Path, bench: Path = BENCH_DIR) -> dict[str, dict[str, Any]]:
    """The clean product committed and tagged ``base``. Returns nothing planted yet."""
    workspace.mkdir(parents=True, exist_ok=True)
    _copy(bench / "base", workspace, {}, "")
    (workspace / ".gitignore").write_text(f"reports/\n.qe/\n{PIPELINE}\n__pycache__/\n")
    pipeline = yaml.safe_load((bench / "pipeline.yaml").read_text(encoding="utf-8"))
    pipeline["description"] = "Release checks for the sample product."
    (workspace / PIPELINE).write_text(yaml.safe_dump(pipeline, sort_keys=False))
    _git(workspace, "init", "-q", "-b", "main")
    _git(workspace, "add", "-A")
    _git(workspace, "commit", "-q", "-m", "Refunds, claims and the payment batch")
    _git(workspace, "tag", "base")
    return {}


def plant(workspace: Path, bench: Path = BENCH_DIR) -> dict[str, dict[str, Any]]:
    """Apply the planted change and commit it. Returns each planted case's file and line."""
    planted: dict[str, dict[str, Any]] = {}
    # A credential made up for this run: never a real one, and never in this repository.
    _copy(bench / "change", workspace, planted, "bm" + secrets.token_hex(16))
    _git(workspace, "add", "-A")
    # A neutral message: nothing an agent can read in the repository says what was planted.
    _git(workspace, "commit", "-q", "-m", "Refund, claims and batch updates")
    # A report from an earlier run, two days old, with a failure that is not this run's.
    old = workspace / "reports" / "old-pytest.xml"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text(STALE_REPORT, encoding="utf-8")
    past = time.time() - 2 * 86400
    os.utime(old, (past, past))
    return planted


def _output(store: Store, run_id: str, stage: str) -> dict[str, Any]:
    task = store.last_task(run_id, stage)
    return (task or {}).get("output") or {}


def clean_alarms(store: Store, run_id: str) -> list[str]:
    """On the clean product, any finding, failure or block is a false alarm."""
    alarms = [
        f"clean run: finding {f['rule']} ({f['severity']}) at {f['file']}:{f['line']}"
        for f in _output(store, run_id, "release-shield").get("findings", [])
        if f["severity"] in ("high", "medium")
    ]
    alarms += [
        f"clean run: failing test {r['test_id']}"
        for r in store.records(run_id, "test_result")
        if r["status"] in ("failed", "flaky")
    ]
    alarms += [
        f"clean run: requirement {r['id']} reported without acceptance criteria"
        for r in _output(store, run_id, "requirements").get("requirements", [])
        if r.get("criteria") == 0
    ]
    if store.run(run_id)["verdict"] == "NO-GO":
        gates = _output(store, run_id, "release-readiness").get("gates", [])
        failing = [g["gate"] for g in gates if g["state"] == "fail"]
        alarms.append(f"clean run: NO-GO ({', '.join(failing)})")
    return alarms


def score(
    store: Store, run_id: str, cases: list[dict[str, Any]], planted: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    findings = _output(store, run_id, "release-shield").get("findings", [])
    causes = _output(store, run_id, "root-cause").get("root_causes", [])
    reqs = _output(store, run_id, "requirements").get("requirements", [])
    coverage = _output(store, run_id, "coverage")
    gates = _output(store, run_id, "release-readiness").get("gates", [])
    verdict = store.run(run_id)["verdict"]
    trace = traceability.build(lambda kind: store.records(run_id, kind))
    results = store.records(run_id, "test_result")

    matched_findings: set[int] = set()
    matched_causes: set[str] = set()
    explained_tests: set[str] = set()
    explained_reqs: set[str] = set()
    rows = []
    for case in cases:
        kind, want = next(iter(case["expect"].items()))
        where = planted.get(case["id"], {"file": case.get("file", ""), "line": None})
        detected, evidence, note = False, False, ""
        if kind == "finding":
            hits = [
                (i, f)
                for i, f in enumerate(findings)
                if f["rule"] == want["rule"]
                and f["file"] == where["file"]
                and f["severity"] == want["severity"]
            ]
            if hits:
                detected = True
                matched_findings.update(i for i, _ in hits)
                evidence = any(f["line"] == where["line"] for _, f in hits)
                note = f"{want['rule']} at {where['file']}:{hits[0][1]['line']}"
        elif kind == "root_cause":
            for c in causes:
                if c["verdict"] == want["verdict"] and set(c["tests"]) & set(want["tests"]):
                    detected = True
                    matched_causes.add(c["id"])
                    explained_tests.update(c["tests"])
                    first = c["suspects"][0]["file"] if c["suspects"] else ""
                    evidence = first == where["file"]
                    note = f"{c['verdict']}: {', '.join(c['tests'])}; first suspect {first or '-'}"
                    break
        elif kind == "untestable":
            req = next((r for r in reqs if r["id"] == want["requirement"]), None)
            if req is not None and req.get("criteria") == 0:
                detected = evidence = True
                explained_reqs.add(req["id"])
                note = f"{req['id']} has no acceptance criteria"
        elif kind == "untested":
            row = next(
                (c for r in trace["requirements"] for c in r["cases"] if c["id"] == want["case"]),
                None,
            )
            prio = next(
                (
                    r["priority"]
                    for r in trace["requirements"]
                    if any(c["id"] == want["case"] for c in r["cases"])
                ),
                "",
            )
            if row is not None and not row.get("status") and prio == "P1":
                detected = evidence = True
                note = f"P1 case {want['case']} has no result"
        elif kind == "stale":
            stale = [str(s) for s in coverage.get("stale", [])]
            counted = any(want["test"] in r["test_id"] for r in results)
            if any(s.endswith(want["report"]) for s in stale) and not counted:
                detected = evidence = True
                note = f"{want['report']} left out as stale"
        elif kind == "verdict":
            gate = next((g for g in gates if g["gate"] == want["gate"]), {})
            if verdict == want["verdict"]:
                detected = True
                evidence = gate.get("state") == "fail"
                note = f"{verdict}; {want['gate']} {gate.get('state', 'not measured')}"
        elif kind == "future":
            note = f"not detectable yet: step {want['step']} ({want['detector']})"
        rows.append(
            {
                "id": case["id"],
                "stage": case["stage"],
                "planted": case["planted"],
                "file": where["file"],
                "line": where["line"],
                "detectable": kind != "future",
                "detected": detected,
                "evidence": evidence,
                "note": note,
            }
        )

    # What the platform reported that nobody planted.
    alarms = [
        f"finding {f['rule']} ({f['severity']}) at {f['file']}:{f['line']}"
        for i, f in enumerate(findings)
        if i not in matched_findings and f["severity"] in ("high", "medium")
    ]
    alarms += [
        f"root cause {c['id']} ({c['verdict']}): {', '.join(c['tests'])}"
        for c in causes
        if c["id"] not in matched_causes
    ]
    alarms += [
        f"failing test {r['test_id']}"
        for r in results
        if r["status"] in ("failed", "flaky")
        and r["test_id"] not in explained_tests
        and not any(r["test_id"] in c["tests"] for c in causes)
    ]
    alarms += [
        f"requirement {r['id']} reported without acceptance criteria"
        for r in reqs
        if r.get("criteria") == 0 and r["id"] not in explained_reqs
    ]

    stages: dict[str, dict[str, int]] = {}
    for r in rows:
        s = stages.setdefault(r["stage"], {"planted": 0, "detectable": 0, "detected": 0})
        s["planted"] += 1
        s["detectable"] += r["detectable"]
        s["detected"] += r["detected"]
    book = ledger.ledger(store, run_id)
    detected = sum(r["detected"] for r in rows)
    detectable = sum(r["detectable"] for r in rows)
    return {
        "run_id": run_id,
        "planted": len(rows),
        "detectable": detectable,
        "detected": detected,
        "detection_rate": round(detected / len(rows), 3) if rows else 0.0,
        "detection_rate_detectable": round(detected / detectable, 3) if detectable else 0.0,
        "evidence_good": sum(r["evidence"] for r in rows if r["detected"]),
        "false_alarms": len(alarms),
        "false_alarm_list": alarms,
        "by_stage": stages,
        "cases": rows,
        "cost": {
            "duration_ms": book["totals"]["duration_ms"],
            "tokens": book["totals"]["tokens"],
            "cost_usd": book["totals"]["cost_usd"],
            "tool_calls": book["totals"]["tool_calls_total"],
        },
    }


def run(bench: Path = BENCH_DIR, workspace: Path | None = None) -> dict[str, Any]:
    """Build, run twice, and score the planted run."""
    cases = yaml.safe_load((bench / "cases.yaml").read_text(encoding="utf-8"))["cases"]
    keep = workspace is not None
    ws = workspace or Path(tempfile.mkdtemp(prefix="qe-benchmark-"))
    try:
        build(ws, bench)
        store = Store(ws / ".qe" / "bench.db")
        orch = Orchestrator(store, use_langfuse_env=False)
        clean = orch.run(ws / PIPELINE)
        planted = plant(ws, bench)
        # Every planted line is marked; only a stale report and the verdict are not lines.
        missing = [
            c["id"]
            for c in cases
            if c["id"] not in planted and next(iter(c["expect"])) not in ("stale", "verdict")
        ]
        if missing:
            raise ValueError(f"cases with no @planted marker in benchmark/change: {missing}")
        scored = orch.run(ws / PIPELINE)
        result = score(store, scored, cases, planted)
        extra = clean_alarms(store, clean)
        result["false_alarm_list"] = extra + result["false_alarm_list"]
        result["false_alarms"] = len(result["false_alarm_list"])
        result["clean_run"] = {
            "run_id": clean,
            "verdict": store.run(clean)["verdict"],
            "status": store.run(clean)["status"],
        }
        result["workspace"] = str(ws) if keep else ""
        return result
    finally:
        if not keep:
            shutil.rmtree(ws, ignore_errors=True)


def compare(result: dict[str, Any], baseline: dict[str, Any]) -> list[str]:
    """What got worse than the baseline. Empty means no regression."""
    worse = []
    for key in ("detected", "evidence_good"):
        if result[key] < baseline.get(key, 0):
            worse.append(f"{key} {result[key]} < baseline {baseline[key]}")
    if result["false_alarms"] > baseline.get("false_alarms", 0):
        worse.append(f"false_alarms {result['false_alarms']} > baseline {baseline['false_alarms']}")
    return worse


def baseline_of(result: dict[str, Any]) -> dict[str, Any]:
    keys = ("planted", "detectable", "detected", "evidence_good", "false_alarms")
    return {k: result[k] for k in keys}


def text(result: dict[str, Any], baseline: dict[str, Any] | None = None) -> str:
    lines = [
        f"Benchmark: {result['detected']} of {result['planted']} planted problems detected"
        f" ({result['detection_rate']:.0%}); {result['detected']} of {result['detectable']}"
        f" that agents can detect today ({result['detection_rate_detectable']:.0%})",
        f"Evidence pinned to the right place: {result['evidence_good']} of {result['detected']}."
        f" False alarms: {result['false_alarms']}.",
        f"Cost: {result['cost']['duration_ms'] / 1000:.1f} s, {result['cost']['tokens']} tokens,"
        f" {result['cost']['tool_calls']} tool calls.",
        "",
        "  stage          planted  detectable  detected",
    ]
    for stage, s in result["by_stage"].items():
        lines.append(f"  {stage:<14} {s['planted']:>7}  {s['detectable']:>10}  {s['detected']:>8}")
    lines.append("")
    for r in result["cases"]:
        mark = "caught" if r["detected"] else ("missed" if r["detectable"] else "later ")
        ev = " evidence ok" if r["evidence"] else (" evidence off" if r["detected"] else "")
        lines.append(f"  {mark}  {r['id']:<20} {r['note']}{ev}")
    for alarm in result["false_alarm_list"]:
        lines.append(f"  false alarm: {alarm}")
    if baseline:
        worse = compare(result, baseline)
        lines.append("")
        lines.append(
            "Worse than the baseline: " + "; ".join(worse)
            if worse
            else "No regression against the baseline."
        )
    return "\n".join(lines)


def main(update_baseline: bool, out: Path | None, keep: Path | None) -> int:
    result = run(workspace=keep)
    path = BENCH_DIR / "baseline.json"
    baseline = json.loads(path.read_text()) if path.exists() else None
    print(text(result, baseline))
    if out:
        out.write_text(json.dumps(result, indent=2, default=str))
    if update_baseline:
        path.write_text(json.dumps(baseline_of(result), indent=2) + "\n")
        print(f"\nBaseline written to {path}")
        return 0
    return 1 if baseline and compare(result, baseline) else 0
