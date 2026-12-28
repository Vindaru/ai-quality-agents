"""The common data model every agent and adapter speaks.

Agents never see a Jira issue, a GitHub check run or a JUnit file. Adapters translate those into
these types, so a new company means a new adapter, not new agents.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, Field


class RunStatus(StrEnum):
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    PASSED = "passed"
    FAILED = "failed"
    REJECTED = "rejected"  # a person said no at an approval gate


class TaskStatus(StrEnum):
    RUNNING = "running"
    PASSED = "passed"
    FAILED = "failed"
    INTERRUPTED = "interrupted"  # the process stopped mid-task; the task is run again on resume
    SENT_BACK = "sent_back"  # a reviewer sent the work back; the stage runs again with comments


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class Verdict(StrEnum):
    GO = "GO"
    GO_WITH_REVIEW = "GO WITH REVIEW"
    NO_GO = "NO-GO"


# --- work items, filled in by adapters --------------------------------------------------------


class AcceptanceCriterion(BaseModel):
    id: str
    text: str


class Requirement(BaseModel):
    id: str  # e.g. REQ-101 or a Jira key such as CARE-412
    title: str
    priority: str = "P2"
    source: str = ""  # where it came from: a file path, a Jira URL
    criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)


class TestCase(BaseModel):
    __test__: ClassVar[bool] = False  # not a pytest test class
    id: str
    requirement_id: str
    title: str
    technique: str = "acceptance"  # acceptance, boundary, partition, role, ...
    priority: str = "P2"
    source: str = ""  # the criterion or rule it checks, e.g. AC-101.1
    origin: str = "rule-engine"  # rule-engine, llm or human: a reviewer looks harder at llm
    status: str = "draft"  # draft -> approved -> automated


class TestResult(BaseModel):
    __test__: ClassVar[bool] = False  # not a pytest test class
    test_id: str
    status: str  # passed, failed, skipped, flaky
    requirement_id: str = ""
    project: str = ""  # browser, device or suite it ran in
    duration_ms: int = 0
    message: str = ""


class Defect(BaseModel):
    fingerprint: str  # same root cause -> same fingerprint -> one ticket, not twenty
    title: str
    category: str  # product-defect, environment, flaky, test-issue
    requirement_id: str = ""
    evidence: str = ""
    tracker_key: str = ""  # set once an issue tracker adapter files it
    test_id: str = ""  # the one case it is about, when the adapter knows it


# --- records of the wider QA flow (DESIGN.md section 8) -----------------------------------------


class Source(BaseModel):
    """A document or ticket requirements were read from, at a version."""

    id: str
    kind: str = "document"  # jira, prd, document, meeting-notes, openapi
    location: str = ""  # file path or URL
    version: str = ""
    sha256: str = ""  # of the text that was read, so a changed source is noticed


class Question(BaseModel):
    """Something no source answers. Asked once, in a batch, of the person who can answer."""

    id: str
    text: str
    ask: str = "product"  # product, business, dev, security
    requirement_ids: list[str] = Field(default_factory=list)
    blocking: bool = True  # no design starts while a blocking question is open
    status: str = "open"  # open, answered, blocked
    answer: str = ""
    sources: list[str] = Field(default_factory=list)  # where the gap was seen


class Flag(BaseModel):
    """A problem a person must clear before the baseline."""

    id: str
    kind: str  # untestable, conflict, not-sound, cross-product, sensitive-data, no-criteria
    text: str
    requirement_ids: list[str] = Field(default_factory=list)
    evidence: str = ""
    status: str = "open"  # open, cleared
    cleared_by: str = ""


class Plan(BaseModel):
    id: str
    scope: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)  # each with its reason
    test_types: list[str] = Field(default_factory=list)
    entry_criteria: list[str] = Field(default_factory=list)
    exit_criteria: list[str] = Field(default_factory=list)


class Estimate(BaseModel):
    id: str
    activity: str  # design, automation, execution, security, uat
    role: str = ""
    hours_p50: float = 0
    hours_p80: float = 0
    points: float = 0
    tokens: int = 0
    cost_usd: float = 0.0
    days: float = 0
    assumptions: list[str] = Field(default_factory=list)
    actual_hours: float | None = None


class WorkItem(BaseModel):
    """A task in the work breakdown, assigned to an agent or a person."""

    id: str
    title: str
    stage: str = ""
    assignee: str = ""  # agent name or person
    status: str = "planned"  # planned, in-progress, done
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)


class TestRun(BaseModel):
    """One execution of a case, manual or automated, with who ran it and the evidence."""

    __test__: ClassVar[bool] = False  # not a pytest test class

    id: str
    test_id: str
    mode: str = "automated"  # automated, manual, uat
    status: str = "passed"
    executed_by: str = ""
    evidence: list[str] = Field(default_factory=list)  # screenshots, logs, links
    notes: str = ""


class RiskAcceptance(BaseModel):
    id: str
    issue: str  # the defect, finding or gate it accepts
    owner: str
    reason: str
    expires: str  # ISO date: an expired acceptance is no longer valid


class Document(BaseModel):
    """A handoff document, for the person or team named in audience."""

    id: str
    title: str
    audience: str = "stakeholders"  # stakeholders, uat, ops, support, compliance
    path: str = ""
    version: str = ""


class Risk(BaseModel):
    score: float  # 0 (none) to 1 (do not ship)
    reasons: list[str] = Field(default_factory=list)


# --- records: what agents hand back, stored per run and stage ---------------------------------

RECORD_TYPES: dict[str, type[BaseModel]] = {
    "requirement": Requirement,
    "test_case": TestCase,
    "test_result": TestResult,
    "defect": Defect,
    "source": Source,
    "question": Question,
    "flag": Flag,
    "plan": Plan,
    "estimate": Estimate,
    "work_item": WorkItem,
    "test_run": TestRun,
    "risk_acceptance": RiskAcceptance,
    "document": Document,
}
_KIND = {cls: kind for kind, cls in RECORD_TYPES.items()}
_KEY = {"test_result": "test_id", "defect": "fingerprint"}  # every other kind: its id


def record_kind(record: BaseModel) -> str:
    try:
        return _KIND[type(record)]
    except KeyError:
        raise TypeError(f"{type(record).__name__} is not a record type") from None


def record_key(record: BaseModel) -> str:
    return str(getattr(record, _KEY.get(record_kind(record), "id")))
