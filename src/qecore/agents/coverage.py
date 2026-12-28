"""A coverage map: the team's own table of test cases, and the tests that prove each one.

Many teams keep their cases in a sheet or a markdown table rather than a test tool. This reads
such a table, finds each case's proof in the test reports, and hands the platform requirements,
test cases and results it can trace::

    - name: coverage
      agent: coverage_map
      params:
        root: ../claimstream
        map: docs/TEST_COVERAGE.md
        results: ["*/target/surefire-reports/*.xml", "reports/pytest.xml"]
        evals: ["claims-copilot/runs/*.json"]
        p1: [ELG, DED, ACC, PHI]

The table needs a case id column, a title column, a state column and a proof column (found by
their headings), under ``## Section`` headings that become the requirements. A heading that
starts with a requirement id (``## REQ-1 Refund window``) links its cases to that requirement,
so they trace to the written requirements; otherwise the case prefix (REF) is the requirement.
A proof is a test name in backticks (``RuleChainTest.method``, ``test_x.py::test_y``) or
``golden:<case>`` for an AI eval case. What a state means:

=================  ===========================================================================
Automated, Partly  the worst result of its proofs that ran; skipped or absent ones prove nothing
Live model         the AI eval run's result, from a real model only; a stand-in proves nothing
No test yet        a case nobody checks automatically: no result, counted as not automated
Known failure      the team says it does the wrong thing today: a failed result and a defect
=================  ===========================================================================
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent
from qecore.agents.junit import RANK, _since, find, index, read
from qecore.model import Defect, Requirement, TestCase, TestResult

CASE_ID = re.compile(r"^([A-Z][A-Z0-9]*)-\d+[A-Z]?$")
SECTION_REQ = re.compile(r"^([A-Z][A-Z0-9]*-\d+)\b[\s:.-]*(.*)$")
PROOF = re.compile(r"`([^`]+)`")
FAKE_MODEL = re.compile(r"fake|mock|stand-?in|heuristic", re.I)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _column(headers: list[str], *starts: str) -> int | None:
    for i, h in enumerate(headers):
        if h.lower().startswith(starts):
            return i
    return None


def parse_map(text: str) -> list[dict[str, Any]]:
    """Every case row under a ``## `` heading, with its section, state, proofs and note."""
    rows, section, cols = [], "", None
    for line in text.splitlines():
        if line.startswith("## "):
            section, cols = line[3:].strip(), None
            continue
        if not line.lstrip().startswith("|"):
            cols = None if not line.strip() else cols
            continue
        cells = _cells(line)
        if cols is None:
            case = _column(cells, "case", "id")
            what = _column(cells, "what", "title", "name")
            state = _column(cells, "state", "status")
            proof = _column(cells, "proof", "test")
            if None not in (case, what, state, proof):
                cols = (case, what, state, proof)
            continue
        if set(line.replace("|", "").strip()) <= {"-", ":", " "}:
            continue  # the |---|---| row
        case, what, state, proof = (cells[i] if i < len(cells) else "" for i in cols)
        match = CASE_ID.match(case)
        if not match or not section:
            continue
        names = PROOF.findall(proof)
        note = re.sub(r"\s+", " ", PROOF.sub("", proof.replace("<br>", " "))).strip(" -")
        rows.append(
            {
                "id": case,
                "prefix": match[1],
                "section": section,
                "title": what,
                "state": state.lower(),
                "proofs": names,
                "note": note,
            }
        )
    return rows


def load_evals(
    root: Path, globs: list[str], max_age: float | None, since: float = 0.0
) -> dict[str, Any] | None:
    """The newest AI eval run: ``{"model": ..., "results": {case_id: status}}``."""
    files, _ = find(root, globs, max_age, since)
    runs = []
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("results"), list):
            runs.append((str(data.get("started", "")), path, data))
    if not runs:
        return None
    started, path, data = max(runs, key=lambda r: (r[0], r[1].stat().st_mtime))
    status = {"PASS": "passed", "FAIL": "failed", "FLAKY": "flaky"}
    return {
        "file": str(path.relative_to(root)),
        "model": str(data.get("model", "")),
        "results": {
            str(r.get("id")): status.get(str(r.get("status", "")).upper(), "failed")
            for r in data["results"]
        },
    }


def resolve(row: dict[str, Any], tests: dict[str, Any], evals: dict[str, Any] | None):
    """(status, message) of each proof that ran, and why each other proof proves nothing here.

    A skipped test proves nothing, and neither does an eval answered by a stand-in model: the
    stand-in is not the product's model, so its pass or fail says nothing about the release.
    """
    found, unproven = [], {}
    for name in row["proofs"]:
        if name.startswith("golden:"):
            status = (evals or {}).get("results", {}).get(name.split(":", 1)[1])
            if not status:
                unproven[name] = "not in the eval run read"
            elif evals and FAKE_MODEL.search(evals["model"]):
                unproven[name] = f"{status} on the stand-in model {evals['model']}"
            else:
                found.append(
                    (status, f"eval {name} on {evals['model']}" if status != "passed" else "")
                )
            continue
        test = tests.get(name) or tests.get(re.sub(r"\[.*\]$|\(.*\)$", "", name))
        if test is None:
            unproven[name] = "not in the reports read"
        elif test.status == "skipped":
            unproven[name] = f"skipped: {test.message}" if test.message else "skipped"
        else:
            found.append((test.status, f"{name}: {test.message}" if test.message else ""))
    return found, unproven


@agent("coverage_map")
def coverage_map_agent(ctx: AgentContext) -> AgentResult:
    root = (ctx.workdir / ctx.params.get("root", ".")).resolve()
    rel = ctx.params.get("map")
    if not rel:
        raise ValueError("coverage_map: params.map must name the coverage table")
    rows = parse_map((root / rel).read_text(encoding="utf-8"))
    if not rows:
        raise ValueError(f"coverage_map: no case rows found in {rel}")
    max_age = ctx.params.get("max_age_minutes")
    since = _since(ctx)
    files, stale = find(root, ctx.params.get("results") or [], max_age, since)
    tests = index(read(files))
    evals = load_evals(root, ctx.params.get("evals") or [], max_age, since)
    p1 = set(ctx.params.get("p1") or [])
    mask = ctx.guard.mask

    requirements: dict[str, Requirement] = {}
    cases, results, defects = [], [], []
    counts: Counter[str] = Counter()
    unproven: dict[str, str] = {}
    for row in rows:
        linked = SECTION_REQ.match(row["section"])
        req_id = linked[1] if linked else row["prefix"]
        title = (linked[2] if linked else "") or row["section"]
        prio = "P1" if row["prefix"] in p1 or req_id in p1 else "P2"
        requirements.setdefault(
            req_id, Requirement(id=req_id, title=title, priority=prio, source=rel)
        )
        state = row["state"]
        known, untested = state.startswith("known"), state.startswith("no test")
        technique = re.sub(r"\W+", "-", state).strip("-")
        cases.append(
            TestCase(
                id=row["id"],
                requirement_id=req_id,
                title=row["title"],
                technique=technique,
                priority=prio,
                source=", ".join(row["proofs"]) or row["note"][:200],
                origin="human",
                status="draft" if untested or not row["proofs"] else "automated",
            )
        )
        found, missing = resolve(row, tests, evals)
        unproven.update(missing)
        if known:
            counts["known"] += 1
            ran = f" (its test: {found[0][0]})" if found else ""
            text = f"known failure: {row['note'] or row['title']}{ran}"
            results.append(
                TestResult(
                    test_id=row["id"],
                    status="failed",
                    requirement_id=req_id,
                    project="coverage map",
                    message=mask(text[:300]),
                )
            )
            defects.append(
                Defect(
                    # Exact: the shared fingerprint drops digits, and ELG-11 is not ELG-12.
                    fingerprint=hashlib.sha1(f"known-defect|{row['id']}".encode()).hexdigest()[:12],
                    title=f"{row['id']}: {row['title']}",
                    category="known-defect",
                    requirement_id=req_id,
                    test_id=row["id"],
                    evidence=mask(f"{rel}: {row['note']}"[:400]),
                )
            )
            continue
        if untested:
            counts["untested"] += 1
            continue
        if not found:
            counts["not_run"] += 1
            if any("stand-in" in missing[n] for n in row["proofs"] if n in missing):
                counts["stand_in"] += 1
            continue
        status = max((s for s, _ in found), key=RANK.__getitem__)
        notes = [m for s, m in found if s == status and m][:1]
        if missing:
            notes.append(f"{len(found)} of {len(found) + len(missing)} proofs ran")
        if state.startswith("partly") and row["note"]:
            notes.append(f"partly: {row['note']}")
        counts[status] += 1
        if status == "failed":
            counts["unexpected"] += 1
        results.append(
            TestResult(
                test_id=row["id"],
                status=status,
                requirement_id=req_id,
                project="evals" if state.startswith("live") else "junit",
                message=mask(" · ".join(notes)[:300]),
            )
        )

    # Tests that prove no case are recorded too, passing or not: a failure there is still a
    # failure, and their history lets root cause tell when one started failing.
    named = {n for r in rows for n in r["proofs"]}
    seen: set[int] = set()
    for test in tests.values():
        if id(test) in seen or test.keys & named:
            continue
        seen.add(id(test))
        counts["unmapped"] += test.status in ("failed", "flaky")
        results.append(
            TestResult(
                test_id=test.name,
                status=test.status,
                project="junit, in no case of the map",
                message=mask(test.message[:300]),
            )
        )

    total = len(rows)
    summary = (
        f"{total} cases in {len(requirements)} areas: {counts['passed']} proven passing, "
        f"{counts['unexpected']} failing, {counts['known']} known failures, "
        f"{counts['untested']} with no test, {counts['not_run']} whose tests did not run"
    )
    if counts["unmapped"]:
        n = counts["unmapped"]
        summary += (
            f"; {n} failing test{'s' if n != 1 else ''} that prove{'s' if n == 1 else ''} no case"
        )
    if stale:
        summary += f"; {len(stale)} stale reports left out"
    return AgentResult(
        passed=True,  # failing cases are the release gates' to judge, not a broken stage
        summary=summary,
        output={
            "reports": len(files),
            "stale": stale,
            "evals": {k: v for k, v in (evals or {}).items() if k != "results"},
            "unproven": dict(sorted(unproven.items())[:80]),
        },
        metrics={
            "cases": float(total),
            "cases_not_automated": float(counts["untested"]),
            "cases_not_run": float(counts["not_run"]),
            "known_defects": float(counts["known"]),
            "unexpected_failures": float(counts["unexpected"] + counts["unmapped"]),
            "cases_only_on_stand_in_model": float(counts["stand_in"]),
        },
        records=[*requirements.values(), *cases, *results, *defects],
    )
