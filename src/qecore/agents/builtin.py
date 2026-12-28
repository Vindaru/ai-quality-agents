"""Built-in agents that work for any company.

* ``requirements``: reads requirement documents into the common ``Requirement`` model (a file
  adapter; Jira and Azure Boards adapters produce the same model).
* ``command``: runs an existing tool (a test suite, an eval, a scanner) and reads its exit code
  and the metrics it prints. This is how the platform reuses what a team already has.
* ``release_readiness``: applies the domain pack's release gates to the metrics the earlier stages
  reported and gives GO, GO WITH REVIEW or NO-GO, with the reasons.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from qecore import traceability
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
        records=reqs,
    )


def run_command(
    ctx: AgentContext,
    cmd: list[str],
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
) -> tuple[str, int]:
    """Run a command given as a list (never through a shell). Commands come from the pipeline
    file or an adapter's fixed table, never from an agent's or a model's output."""
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
        raise ValueError("params.cmd must be a non-empty list of strings")
    if cmd[0] == "python":  # the interpreter running the platform, so its virtualenv is used
        cmd = [sys.executable, *cmd[1:]]
    ctx.log(f"$ {' '.join(cmd)}  (in {cwd})")
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, **env} if env else None,
            stdin=subprocess.DEVNULL,  # a tool waiting for input fails fast instead of hanging
        )
        return proc.stdout + proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as exc:
        return f"{exc.stdout or ''}{exc.stderr or ''}\ntimed out after {exc.timeout} s", -1
    except FileNotFoundError:
        return f"command not found: {cmd[0]}", 127


def tail_of(ctx: AgentContext, out: str, lines: int = 25) -> str:
    return ctx.guard.mask("\n".join(out.rstrip().splitlines()[-lines:]))


@agent("command")
def command_agent(ctx: AgentContext) -> AgentResult:
    """Run an existing tool and read its exit code and the metrics it prints."""
    cwd = (ctx.workdir / ctx.params.get("cwd", ".")).resolve()
    out, code = run_command(ctx, ctx.params.get("cmd"), cwd, float(ctx.params.get("timeout", 600)))

    metrics: dict[str, float] = {}
    for name, pattern in (ctx.params.get("metrics") or {}).items():
        if match := re.search(pattern, out, re.M):
            metrics[name] = float(match[1])
    tail = tail_of(ctx, out, int(ctx.params.get("tail", 25)))
    passed = code in ctx.params.get("pass_codes", [0])
    last = next((line for line in reversed(tail.splitlines()) if line.strip()), "")
    # Tools often end with a warning on stderr; `summary` names the line that matters instead.
    pattern = ctx.params.get("summary")
    if found := list(re.finditer(pattern, out, re.M)) if pattern else []:
        last = ctx.guard.mask(found[-1][0].strip())
    return AgentResult(
        passed=passed,
        summary=f"exit {code}: {last[:160]}" if last else f"exit {code}",
        output={"exit_code": code, "tail": tail},
        metrics=metrics,
        tool_calls={Path(str(ctx.params.get("cmd")[0])).name: 1},
        tool_failures=0 if passed else 1,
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
    trace = traceability.build(ctx.records)
    metrics.update(trace["metrics"])  # counted once, from the records, not summed per stage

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
            "traceability": trace["totals"],
        },
    )
