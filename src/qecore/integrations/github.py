"""GitHub REST API: commit statuses and one summary comment per pull request.

In GitHub Actions everything comes from the job's environment: ``GITHUB_TOKEN`` (give the job
``statuses: write`` and ``pull-requests: write``), ``GITHUB_REPOSITORY``, ``GITHUB_API_URL`` and
the event file, which names the pull request and its head commit.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qecore.integrations import Http, request


@dataclass
class Target:
    repo: str  # owner/name
    sha: str
    pr: int | None = None


def target_from_env() -> Target | None:
    repo, sha, pr = os.getenv("GITHUB_REPOSITORY"), os.getenv("GITHUB_SHA"), None
    event_path = os.getenv("GITHUB_EVENT_PATH")
    if event_path and Path(event_path).exists():
        event = json.loads(Path(event_path).read_text(encoding="utf-8"))
        if pull := event.get("pull_request"):
            pr, sha = pull["number"], pull["head"]["sha"]  # GITHUB_SHA is the merge commit there
    return Target(repo, sha, pr) if repo and sha else None


@dataclass
class GitHubClient:
    token: str
    api: str = "https://api.github.com"
    http: Http = request

    @classmethod
    def from_env(cls, http: Http = request) -> GitHubClient | None:
        token = os.getenv("GITHUB_TOKEN")
        return cls(token, os.getenv("GITHUB_API_URL", cls.api), http) if token else None

    def __repr__(self) -> str:
        return f"GitHubClient({self.api!r})"

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "qe-platform",
        }
        return self.http(method, self.api.rstrip("/") + path, headers=headers, body=body)

    def set_status(
        self, t: Target, state: str, description: str, context: str, url: str = ""
    ) -> None:
        body = {"state": state, "description": description[:140], "context": context}
        if url:
            body["target_url"] = url
        self._call("POST", f"/repos/{t.repo}/statuses/{t.sha}", body)

    def upsert_comment(self, t: Target, marker: str, text: str) -> str:
        """Keep one comment per marker on the pull request: edit it, or post it the first time."""
        if t.pr is None:
            raise ValueError("no pull request to comment on")
        body = f"{marker}\n{text}"
        for page in range(1, 11):
            comments = self._call(
                "GET", f"/repos/{t.repo}/issues/{t.pr}/comments?per_page=100&page={page}"
            )
            for c in comments or []:
                if marker in (c.get("body") or ""):
                    self._call(
                        "PATCH", f"/repos/{t.repo}/issues/comments/{c['id']}", {"body": body}
                    )
                    return "updated"
            if not comments or len(comments) < 100:
                break
        self._call("POST", f"/repos/{t.repo}/issues/{t.pr}/comments", {"body": body})
        return "posted"
