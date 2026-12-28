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


@dataclass
class AgentResult:
    passed: bool
    summary: str
    output: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)  # numbers the release gates read
    tokens: int = 0
    cost_usd: float = 0.0
    # Requirement, TestCase, TestResult and Defect objects. A rerun of the stage replaces them.
    records: list[BaseModel] = field(default_factory=list)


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
