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
    log: Callable[[str], None] = lambda message: None


@dataclass
class AgentResult:
    passed: bool
    summary: str
    output: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, float] = field(default_factory=dict)  # numbers the release gates read
    tokens: int = 0
    cost_usd: float = 0.0


Agent = Callable[[AgentContext], AgentResult]
REGISTRY: dict[str, Agent] = {}


def agent(name: str) -> Callable[[Agent], Agent]:
    def register(fn: Agent) -> Agent:
        REGISTRY[name] = fn
        return fn

    return register


def get_agent(name: str) -> Agent:
    from qecore.agents import builtin  # noqa: F401 - registers the built-in agents

    if name not in REGISTRY:
        raise ValueError(f"unknown agent {name!r}; registered: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[name]
