"""Agents: each one has one job, takes a context and returns a result.

Agents are registered by name, so a pipeline file can use them without code changes:

    stages:
      - name: unit-tests
        agent: command
        params: {cmd: [python, -m, pytest, -q]}
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from qecore.guard import SensitiveDataGuard
from qecore.packs import Pack


@dataclass
class AgentContext:
    run_id: str
    stage: str
    params: dict[str, Any]
    workdir: Path  # the folder the pipeline file is in; relative paths resolve from here
    outputs: dict[str, dict[str, Any]]  # outputs of the stages that already ran, by stage name
    statuses: dict[str, str]  # status of each stage that already ran
    pack: Pack
    guard: SensitiveDataGuard
    run_started: float = 0.0  # when this run began: files older than it are not this run's
    log: Callable[[str], None] = lambda message: None
    # Records earlier stages of this run produced, by kind: requirement, test_case, ...
    records: Callable[[str], list[dict[str, Any]]] = lambda kind: []
    # The same kind of records from earlier finished runs of this pipeline, newest first, each
    # with _run, _started and _verdict. Root cause and risk read the past from here.
    history: Callable[[str], list[dict[str, Any]]] = lambda kind: []
    # Earlier finished runs of this pipeline, newest first.
    past_runs: Callable[[], list[dict[str, Any]]] = lambda: []
    # This run's approvals so far (the red team checks its sign-off here).
    approvals: Callable[[], list[dict[str, Any]]] = lambda: []
    # Write an event to the run's audit trail, masked: event("redteam.attempt", target=...).
    event: Callable[..., None] = lambda kind, **data: None
    # Report progress while working, counted in work items: progress(30, 45) is 67%.
    progress: Callable[[int, int], None] = lambda done, planned: None
    # Each time reviewers sent this stage's work back, oldest first: by, role, note, at.
    feedback: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class AgentResult:
    passed: bool
    summary: str
    output: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)  # numbers the release gates read
    tokens: int = 0  # total; when 0, tokens_in + tokens_out
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls: dict[str, int] = field(default_factory=dict)  # tool name -> calls
    tool_failures: int = 0
    work_done: int = 0  # work items finished, e.g. cases designed
    work_planned: int = 0  # work items planned; 0 means "not counted"
    # The person whose work this is, when a person made or edited it. Stored unmasked (like a
    # reviewer's name), because that person may not confirm it at a review gate.
    author: str = ""
    # Requirement, TestCase, TestResult and Defect objects. A rerun of the stage replaces them.
    records: list[BaseModel] = field(default_factory=list)

    def usage(self) -> dict[str, Any]:
        """What the agent used, as the dashboard and the ledger show it."""
        planned = self.work_planned
        return {
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "tokens": self.tokens or self.tokens_in + self.tokens_out,
            "cost_usd": round(self.cost_usd, 6),
            "tool_calls": dict(self.tool_calls),
            "tool_calls_total": sum(self.tool_calls.values()),
            "tool_failures": self.tool_failures,
            "work_done": self.work_done,
            "work_planned": planned,
            "progress": round(100 * min(self.work_done, planned) / planned) if planned else None,
        }


Agent = Callable[[AgentContext], AgentResult]
REGISTRY: dict[str, Agent] = {}


def agent(name: str) -> Callable[[Agent], Agent]:
    def register(fn: Agent) -> Agent:
        REGISTRY[name] = fn
        return fn

    return register


def get_agent(name: str) -> Agent:
    from qecore.agents import (  # noqa: F401
        builtin,
        careflow,
        coverage,
        evals,
        jira,
        junit,
        rca,
        risk,
        shield,
    )
    from qecore.redteam import ai, appsec, scope  # noqa: F401 - register the agents

    if name not in REGISTRY:
        raise ValueError(f"unknown agent {name!r}; registered: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[name]
