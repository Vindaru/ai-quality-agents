"""The common data model every agent and adapter speaks.

Agents never see a Jira issue, a GitHub check run or a JUnit file. Adapters translate those into
these types, so a new company means a new adapter, not new agents.
"""

from __future__ import annotations

from enum import StrEnum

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
    id: str
    requirement_id: str
    title: str
    technique: str = "acceptance"  # acceptance, boundary, partition, role, ...
    priority: str = "P2"
    source: str = ""  # the criterion or rule it checks, e.g. AC-101.1
    origin: str = "rule-engine"  # rule-engine, llm or human: a reviewer looks harder at llm
    status: str = "draft"  # draft -> approved -> automated


class TestResult(BaseModel):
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


class Risk(BaseModel):
    score: float  # 0 (none) to 1 (do not ship)
    reasons: list[str] = Field(default_factory=list)


# --- records: what agents hand back, stored per run and stage ---------------------------------

RECORD_TYPES: dict[str, type[BaseModel]] = {
    "requirement": Requirement,
    "test_case": TestCase,
    "test_result": TestResult,
    "defect": Defect,
}
_KIND = {cls: kind for kind, cls in RECORD_TYPES.items()}
_KEY = {"requirement": "id", "test_case": "id", "test_result": "test_id", "defect": "fingerprint"}


def record_kind(record: BaseModel) -> str:
    try:
        return _KIND[type(record)]
    except KeyError:
        raise TypeError(f"{type(record).__name__} is not a record type") from None


def record_key(record: BaseModel) -> str:
    return str(getattr(record, _KEY[record_kind(record)]))
