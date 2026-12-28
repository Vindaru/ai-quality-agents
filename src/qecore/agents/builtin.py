"""Built-in agents that work for any company.

* ``requirements``: reads requirement documents into the common ``Requirement`` model (a file
  adapter; Jira and Azure Boards adapters produce the same model).
* ``command``: runs an existing tool (a test suite, an eval, a scanner) and reads its exit code
  and the metrics it prints. This is how the platform reuses what a team already has.
* ``release_readiness``: applies the domain pack's release gates to the metrics the earlier stages
  reported and gives GO, GO WITH REVIEW or NO-GO, with the reasons.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from qecore.agents import AgentContext, AgentResult, agent
from qecore.model import AcceptanceCriterion, Requirement, Verdict

_REQ_HEADING = re.compile(r"^#\s+(?P<id>[A-Z][A-Z0-9]*-\d+)\s+(?P<title>.+)$", re.M)
_PRIORITY = re.compile(r"^Priority:\s*(\S+)", re.M | re.I)
_CRITERION = re.compile(r"^-\s+(?P<id>AC-[\d.]+)\s+(?P<text>.+)$", re.M)


def parse_requirement(path: Path) -> Requirement | None:
    text = path.read_text(encoding="utf-8")
    head = _REQ_HEADING.search(text)
    if not head:
        return None
    rules_block = text.split("## Business rules", 1)[1] if "## Business rules" in text else ""
    rules = [line[2:].strip() for line in rules_block.splitlines() if line.startswith("- ")]
    priority = _PRIORITY.search(text)
    return Requirement(
        id=head["id"],
        title=head["title"].strip(),
        priority=priority[1] if priority else "P2",
        source=str(path),
        criteria=[
            AcceptanceCriterion(id=m["id"], text=m["text"].strip())
            for m in _CRITERION.finditer(text)
        ],
        rules=rules,
    )


@agent("requirements")
def requirements_agent(ctx: AgentContext) -> AgentResult:
    folder = (ctx.workdir / ctx.params.get("path", "requirements")).resolve()
    reqs = [
        r
        for p in sorted(folder.glob(ctx.params.get("glob", "*.md")))
        if (r := parse_requirement(p))
    ]
    untestable = [r.id for r in reqs if not r.criteria]
    criteria = sum(len(r.criteria) for r in reqs)
    passed = bool(reqs) and not untestable
    if not reqs:
        summary = f"no requirements found in {folder}"
    elif untestable:
        summary = f"{len(reqs)} requirements; no acceptance criteria in {', '.join(untestable)}"
    else:
        rules = sum(len(r.rules) for r in reqs)
        summary = f"{len(reqs)} requirements, {criteria} acceptance criteria, {rules} rules"
    return AgentResult(
        passed=passed,
        summary=summary,
        output={
            "requirements": [
                r.model_dump(exclude={"criteria"}) | {"criteria": len(r.criteria)} for r in reqs
            ]
        },
        metrics={
            "requirements": len(reqs),
            "acceptance_criteria": criteria,
            "untestable_requirements": len(untestable),
        },
    )


@agent("command")
def command_agent(ctx: AgentContext) -> AgentResult:
    """Run a command given as a list (never through a shell). Commands come from the pipeline
    file, which is reviewed configuration; an agent's or a model's output never becomes one."""
    cmd = ctx.params["cmd"]
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
        raise ValueError("command agent: params.cmd must be a non-empty list of strings")
    if cmd[0] == "python":  # the interpreter running the platform, so its virtualenv is used
        cmd = [sys.executable, *cmd[1:]]
    cwd = (ctx.workdir / ctx.params.get("cwd", ".")).resolve()
    ctx.log(f"$ {' '.join(cmd)}  (in {cwd})")
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=float(ctx.params.get("timeout", 600)),
        )
        out, code = proc.stdout + proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        out, code = f"{exc.stdout or ''}{exc.stderr or ''}\ntimed out after {exc.timeout} s", -1
    except FileNotFoundError:
        out, code = f"command not found: {cmd[0]}", 127

    metrics: dict[str, float] = {}
    for name, pattern in (ctx.params.get("metrics") or {}).items():
        if match := re.search(pattern, out, re.M):
            metrics[name] = float(match[1])
    tail = ctx.guard.mask("\n".join(out.rstrip().splitlines()[-int(ctx.params.get("tail", 25)) :]))
    passed = code in ctx.params.get("pass_codes", [0])
    last = next((line for line in reversed(tail.splitlines()) if line.strip()), "")
    return AgentResult(
        passed=passed,
        summary=f"exit {code}: {last[:160]}" if last else f"exit {code}",
        output={"exit_code": code, "tail": tail},
        metrics=metrics,
    )


@agent("release_readiness")
def release_readiness_agent(ctx: AgentContext) -> AgentResult:
    """Every blocking gate must be measured and within bounds for GO. A blocking gate nobody
    measured gives GO WITH REVIEW, never GO: an unmeasured risk is not a passed one."""
    metrics: dict[str, float] = {}
    for out in ctx.outputs.values():
        for name, value in (out.get("metrics") or {}).items():
            metrics[name] = metrics.get(name, 0) + value
    metrics["failed_stages"] = sum(1 for s in ctx.statuses.values() if s == "failed")

    rows, blockers, review = [], [], []
    for gate in ctx.pack.release_gates.values():
        value = metrics.get(gate.metric)
        if value is None:
            state = "not measured"
            (review if gate.blocks else []).append(f"{gate.metric} not measured")
        elif value > gate.max:
            state = "fail"
            (blockers if gate.blocks else review).append(
                f"{gate.metric} = {value:g} (max {gate.max:g})"
            )
        else:
            state = "pass"
        rows.append(
            {
                "gate": gate.metric,
                "max": gate.max,
                "value": value,
                "state": state,
                "blocks": gate.blocks,
            }
        )

    verdict = Verdict.NO_GO if blockers else Verdict.GO_WITH_REVIEW if review else Verdict.GO
    reasons = blockers or review or ["every gate measured and within bounds"]
    return AgentResult(
        passed=verdict != Verdict.NO_GO,
        summary=f"{verdict.value}: {'; '.join(reasons)}",
        output={
            "verdict": verdict.value,
            "gates": rows,
            "reasons": reasons,
            "pack": ctx.pack.lineage,
        },
    )
