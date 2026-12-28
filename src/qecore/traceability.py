"""Traceability: every requirement, the test cases that check it, how they ran, what they found.

It answers the questions a release review asks: is every requirement tested, did every P1 case
pass, and which defects block which requirement. A metric is only reported when the run has the
records to measure it: with no test cases there is no ``requirements_without_tests``, so the
release gate shows "not measured" rather than a false zero.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

# The worst status wins when a case ran in several projects (chromium, mobile, ...).
_RANK = {"failed": 4, "flaky": 3, "skipped": 2, "passed": 1}


def build(records: Callable[[str], list[dict[str, Any]]]) -> dict[str, Any]:
    requirements = records("requirement")
    cases = records("test_case")
    results = records("test_result")
    # One defect per fingerprint: a later stage's copy (e.g. with its Jira key) wins.
    merged: dict[str, dict[str, Any]] = {}
    for d in records("defect"):
        key = d.get("tracker_key") or merged.get(d["fingerprint"], {}).get("tracker_key", "")
        merged[d["fingerprint"]] = {**d, "tracker_key": key}
    defects = list(merged.values())

    outcome: dict[str, dict[str, Any]] = {}
    for r in results:
        seen = outcome.get(r["test_id"])
        if seen is None or _RANK.get(r["status"], 0) > _RANK.get(seen["status"], 0):
            outcome[r["test_id"]] = r

    by_req: dict[str, dict[str, Any]] = {
        r["id"]: {
            "id": r["id"],
            "title": r["title"],
            "priority": r.get("priority", "P2"),
            "cases": [],
            "defects": [],
        }
        for r in requirements
    }
    for c in cases:
        row = by_req.setdefault(
            c["requirement_id"],
            {
                "id": c["requirement_id"],
                "title": "(not in the requirements read)",
                "priority": c.get("priority", "P2"),
                "cases": [],
                "defects": [],
            },
        )
        result = outcome.get(c["id"])
        row["cases"].append(
            {
                "id": c["id"],
                "title": c["title"],
                "priority": c.get("priority", "P2"),
                "technique": c.get("technique", ""),
                "origin": c.get("origin", ""),
                "result": result["status"] if result else ("not run" if results else "not run yet"),
                "message": result.get("message", "") if result else "",
            }
        )
    for d in defects:
        if d.get("requirement_id") in by_req:
            by_req[d["requirement_id"]]["defects"].append(d)

    rows = []
    for row in by_req.values():
        states = [c["result"] for c in row["cases"]]
        row["counts"] = {s: states.count(s) for s in sorted(set(states))}
        if not row["cases"]:
            row["state"] = "no tests"
        elif "failed" in states or row["defects"]:
            row["state"] = "failing"
        elif results and any(s.startswith("not run") for s in states):
            row["state"] = "partly run"
        elif results:
            row["state"] = "passing"
        else:
            row["state"] = "planned"
        rows.append(row)

    metrics: dict[str, float] = {}
    if cases:
        metrics["requirements_without_tests"] = sum(1 for r in rows if not r["cases"])
        metrics["test_cases"] = len(cases)
    if cases and results:
        p1 = [c for r in rows for c in r["cases"] if c["priority"] == "P1"]
        metrics["p1_tests_failing"] = sum(1 for c in p1 if c["result"] in ("failed", "not run"))
        metrics["tests_not_run"] = sum(
            1 for r in rows for c in r["cases"] if c["result"] == "not run"
        )
    return {
        "requirements": rows,
        "defects": defects,
        "metrics": metrics,
        "totals": {
            "requirements": len(rows),
            "test_cases": len(cases),
            "results": len(results),
            "defects": len(defects),
        },
    }
