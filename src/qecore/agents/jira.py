"""Jira agents: read requirements from issues, file the defects a run found.

    - name: requirements
      agent: jira_requirements
      params: {jql: 'project = CARE AND fixVersion = "2027.1" AND type = Story'}

    - name: defects-preview        # reads Jira only: what would be filed, what is already open
      agent: jira_defects
      params: {project: CARE}
      approval: {when: defects_to_file, prompt: File these defects in Jira?}

    - name: file-defects           # writes, after a person agreed
      agent: jira_defects
      params: {project: CARE, mode: file}

Everything sent to Jira goes through the pack's guard first: PHI never reaches the tracker.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent
from qecore.integrations.jira import JiraClient, issue_to_requirement, text_to_adf
from qecore.model import Defect

DEFAULT_CATEGORIES = ["product-defect", "quality-regression"]


# How agents get a client. Tests and the local demo replace this with a fake.
client_factory: Callable[[], JiraClient] = JiraClient.from_env


@agent("jira_requirements")
def jira_requirements_agent(ctx: AgentContext) -> AgentResult:
    jql = ctx.params.get("jql")
    if not jql:
        raise ValueError("jira_requirements: params.jql is required")
    jira = client_factory()
    reqs = [
        issue_to_requirement(i, jira.base_url)
        for i in jira.search(jql, int(ctx.params.get("limit", 500)))
    ]
    untestable = [r.id for r in reqs if not r.criteria]
    summary = f"{len(reqs)} issues, {sum(len(r.criteria) for r in reqs)} acceptance criteria"
    if untestable:
        summary += f"; no acceptance criteria in {', '.join(untestable[:10])}"
    return AgentResult(
        passed=bool(reqs) and not untestable,
        summary=summary if reqs else f"no issues match: {jql}",
        output={"jql": jql, "untestable": untestable},
        metrics={"requirements": len(reqs), "untestable_requirements": len(untestable)},
        records=reqs,
    )


def _description(ctx: AgentContext, d: dict[str, Any]) -> str:
    link = os.getenv("QE_DASHBOARD_URL", "")
    return "\n".join(
        line
        for line in [
            f"Found by the QE platform in run {ctx.run_id} ({ctx.stage}).",
            f"Requirement: {d.get('requirement_id') or 'not linked'}",
            f"Category: {d['category']}",
            f"Evidence: {d.get('evidence', '')}",
            f"Fingerprint: {d['fingerprint']} (the same root cause updates this issue)",
            f"Run: {link.rstrip('/')}/#run={ctx.run_id}" if link else "",
        ]
        if line
    )


@agent("jira_defects")
def jira_defects_agent(ctx: AgentContext) -> AgentResult:
    project = ctx.params.get("project")
    mode = ctx.params.get("mode", "preview")
    if not project or mode not in ("preview", "file"):
        raise ValueError("jira_defects: params.project is required and mode is preview or file")
    categories = ctx.params.get("categories", DEFAULT_CATEGORIES)
    jira = client_factory()

    seen: dict[str, dict[str, Any]] = {}
    for d in ctx.records("defect"):
        if d["category"] in categories:
            seen[d["fingerprint"]] = d  # a later stage's copy of the same defect wins
    plan = []
    for fp, d in seen.items():
        label = f"qe-fp-{fp}"
        open_issues = jira.search(
            f'project = "{project}" AND labels = "{label}" AND statusCategory != Done', limit=1
        )
        plan.append(
            {
                "defect": d,
                "label": label,
                "existing": open_issues[0]["key"] if open_issues else None,
            }
        )

    new = [p for p in plan if not p["existing"]]
    again = [p for p in plan if p["existing"]]
    metrics = {"defects_to_file": float(len(new)), "defects_seen_again": float(len(again))}
    rows = [
        {
            "fingerprint": p["defect"]["fingerprint"],
            "title": p["defect"]["title"],
            "requirement": p["defect"].get("requirement_id", ""),
            "existing": p["existing"],
        }
        for p in plan
    ]
    if mode == "preview":
        parts = [f"{len(new)} new defects to file", f"{len(again)} already open in Jira"]
        return AgentResult(
            True,
            "; ".join(parts) + " (preview: nothing written)",
            {"project": project, "plan": rows},
            metrics,
        )

    filed = []
    for p in plan:
        d = ctx.guard.mask(p["defect"])
        if p["existing"]:
            key = p["existing"]
            jira.comment(key, f"Seen again in run {ctx.run_id}.\n" + _description(ctx, d))
        else:
            fields = {
                "project": {"key": project},
                "issuetype": {"name": ctx.params.get("issue_type", "Bug")},
                "summary": d["title"][:250],
                "description": text_to_adf(_description(ctx, d)),
                "labels": [p["label"], "qe-platform", *ctx.params.get("labels", [])],
            }
            key = jira.create_issue(fields)
            req = d.get("requirement_id", "")
            for old, new_prefix in (ctx.params.get("link_prefix") or {}).items():
                if req.startswith(f"{old}-"):  # e.g. REQ-102 in the repo is CARE-102 in Jira
                    req = f"{new_prefix}-{req[len(old) + 1 :]}"
            if req.startswith(f"{project}-"):  # the requirement is an issue in the same project
                jira.link(key, req)
        filed.append(
            Defect(**{k: v for k, v in d.items() if not k.startswith("_")} | {"tracker_key": key})
        )
    keys = ", ".join(f.tracker_key for f in filed) or "none"
    return AgentResult(
        True,
        f"filed {len(new)} new, commented on {len(again)} open: {keys}",
        {"project": project, "plan": rows},
        metrics,
        records=filed,
    )
