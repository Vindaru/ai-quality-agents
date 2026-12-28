"""Pipeline definitions: which agents run, in what order, and where a person must approve.

A pipeline is a YAML file a team owns and reviews like code::

    name: careflow-release
    pack: healthcare
    stages:
      - name: requirements
        agent: requirements
        params: {path: ../qe-platform/requirements}
        approval: {prompt: "Are these the requirements in scope for this release?"}
      - name: unit-tests
        agent: command
        params: {cmd: [python, -m, pytest, -q]}
        retries: 1
      - name: test-design
        agent: ...
        review: {kind: design, risk: medium}   # who confirms follows `governance` (see below)

``approval`` asks anyone (or the listed approvers) once. ``review`` asks for each role the
project's governance profile names for that kind of work and risk: see qecore.governance.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator

from qecore.agents import get_agent
from qecore.governance import Governance, Review
from qecore.packs import load_pack


class Approval(BaseModel):
    prompt: str
    # Ask only when this metric of the stage is above 0, e.g. heals_awaiting_review.
    when: str | None = None
    # Who may decide, checked when the dashboard has single sign-on: emails or group:<name>.
    approvers: list[str] = Field(default_factory=list)


class Stage(BaseModel):
    name: str
    agent: str
    params: dict[str, Any] = Field(default_factory=dict)
    retries: int = Field(0, ge=0, le=5)
    continue_on_failure: bool = False  # record the failure and go on, so later stages still report
    approval: Approval | None = (
        None  # a person approves after the stage passes, before the next one
    )
    review: Review | None = None  # people in roles confirm, by risk and governance profile

    @field_validator("review")
    @classmethod
    def _one_gate(cls, review: Review | None, info: Any) -> Review | None:
        if review is not None and info.data.get("approval") is not None:
            raise ValueError("a stage has either approval or review, not both")
        return review

    @property
    def gated(self) -> bool:
        return self.approval is not None or self.review is not None

    @property
    def gate_when(self) -> str | None:
        gate = self.approval or self.review
        return gate.when if gate else None


class Pipeline(BaseModel):
    name: str
    description: str = ""
    pack: str = "generic"
    governance: Governance = Field(default_factory=Governance)
    stages: list[Stage]
    # Systems to tell how the run stands, e.g. [{github: {review_status: pending}}].
    notify: list[dict[str, dict[str, Any] | None]] = Field(default_factory=list)
    path: Path = Path(".")

    @field_validator("stages")
    @classmethod
    def _unique_names(cls, stages: list[Stage]) -> list[Stage]:
        names = [s.name for s in stages]
        if len(set(names)) != len(names):
            raise ValueError("stage names must be unique")
        if not stages:
            raise ValueError("a pipeline needs at least one stage")
        return stages

    @property
    def workdir(self) -> Path:
        return self.path.parent

    def stage(self, name: str) -> Stage:
        return next(s for s in self.stages if s.name == name)


def load_pipeline(path: str | Path) -> Pipeline:
    path = Path(path).resolve()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    pipeline = Pipeline(**raw, path=path)
    load_pack(pipeline.pack)  # fail now, not halfway through a run
    for stage in pipeline.stages:
        get_agent(stage.agent)
    from qecore.notify import NOTIFIERS

    for entry in pipeline.notify:
        for name in entry:
            if name not in NOTIFIERS:
                raise ValueError(
                    f"unknown notifier {name!r}; known: {', '.join(sorted(NOTIFIERS))}"
                )
    return pipeline
