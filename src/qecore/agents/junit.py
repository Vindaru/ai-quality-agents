"""JUnit XML: the one test report format nearly every runner writes.

Maven Surefire, Gradle, pytest (``--junitxml``), Jest, Playwright, Go and .NET tools all write it,
so this reader is how the platform takes results from a stack it has no adapter for::

    - name: unit-tests
      agent: junit_results
      params: {results: ["*/target/surefire-reports/*.xml"], root: ../claimstream}

Each test is indexed under every name a person might write for it: ``RuleChainTest.method``,
``com.acme.RuleChainTest.method`` and ``test_file.py::test_name``. Parameters (``[1]``,
``(String, int)``) are dropped, and a parameterised test keeps its worst outcome.

Old reports are a trap: a stale file from last week reads as a passing test today, and so does
one from an hour ago when today's build stopped before that module. ``only_this_run: true``
leaves out every file written before the run began (``max_age_minutes`` is the looser
alternative, for reports a CI job hands over); both are listed as stale.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from qecore.agents import AgentContext, AgentResult, agent
from qecore.model import TestResult

RANK = {"failed": 3, "flaky": 2, "skipped": 1, "passed": 0}
_PARAMS = re.compile(r"\s*(\(.*\))?\s*(\[.*\])?\s*$")


@dataclass
class Test:
    __test__: ClassVar[bool] = False  # not a pytest test class

    name: str  # the canonical name: Class.method or path.py::test
    status: str
    message: str = ""
    duration_ms: int = 0
    file: str = ""
    keys: set[str] = field(default_factory=set)


def _base(name: str) -> str:
    return _PARAMS.sub("", name).strip()


def keys_for(classname: str, name: str) -> tuple[str, set[str]]:
    """Every name this test could be written as, and the one to show."""
    method = _base(name)
    parts = [p for p in classname.split(".") if p]
    keys = {method} if not parts else set()
    if parts:
        keys.add(f"{classname}.{method}")
        keys.add(f"{parts[-1]}.{method}")  # Java: the simple class name
        # pytest: the dotted module path, with any trailing parts being classes in the file.
        # Teams also write the shorter path from inside the package (test_x.py::test_y for
        # pkg/test_x.py::test_y): every tail of the module path is a key too. ``index`` drops a
        # key two tests share, so a short name never points at the wrong test.
        for i in range(1, len(parts) + 1):
            for j in range(i):
                path = "/".join(parts[j:i]) + ".py"
                keys.add("::".join([path, *parts[i:], method]))
    if not parts:
        return method, keys
    if method.startswith("test_") or any(p.startswith("test_") for p in parts):
        # pytest: the module path runs to the first capitalised part; the rest are classes.
        cut = next((i for i, p in enumerate(parts) if p[:1].isupper()), len(parts))
        return "::".join(["/".join(parts[:cut]) + ".py", *parts[cut:], method]), keys
    return f"{parts[-1]}.{method}", keys  # Java and most others: SimpleClass.method


def _status(case: ET.Element) -> tuple[str, str]:
    for tag, status in (("failure", "failed"), ("error", "failed"), ("skipped", "skipped")):
        node = case.find(tag)
        if node is not None:
            text = node.get("message") or (node.text or "")
            return status, " ".join(text.split())[:400]
    # Surefire records a test that passed on a rerun as flakyFailure / flakyError.
    if case.find("flakyFailure") is not None or case.find("flakyError") is not None:
        return "flaky", "passed on a rerun"
    return "passed", ""


def read(paths: list[Path]) -> dict[str, Test]:
    """All tests in these files, one per canonical name, each keeping its worst outcome."""
    tests: dict[str, Test] = {}
    for path in paths:
        root = ET.parse(path).getroot()
        for case in root.iter("testcase"):
            shown, keys = keys_for(case.get("classname", ""), case.get("name", ""))
            status, message = _status(case)
            ms = int(float(case.get("time") or 0) * 1000)
            seen = tests.get(shown)
            if seen is None:
                tests[shown] = Test(shown, status, message, ms, path.name, keys)
                continue
            seen.duration_ms += ms
            seen.keys |= keys
            if RANK[status] > RANK[seen.status]:
                seen.status, seen.message = status, message
    return tests


def index(tests: dict[str, Test]) -> dict[str, Test]:
    """Every name a test can be written as. A name two tests share is left out (each test's own
    full name always stays), so an ambiguous proof is "not found", never the wrong test."""
    owners: dict[str, set[int]] = {}
    for t in tests.values():
        for key in t.keys:
            owners.setdefault(key, set()).add(id(t))
    out = {key: t for t in tests.values() for key in t.keys if len(owners[key]) == 1}
    out.update({t.name: t for t in tests.values()})
    return out


def find(
    root: Path, globs: list[str], max_age_minutes: float | None, since: float = 0.0
) -> tuple[list[Path], list[str]]:
    """The report files to read, and the ones left out as stale: older than ``since`` (the run's
    start, with ``only_this_run``) or than ``max_age_minutes``."""
    files = sorted({p for g in globs for p in root.glob(g) if p.is_file()})
    cutoff = since
    if max_age_minutes:
        cutoff = max(cutoff, time.time() - float(max_age_minutes) * 60)
    if not cutoff:
        return files, []
    fresh = [p for p in files if p.stat().st_mtime >= cutoff]
    stale = [str(p.relative_to(root)) for p in files if p.stat().st_mtime < cutoff]
    return fresh, stale


def _since(ctx: AgentContext) -> float:
    """With ``only_this_run``, a report written before this run began is not this run's result.
    A build that stops at its first failing module leaves the others' old reports behind."""
    return ctx.run_started if ctx.params.get("only_this_run") else 0.0


@agent("junit_results")
def junit_results_agent(ctx: AgentContext) -> AgentResult:
    root = (ctx.workdir / ctx.params.get("root", ".")).resolve()
    globs = ctx.params.get("results") or []
    if not globs:
        raise ValueError("junit_results: params.results must list JUnit XML globs")
    files, stale = find(root, globs, ctx.params.get("max_age_minutes"), _since(ctx))
    tests = read(files)
    counts = Counter(t.status for t in tests.values())
    records = [
        TestResult(
            test_id=t.name,
            status=t.status,
            project=t.file,
            duration_ms=t.duration_ms,
            message=ctx.guard.mask(t.message),
        )
        for t in tests.values()
    ]
    note = f"; {len(stale)} stale reports left out" if stale else ""
    return AgentResult(
        passed=bool(tests),
        summary=f"{len(tests)} tests in {len(files)} reports: {counts['passed']} passed, "
        f"{counts['failed']} failed, {counts['flaky']} flaky, {counts['skipped']} skipped{note}",
        output={"reports": len(files), "stale": stale},
        metrics={f"tests_{k}": float(counts[k]) for k in RANK},
        records=records,
    )
