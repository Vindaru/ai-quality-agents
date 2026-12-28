"""Governance: who must confirm a piece of work, from its risk and the project's profile.

A stage with a ``review`` block is confirmed by people in roles, not by "anyone":

    governance:
      profile: strict                 # lean, standard (default), strict or regulated
      team:                           # who holds each role: emails or group:<name>
        qa_lead: [group:qa-leads]
        security_lead: [sec.lead@example.com]
        qa_manager: [group:qa-managers]
      overrides:
        design: {high: [qa_lead, security_lead]}
        release: [qa_lead, security_lead, qa_manager]
    stages:
      - name: test-design
        agent: ...
        review: {kind: design, risk: medium, high_when: [p1_cases]}

The profile table is in DESIGN.md section 7. Two rules hold in every profile: a person cannot
confirm their own work or fill two roles at one gate, and an open critical security finding
needs the Security Lead at the release gate.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

ROLES = (
    "owner",  # the human owner of the agent that did the work
    "qa_lead",
    "security_lead",
    "qa_manager",
    "product_owner",
    "compliance",
    "stakeholder",
    "uat",
)
KINDS = (
    "clarification",
    "planning",
    "design",
    "engineering",
    "execution",
    "release",
    "handoff",
)
RISKS = ("low", "medium", "high")
PROFILES = ("lean", "standard", "strict", "regulated")

# For work stages (design, engineering, execution): "lead" means the lead of the stage's
# discipline, "leads" both leads.
_WORK = {
    "lean": {"low": ["owner"], "medium": ["owner"], "high": ["lead"]},
    "standard": {"low": ["owner"], "medium": ["lead"], "high": ["leads"]},
    "strict": {"low": ["owner"], "medium": ["lead"], "high": ["leads"]},
    "regulated": {"low": ["lead"], "medium": ["lead"], "high": ["leads"]},
}
_RELEASE = {
    "lean": ["lead"],
    "standard": ["qa_lead", "security_lead"],
    "strict": ["qa_lead", "security_lead", "qa_manager"],
    "regulated": ["qa_lead", "security_lead", "qa_manager", "compliance"],
}
_PLANNING = {
    "lean": ["qa_lead"],
    "standard": ["qa_lead", "security_lead"],
    "strict": ["qa_lead", "security_lead"],
    "regulated": ["qa_lead", "security_lead"],
}
# Metrics that mean an open critical security problem: the release then needs the Security
# Lead in every profile, and their decision cannot be outvoted.
SECURITY_METRICS = ["open_security_findings_high", "ai_attacks_succeeded", "redteam_findings_high"]


class Review(BaseModel):
    """A stage's review: what kind of work it is and how risky, so the profile can decide."""

    kind: Literal[
        "clarification", "planning", "design", "engineering", "execution", "release", "handoff"
    ]
    risk: Literal["low", "medium", "high"] = "medium"
    discipline: Literal["qa", "security", "both"] = "qa"
    prompt: str = ""
    # Raise the risk to high when any of these metrics of the stage is above 0.
    high_when: list[str] = Field(default_factory=list)
    # Ask only when this metric is above 0 (as for approval.when).
    when: str | None = None
    # Roles for this stage only, replacing what the profile says.
    roles: list[str] = Field(default_factory=list)

    @field_validator("roles")
    @classmethod
    def _known(cls, roles: list[str]) -> list[str]:
        return _check_roles(roles)


class Rules(BaseModel):
    author_cannot_approve: bool = True
    security_critical_needs: str = "security_lead"
    security_metrics: list[str] = Field(default_factory=lambda: list(SECURITY_METRICS))
    risk_acceptance_expires_days: int = Field(90, ge=1, le=365)

    @field_validator("author_cannot_approve")
    @classmethod
    def _always(cls, value: bool) -> bool:
        if not value:
            raise ValueError("author_cannot_approve cannot be turned off")
        return value

    @field_validator("security_critical_needs")
    @classmethod
    def _role(cls, value: str) -> str:
        _check_roles([value])
        return value


class Governance(BaseModel):
    profile: Literal["lean", "standard", "strict", "regulated"] = "standard"
    team: dict[str, list[str]] = Field(default_factory=dict)
    # kind -> roles, or kind -> {risk: roles}
    overrides: dict[str, list[str] | dict[str, list[str]]] = Field(default_factory=dict)
    rules: Rules = Field(default_factory=Rules)

    @field_validator("team")
    @classmethod
    def _team_roles(cls, team: dict[str, list[str]]) -> dict[str, list[str]]:
        _check_roles(list(team))
        return team

    @model_validator(mode="after")
    def _overrides(self) -> Governance:
        for kind, value in self.overrides.items():
            if kind not in KINDS:
                raise ValueError(f"unknown review kind {kind!r} in overrides; known: {KINDS}")
            by_risk = value if isinstance(value, dict) else {"any": value}
            for risk, roles in by_risk.items():
                if risk not in (*RISKS, "any"):
                    raise ValueError(f"unknown risk {risk!r} in overrides.{kind}")
                _check_roles(roles)
        return self


def _check_roles(roles: list[str]) -> list[str]:
    unknown = [r for r in roles if r not in ROLES]
    if unknown:
        raise ValueError(f"unknown role {unknown[0]!r}; known: {', '.join(ROLES)}")
    return roles


def stage_risk(review: Review, metrics: dict[str, Any]) -> str:
    if any((metrics.get(m) or 0) > 0 for m in review.high_when):
        return "high"
    return review.risk


def _expand(roles: list[str], discipline: str) -> list[str]:
    out: list[str] = []
    leads = {"qa": ["qa_lead"], "security": ["security_lead"]}.get(
        discipline, ["qa_lead", "security_lead"]
    )
    for role in roles:
        if role == "lead":
            out += leads
        elif role == "leads":
            out += ["qa_lead", "security_lead"]
        else:
            out.append(role)
    return list(dict.fromkeys(out))  # keep order, drop repeats


def required_roles(governance: Governance, review: Review, metrics: dict[str, Any]) -> list[str]:
    """The roles that must each confirm this stage's work, in order."""
    risk = stage_risk(review, metrics)
    override = governance.overrides.get(review.kind)
    if review.roles:
        roles = list(review.roles)
    elif isinstance(override, dict) and (risk in override or "any" in override):
        roles = list(override.get(risk, override.get("any", [])))
    elif isinstance(override, list):
        roles = list(override)
    elif review.kind == "release":
        roles = list(_RELEASE[governance.profile])
    elif review.kind == "planning":
        roles = list(_PLANNING[governance.profile])
    elif review.kind == "clarification":
        roles = ["product_owner"]
    elif review.kind == "handoff":
        roles = ["stakeholder", "uat"] if review.discipline != "security" else ["stakeholder"]
        if governance.profile == "regulated":
            roles.append("compliance")
    else:
        roles = list(_WORK[governance.profile][risk])
    roles = _expand(roles, review.discipline)
    needs = governance.rules.security_critical_needs
    if (
        review.kind == "release"
        and any((metrics.get(m) or 0) > 0 for m in governance.rules.security_metrics)
        and needs not in roles
    ):
        roles.append(needs)
    return roles


def holders(governance: Governance, role: str) -> list[str]:
    """Who may confirm as this role: emails or group:<name>. Empty means not configured."""
    return list(governance.team.get(role, []))
