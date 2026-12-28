"""Root cause analysis: from a pile of failing tests to a few causes, each with a next step.

1. **Group.** Failures with the same error, once ids, numbers and paths are taken out, share a
   cause. Near-identical errors are merged too (token overlap, Jaccard >= 0.75), so
   "expected approved, received denied" and "expected approved, received pending" stay apart but
   two stack traces that differ by a line number do not.
2. **Look back.** Each test's results in earlier runs of the same pipeline say what kind of
   failure it is:
   - *new*: it passed last time and fails now, so this change is the first suspect;
   - *recurring*: it already failed before, so it is known and not caused by this change;
   - *flaky*: it passed and failed back and forth across runs without a fix;
   - *environment*: the error is about the infrastructure (connection refused, DNS, 502/503).
3. **Point at the change.** For a new failure, the changed files are ranked by how much they
   share with the failing tests: the requirement, the words in the test title, the files named in
   the stack trace.

Everything here is deterministic and explainable: each verdict says which evidence led to it.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent

ENVIRONMENT = re.compile(
    r"ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|getaddrinfo|connection refused|"
    r"connect(?:ion)? timed? ?out|\b50[23]\b|bad gateway|service unavailable|"
    r"too many connections|database .{0,30}(?:not available|starting up)|net::ERR_",
    re.I,
)
STOP = {
    "the",
    "and",
    "for",
    "with",
    "when",
    "then",
    "given",
    "that",
    "this",
    "from",
    "into",
    "test",
    "tests",
    "spec",
    "should",
    "expect",
    "expected",
    "received",
    "error",
    "src",
    "lib",
    "index",
    "main",
    "app",
    "true",
    "false",
    "null",
    "undefined",
    "value",
    "page",
    "case",
}


def signature(message: str) -> str:
    """The error with the parts that change from run to run taken out."""
    lines = []
    for line in message.replace(" · ", "\n").splitlines():
        line = line.strip()
        if line.startswith(("Call log", "at ")) or line.startswith('File "'):
            break  # the call log and stack frames differ run to run; the error above them does not
        if line:
            lines.append(line)
    text = " · ".join(lines[:4]) or "no message"
    text = re.sub(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "<id>", text, flags=re.I)
    text = re.sub(r"\b[0-9a-f]{12,}\b", "<hex>", text, flags=re.I)
    text = re.sub(r"(?<=[\s(=:])/[\w./-]+(?::\d+)*", "<path>", text)
    text = re.sub(r"\d+(?:\.\d+)?", "<n>", text)
    return re.sub(r"\s+", " ", text)[:240]


def _stem(word: str) -> str:
    """approves, approved, approve -> approv; reviewer -> review. Enough to match code to words."""
    for suffix in ("ing", "ed", "es", "er", "s"):
        if len(word) > len(suffix) + 4 and word.endswith(suffix):
            word = word[: -len(suffix)]
            break
    return word[:-1] if len(word) > 5 and word.endswith("e") else word


def _tokens(text: str) -> set[str]:
    words = re.split(r"[^A-Za-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text))
    return {_stem(w.lower()) for w in words if len(w) >= 3 and w.lower() not in STOP}


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 1.0


def group(failures: list[dict[str, Any]], threshold: float = 0.75) -> list[dict[str, Any]]:
    by_sig: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in failures:
        by_sig[signature(f.get("message", ""))].append(f)
    groups: list[dict[str, Any]] = []
    for sig, items in sorted(by_sig.items(), key=lambda kv: -len(kv[1])):
        toks = _tokens(sig.replace("<n>", " ").replace("<id>", " "))
        for g in groups:
            if _jaccard(toks, g["_tokens"]) >= threshold:
                g["results"] += items
                g["signatures"].append(sig)
                break
        else:
            groups.append({"signatures": [sig], "results": list(items), "_tokens": toks})
    return groups


def _flips(sequence: list[str]) -> int:
    runs = [s for s in sequence if s in ("passed", "failed")]
    return sum(1 for a, b in zip(runs, runs[1:], strict=False) if a != b)


def suspects(
    group_tokens: set[str], messages: str, changed: list[str], limit: int = 3
) -> list[dict[str, Any]]:
    ranked = []
    for path in changed:
        why, score = [], 0.0
        shared = sorted(group_tokens & _tokens(path))
        if shared:
            score += len(shared)
            why.append("shares " + ", ".join(shared[:4]))
        if Path(path).name in messages:
            score += 5
            why.append("named in the error")
        if score:
            ranked.append({"file": path, "score": score, "why": "; ".join(why)})
    return sorted(ranked, key=lambda r: (-r["score"], r["file"]))[:limit]


def analyse(
    results: list[dict[str, Any]],
    cases: dict[str, dict[str, Any]],
    defects: list[dict[str, Any]],
    history: list[dict[str, Any]],
    changed: list[str],
) -> list[dict[str, Any]]:
    """Root causes for this run's failing results, most tests first."""
    failing = [r for r in results if r.get("status") in ("failed", "flaky")]
    past: dict[str, list[tuple[str, str]]] = defaultdict(list)  # test -> [(run, status)], newest
    for h in history:
        past[h["test_id"]].append((h["_run"], h["status"]))
    causes = []
    for g in group(failing):
        tests = sorted({r["test_id"] for r in g["results"]})
        reqs = sorted({r.get("requirement_id", "") for r in g["results"]} - {""})
        messages = " ".join(r.get("message", "") for r in g["results"])
        words = set(g["_tokens"])
        for t in tests:
            words |= _tokens(t) | _tokens(cases.get(t, {}).get("title", ""))
        for r in reqs:
            words |= _tokens(r)

        flips = max(
            _flips(
                [r["status"] for r in g["results"] if r["test_id"] == t]
                + [s for _, s in past.get(t, [])]
            )
            for t in tests
        )
        last_seen = {
            t: next((s for _, s in past.get(t, []) if s in ("passed", "failed")), None)
            for t in tests
        }
        evidence: list[str] = []
        known = {d["test_id"] for d in defects if d.get("category") == "known-defect"}
        if tests and all(t in known for t in tests):
            verdict = "known"
            evidence.append("the team records it as wrong today (" + ", ".join(sorted(tests)) + ")")
        elif any(r["status"] == "flaky" for r in g["results"]) or flips >= 2:
            verdict = "flaky"
            evidence.append(f"result changed {flips} times across recent runs")
        elif ENVIRONMENT.search(messages):
            verdict = "environment"
            evidence.append(f"error names the infrastructure: {ENVIRONMENT.search(messages)[0]}")
        elif all(v == "passed" for v in last_seen.values()):
            verdict = "new"
            evidence.append("every test in this group passed in the previous run")
        elif any(v == "failed" for v in last_seen.values()):
            verdict = "recurring"
        else:
            verdict = "no history"
            evidence.append("no earlier run of these tests to compare with")

        since, failing_runs = None, 0
        if verdict == "recurring":
            t = next(t for t, v in last_seen.items() if v == "failed")
            for run, status in past[t]:
                if status != "failed":
                    break
                since, failing_runs = run, failing_runs + 1
            evidence.append(f"{t} has failed in the last {failing_runs} runs, since {since}")

        linked = [d for d in defects if d.get("requirement_id") in reqs]
        triage = sorted({d["category"] for d in linked})
        if triage:
            evidence.append("triage says " + ", ".join(triage))
        tracker = sorted({d["tracker_key"] for d in linked if d.get("tracker_key")})
        found = suspects(words, messages, changed) if verdict in ("new", "no history") else []
        causes.append(
            {
                "id": "RC-" + hashlib.sha1("|".join(g["signatures"]).encode()).hexdigest()[:8],
                "verdict": verdict,
                "signature": g["signatures"][0],
                "tests": tests,
                "requirements": reqs,
                "triage": triage,
                "tracker": tracker,
                "since": since,
                "failing_runs": failing_runs,
                "flips": flips,
                "suspects": found,
                "evidence": evidence,
                "next_step": _next_step(verdict, found, tracker, since, flips),
            }
        )
    return causes


def _next_step(verdict, found, tracker, since, flips) -> str:
    known = f" ({', '.join(tracker)})" if tracker else ""
    if verdict == "new":
        where = f"Start with {found[0]['file']}." if found else "No changed file matches it."
        return f"Started failing with this change. {where} Fix or revert before release."
    if verdict == "recurring":
        return f"Known since {since}{known}; not caused by this change. Track it, don't re-triage."
    if verdict == "known":
        return "A known defect, not caused by this change. Fix it, or accept it at sign-off."
    if verdict == "flaky":
        return (
            f"Passes and fails without a fix ({flips} changes). Fix the wait or the test data;"
            " quarantining it needs a person's OK."
        )
    if verdict == "environment":
        return "Infrastructure, not the product. Fix the environment and rerun."
    return "First run of these tests: nothing to compare with yet."


def changed_files(ctx: AgentContext) -> list[str]:
    for out in ctx.outputs.values():
        if "changed_files" in out:  # the release shield already read the change
            return list(out["changed_files"])
    base = ctx.params.get("base")
    if not base:
        return []
    if not re.fullmatch(r"[\w./-]+", base):
        raise ValueError("root_cause: base must be a branch, tag or commit")
    repo = (ctx.workdir / ctx.params.get("repo", "..")).resolve()
    out = subprocess.run(
        ["git", "diff", "--name-only", f"{base}...HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return out.stdout.split() if out.returncode == 0 else []


@agent("root_cause")
def root_cause_agent(ctx: AgentContext) -> AgentResult:
    results = ctx.records("test_result")
    cases = {c["id"]: c for c in ctx.records("test_case")}
    history = ctx.history("test_result")
    causes = analyse(results, cases, ctx.records("defect"), history, changed_files(ctx))
    counts = defaultdict(int)
    for c in causes:
        counts[c["verdict"]] += 1
    failing = sum(len(c["tests"]) for c in causes)
    if not causes:
        summary = f"no failing tests in {len(results)} results"
    else:
        parts = [f"{n} {v}" for v, n in sorted(counts.items(), key=lambda kv: -kv[1])]
        summary = f"{failing} failing tests, {len(causes)} root causes: {', '.join(parts)}"
        urgent = ["new", "flaky", "environment", "recurring", "no history", "known"]
        top = min(causes, key=lambda c: urgent.index(c["verdict"]) if c["verdict"] in urgent else 9)
        summary += f". {top['id']}: {top['next_step']}"
    runs = len({h["_run"] for h in history})
    return AgentResult(
        passed=True,  # analysis informs the release gate; it never fails the run itself
        summary=summary,
        output={"root_causes": causes, "history_runs": runs},
        metrics={
            "root_causes": float(len(causes)),
            "new_regressions": float(counts["new"]),
            "flaky_tests": float(sum(len(c["tests"]) for c in causes if c["verdict"] == "flaky")),
            "environment_failures": float(counts["environment"]),
        },
    )
