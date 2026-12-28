"""A small in-memory Jira for tests and demos. Not for production.

It serves the Jira Cloud endpoints the platform uses, with the same shapes, so the real client
runs against it unchanged::

    python -m qecore.integrations.fake_jira --port 8095 --seed-from qe-platform/requirements
    export JIRA_BASE_URL=http://127.0.0.1:8095 JIRA_EMAIL=demo@example.com JIRA_API_TOKEN=demo

JQL is a strict subset: clauses joined by AND, each ``field = value`` or ``field != value`` on
project, key, labels, type and statusCategory. Anything else is a 400, so a typo in a pipeline
fails instead of matching every issue.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

CLAUSE = re.compile(r'^\s*(\w+)\s*(!=|=)\s*"?([^"]+?)"?\s*$')


class FakeJira:
    def __init__(self, project: str = "CARE", email: str = "demo@example.com", token: str = "demo"):
        self.project, self.email, self.token = project, email, token
        self.issues: dict[str, dict[str, Any]] = {}
        self.comments: dict[str, list[str]] = {}
        self.links: list[tuple[str, str, str]] = []
        self._next = 1
        self._lock = threading.Lock()

    # --- data -----------------------------------------------------------------------------------

    def add(
        self,
        summary: str,
        description: str,
        *,
        type_: str = "Story",
        priority: str = "Medium",
        labels: list[str] | None = None,
        status: str = "To Do",
        key: str | None = None,
    ) -> str:
        from qecore.integrations.jira import text_to_adf

        with self._lock:
            key = key or f"{self.project}-{self._next}"
            self._next = max(self._next, int(key.rsplit("-", 1)[1])) + 1
            self.issues[key] = {
                "key": key,
                "fields": {
                    "summary": summary,
                    "description": description
                    if isinstance(description, dict)
                    else text_to_adf(description),
                    "priority": {"name": priority},
                    "labels": labels or [],
                    "issuetype": {"name": type_},
                    "status": {
                        "name": status,
                        "statusCategory": {"key": "done" if status == "Done" else "new"},
                    },
                },
            }
        return key

    def seed_from_markdown(self, folder: Path) -> list[str]:
        """Turn requirement files (# REQ-101 Title, Priority:, - AC-101.1 ...) into stories."""
        keys = []
        for path in sorted(folder.glob("REQ-*.md")):
            text = path.read_text(encoding="utf-8")
            head = re.search(r"^#\s+REQ-(\d+)\s+(.+)$", text, re.M)
            if not head:
                continue
            prio = "High" if re.search(r"^Priority:\s*P1", text, re.M) else "Medium"
            body = text.split("\n", 1)[1].replace("## Acceptance criteria", "Acceptance criteria")
            body = re.sub(r"^- AC-[\d.]+\s+", "- ", body, flags=re.M)
            keys.append(
                self.add(head[2].strip(), body, priority=prio, key=f"{self.project}-{head[1]}")
            )
        return keys

    def matches(self, issue: dict[str, Any], jql: str) -> bool:
        f = issue["fields"]
        values = {
            "project": [issue["key"].split("-")[0]],
            "key": [issue["key"]],
            "labels": f["labels"],
            "type": [f["issuetype"]["name"]],
            "issuetype": [f["issuetype"]["name"]],
            "statuscategory": [
                "Done" if f["status"]["statusCategory"]["key"] == "done" else "To Do"
            ],
        }
        for clause in re.split(r"\s+AND\s+", jql.strip(), flags=re.I):
            m = CLAUSE.match(clause)
            if not m or m[1].lower() not in values:
                raise ValueError(f"unsupported JQL clause: {clause!r}")
            hit = m[3].lower() in [v.lower() for v in values[m[1].lower()]]
            if hit != (m[2] == "="):
                return False
        return True

    # --- HTTP -----------------------------------------------------------------------------------

    def handle(self, method: str, path: str, headers: dict[str, str], body: Any) -> tuple[int, Any]:
        expected = base64.b64encode(f"{self.email}:{self.token}".encode()).decode()
        if headers.get("Authorization") != f"Basic {expected}":
            return 401, {"errorMessages": ["authentication required"]}
        url = urllib.parse.urlparse(path)
        query = dict(urllib.parse.parse_qsl(url.query))
        if method == "GET" and url.path == "/rest/api/3/search/jql":
            try:
                found = [i for i in self.issues.values() if self.matches(i, query.get("jql", ""))]
            except ValueError as exc:
                return 400, {"errorMessages": [str(exc)]}
            start = int(query.get("nextPageToken", 0))
            size = int(query.get("maxResults", 50))
            page = found[start : start + size]
            more = start + size < len(found)
            return 200, {
                "issues": page,
                "isLast": not more,
                **({"nextPageToken": str(start + size)} if more else {}),
            }
        if method == "POST" and url.path == "/rest/api/3/issue":
            f = body["fields"]
            if f["project"]["key"] != self.project:
                return 400, {"errors": {"project": "project does not exist"}}
            key = self.add(
                f["summary"],
                f["description"],
                type_=f["issuetype"]["name"],
                labels=f.get("labels", []),
            )
            return 201, {"key": key, "id": key}
        if m := re.fullmatch(r"/rest/api/3/issue/([A-Z]+-\d+)/comment", url.path):
            if m[1] not in self.issues:
                return 404, {"errorMessages": ["issue does not exist"]}
            from qecore.integrations.jira import adf_to_text

            self.comments.setdefault(m[1], []).append(adf_to_text(body["body"]).strip())
            return 201, {"id": str(len(self.comments[m[1]]))}
        if method == "POST" and url.path == "/rest/api/3/issueLink":
            ends = (body["inwardIssue"]["key"], body["outwardIssue"]["key"])
            if any(k not in self.issues for k in ends):
                return 404, {"errorMessages": ["issue does not exist"]}
            self.links.append((*ends, body["type"]["name"]))
            return 201, None
        if m := re.fullmatch(r"/rest/api/3/issue/([A-Z]+-\d+)", url.path):
            issue = self.issues.get(m[1])
            return (200, issue) if issue else (404, {"errorMessages": ["issue does not exist"]})
        return 404, {"errorMessages": [f"not served by the fake: {method} {url.path}"]}

    def serve(self, port: int = 0) -> ThreadingHTTPServer:
        jira = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                status, out = jira.handle(self.command, self.path, dict(self.headers), body)
                data = json.dumps(out).encode() if out is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _reply

            def log_message(self, *args: Any) -> None:  # quiet
                pass

        server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


def main() -> None:
    parser = argparse.ArgumentParser(description="In-memory Jira for demos and tests")
    parser.add_argument("--port", type=int, default=8095)
    parser.add_argument("--project", default="CARE")
    parser.add_argument(
        "--seed-from", type=Path, help="folder of REQ-*.md files to load as stories"
    )
    args = parser.parse_args()
    jira = FakeJira(args.project)
    if args.seed_from:
        print("seeded", ", ".join(jira.seed_from_markdown(args.seed_from)))
    server = jira.serve(args.port)
    print(
        f"fake Jira on http://127.0.0.1:{server.server_port}"
        f"  (user {jira.email}, token {jira.token})"
    )
    threading.Event().wait()


if __name__ == "__main__":
    main()
