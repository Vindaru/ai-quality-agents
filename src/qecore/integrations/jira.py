"""Jira Cloud (REST API v3): requirements in, defects out.

Set ``JIRA_BASE_URL`` (https://your-site.atlassian.net), ``JIRA_EMAIL`` and ``JIRA_API_TOKEN`` in
the environment; the token is an Atlassian API token, sent with HTTP basic auth.

Defects are deduplicated by fingerprint without any local state: each issue the platform files
carries the label ``qe-fp-<fingerprint>``. The same root cause found again, in this run or in a
run a month later, gets a comment on the open issue instead of a new one.
"""

from __future__ import annotations

import base64
import os
import re
import urllib.parse
from dataclasses import dataclass
from typing import Any

from qecore.integrations import Http, request
from qecore.model import AcceptanceCriterion, Requirement

FIELDS = "summary,description,priority,labels,status,issuetype"
P1_PRIORITIES = {"highest", "high", "blocker", "critical"}


# --- Atlassian Document Format (ADF): Jira's rich text ----------------------------------------


def adf_to_text(node: Any) -> str:
    """Flatten ADF to plain text, one line per paragraph, list item or heading."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    kind = node.get("type")
    if kind == "text":
        return node.get("text", "")
    if kind == "hardBreak":
        return "\n"
    inner = "".join(adf_to_text(child) for child in node.get("content", []))
    if kind == "heading":
        return f"{'#' * node.get('attrs', {}).get('level', 2)} {inner.strip()}\n"
    if kind == "listItem":
        return f"- {inner.strip()}\n"
    if kind in ("paragraph", "codeBlock"):
        return inner.strip() + "\n"
    return inner


def text_to_adf(text: str) -> dict[str, Any]:
    """Plain text to ADF: one paragraph per line, blank lines dropped."""
    paragraphs = [
        {"type": "paragraph", "content": [{"type": "text", "text": line}]}
        for line in text.splitlines()
        if line.strip()
    ]
    return {"type": "doc", "version": 1, "content": paragraphs}


# --- requirements from issues -----------------------------------------------------------------

_SECTION = re.compile(r"^#*\s*acceptance criteria\s*:?\s*$", re.I)
_HEADING = re.compile(r"^(#+\s|[A-Z][\w ]{2,40}:\s*$)")
_AC_LINE = re.compile(r"^(?:[-*]\s*)?((?:AC[-\s]?\d+[.:)]?\s*)?(?:given|when|then)\b.*)$", re.I)
_AC_ID = re.compile(r"^(?:[-*]\s*)?AC[-\s]?(\d+)[.:)]?\s*", re.I)


def parse_criteria(key: str, text: str) -> tuple[list[AcceptanceCriterion], list[str]]:
    """Acceptance criteria are the bullets under an "Acceptance criteria" heading, or failing
    that any Given/When/Then lines. Bullets under a "Business rules" heading become rules."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    criteria, rules, section = [], [], ""
    for line in lines:
        if _SECTION.match(line):
            section = "ac"
            continue
        if re.match(r"^#*\s*business rules\s*:?\s*$", line, re.I):
            section = "rules"
            continue
        if _HEADING.match(line):
            section = ""
            continue
        if section == "rules" and line.startswith(("-", "*")):
            rules.append(line.lstrip("-* ").strip())
        elif (section == "ac" and line.startswith(("-", "*"))) or (
            section != "rules" and _AC_LINE.match(line)
        ):
            criteria.append(line)
    out, used = [], set()
    for n, line in enumerate(dict.fromkeys(criteria), start=1):
        found = _AC_ID.match(line)
        number = int(found[1]) if found else n
        while number in used:  # unnumbered criteria never take an explicit number
            number += 1
        used.add(number)
        out.append(
            AcceptanceCriterion(
                id=f"{key}.AC{number}", text=_AC_ID.sub("", line).lstrip("-* ").strip()
            )
        )
    return out, rules


def issue_to_requirement(issue: dict[str, Any], base_url: str) -> Requirement:
    fields = issue.get("fields", {})
    text = adf_to_text(fields.get("description"))
    criteria, rules = parse_criteria(issue["key"], text)
    priority = ((fields.get("priority") or {}).get("name") or "").lower()
    return Requirement(
        id=issue["key"],
        title=fields.get("summary", ""),
        priority="P1" if priority in P1_PRIORITIES else "P2",
        source=f"{base_url}/browse/{issue['key']}",
        criteria=criteria,
        rules=rules,
    )


# --- client ------------------------------------------------------------------------------------


@dataclass
class JiraClient:
    base_url: str
    email: str
    token: str
    http: Http = request

    @classmethod
    def from_env(cls, http: Http = request) -> JiraClient:
        missing = [v for v in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN") if not os.getenv(v)]
        if missing:
            raise RuntimeError(f"Jira is not configured: set {', '.join(missing)}")
        base = os.environ["JIRA_BASE_URL"].rstrip("/")
        if not base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
            raise RuntimeError("JIRA_BASE_URL must use https (http only for a local fake)")
        return cls(base, os.environ["JIRA_EMAIL"], os.environ["JIRA_API_TOKEN"], http)

    def __repr__(self) -> str:  # never print the token
        return f"JiraClient({self.base_url!r}, {self.email!r})"

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        auth = base64.b64encode(f"{self.email}:{self.token}".encode()).decode()
        return self.http(
            method, self.base_url + path, headers={"Authorization": f"Basic {auth}"}, body=body
        )

    def search(self, jql: str, limit: int = 500) -> list[dict[str, Any]]:
        """Issues matching a JQL query, following Jira's page tokens."""
        issues: list[dict[str, Any]] = []
        token = None
        while len(issues) < limit:
            query = {"jql": jql, "fields": FIELDS, "maxResults": min(100, limit - len(issues))}
            if token:
                query["nextPageToken"] = token
            page = self._call("GET", "/rest/api/3/search/jql?" + urllib.parse.urlencode(query))
            issues += page.get("issues", [])
            token = page.get("nextPageToken")
            if not token or page.get("isLast", True):
                break
        return issues

    def create_issue(self, fields: dict[str, Any]) -> str:
        return self._call("POST", "/rest/api/3/issue", {"fields": fields})["key"]

    def comment(self, key: str, text: str) -> None:
        self._call("POST", f"/rest/api/3/issue/{key}/comment", {"body": text_to_adf(text)})

    def link(self, from_key: str, to_key: str, kind: str = "Relates") -> None:
        self._call(
            "POST",
            "/rest/api/3/issueLink",
            {
                "type": {"name": kind},
                "inwardIssue": {"key": from_key},
                "outwardIssue": {"key": to_key},
            },
        )
