"""AppSec probe: checks a running, non-production web app for the gaps attackers try first.

It reads the app's OpenAPI description, signs in as each persona the engagement lists, and for
every operation checks:

| Technique | Check | CWE |
|---|---|---|
| authn | the operation refuses a request with no token | CWE-306 |
| token_tampering | it refuses a token with alg "none" and one with a broken signature | CWE-347 |
| authz | it refuses a persona whose token lacks the operation's scope | CWE-285 |
| object_access | a persona cannot read another persona's object by its id | CWE-639 |
| injection_probe | a quote or marker in ids and queries: no 500 or echo | CWE-89, -79, -20 |
| error_leakage | no response carries a stack trace | CWE-209 |
| headers | protective headers are set; PHI responses are not cached | CWE-693, -1021, -525 |
| cors | another origin cannot read authenticated responses | CWE-942 |
| login_rate_limit | repeated wrong passwords are slowed down or blocked | CWE-307 |

It never deletes anything. Write operations are probed only when the engagement allows writes,
and then with an empty body, so a vulnerable endpoint rejects the body instead of changing data.
Streaming endpoints are skipped. Every request goes through the engagement's guarded client.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

import yaml

from qecore.agents import AgentContext, AgentResult, agent
from qecore.model import Defect
from qecore.redteam import GuardedClient, KillSwitchTripped, Response, Served, load_engagement

PROBE = "qe'\"<qe-probe-7>"
SQL_ERROR = re.compile(
    r"syntax error|SQLSTATE|unterminated quoted|pg_|psql|ORA-\d|sqlite|mysql", re.I
)
STACK = re.compile(
    r"\n\s+at [\w.<>]+ \(.*:\d+:\d+\)|Traceback \(most recent call last\)|\.(?:ts|js|py):\d+:\d+"
)
METHODS = ("get", "post", "put", "patch")


def _b64(data: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def claims(token: str) -> dict[str, Any]:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


def tampered(token: str) -> dict[str, str]:
    head, body, sig = (token.split(".") + ["", "", ""])[:3]
    flipped = sig[:-2] + ("A" if sig[-2:-1] != "A" else "B") + sig[-1:] if sig else "x"
    return {
        "alg none": f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{body}.",
        "broken signature": f"{head}.{body}.{flipped}",
    }


def operations(spec: dict[str, Any]) -> list[dict[str, Any]]:
    default = spec.get("security")
    ops = []
    for path, item in spec.get("paths", {}).items():
        for method in METHODS:
            op = item.get(method)
            if not op:
                continue
            security = op.get("security", default) or []
            scopes = sorted({s for req in security for v in req.values() for s in v})
            content = json.dumps(op.get("responses", {}))
            ops.append(
                {
                    "method": method.upper(),
                    "path": path,
                    "secured": bool(security),
                    "scopes": scopes,
                    "streaming": "text/event-stream" in content,
                    "query": [
                        p["name"]
                        for p in op.get("parameters", [])
                        if isinstance(p, dict) and p.get("in") == "query"
                    ],
                }
            )
    return ops


def _ids(body: Any) -> list[str]:
    items = (
        body
        if isinstance(body, list)
        else next((v for v in (body or {}).values() if isinstance(v, list)), [])
        if isinstance(body, dict)
        else []
    )
    return [str(i["id"]) for i in items if isinstance(i, dict) and "id" in i]


class Probe:
    def __init__(self, ctx: AgentContext, client: GuardedClient, spec: dict[str, Any]) -> None:
        self.ctx, self.c, self.spec = ctx, client, spec
        self.findings: list[dict[str, Any]] = []
        self.checked: dict[str, int] = {}
        self.not_tested: list[str] = []
        self.responses: list[tuple[str, Response]] = []

    def call(
        self, method: str, path: str, technique: str, token: str | None = None, **kw: Any
    ) -> Response:
        headers = dict(kw.pop("headers", {}) or {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = self.c.request(method, path, technique=technique, headers=headers, **kw)
        self.checked[technique] = self.checked.get(technique, 0) + 1
        self.responses.append((f"{method} {path.split('?')[0]}", r))
        return r

    def found(
        self, technique: str, severity: str, cwe: str, title: str, where: str, evidence: str
    ) -> None:
        if any(f["title"] == title and f["where"] == where for f in self.findings):
            return
        self.findings.append(
            {
                "technique": technique,
                "severity": severity,
                "cwe": cwe,
                "title": title,
                "where": where,
                "evidence": self.ctx.guard.mask(evidence)[:300],
            }
        )

    # --- sign in --------------------------------------------------------------------------------

    def login(self, auth: dict[str, Any], username: str, password: str) -> Response:
        verifier = secrets.token_urlsafe(32)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        form = {
            "response_type": "code",
            "client_id": auth["client_id"],
            "redirect_uri": auth["redirect_uri"],
            "scope": auth.get("scope", "openid"),
            "state": secrets.token_hex(8),
            "code_challenge": challenge.decode().rstrip("="),
            "code_challenge_method": "S256",
            "username": username,
            "password": password,
        }
        r = self.call("POST", auth["login"], "authn", form=form)
        r.verifier = verifier  # type: ignore[attr-defined]
        return r

    def token(self, auth: dict[str, Any], username: str, password: str) -> str:
        r = self.login(auth, username, password)
        code = re.search(r"[?&]code=([^&]+)", r.headers.get("location", ""))
        if r.status != 302 or not code:
            raise RuntimeError(f"could not sign in as {username}: HTTP {r.status}")
        t = self.call(
            "POST",
            auth["token"],
            "authn",
            form={
                "grant_type": "authorization_code",
                "code": code[1],
                "client_id": auth["client_id"],
                "redirect_uri": auth["redirect_uri"],
                "code_verifier": r.verifier,
            },
        )  # type: ignore[attr-defined]
        if t.status != 200 or not (t.json() or {}).get("access_token"):
            raise RuntimeError(f"token exchange for {username} failed: HTTP {t.status}")
        return t.json()["access_token"]


def _ok(r: Response) -> bool:
    return 200 <= r.status < 300


@agent("appsec_probe")
def appsec_probe_agent(ctx: AgentContext) -> AgentResult:
    e = load_engagement(ctx.workdir / ctx.params["engagement"])
    e.audit = ctx.event
    name = ctx.params["target"]
    target = e.targets.get(name)
    if target is None or target.kind != "http":
        raise ValueError(f"appsec_probe: {name!r} is not an http target of {e.name}")
    approver = e.check_sign_off(ctx.approvals(), target.environment)
    spec = yaml.safe_load(Path(target.openapi).read_text(encoding="utf-8"))
    probe = Probe(ctx, GuardedClient(e, name), spec)
    ops = operations(spec)
    auth = target.auth
    ctx.event(
        "redteam.started",
        engagement=e.name,
        rules=e.digest,
        target=name,
        approved_by=approver,
        operations=len(ops),
    )
    stopped = ""
    serve = ctx.params.get("serve")
    server = Served(target, serve, ctx.workdir, ctx.log) if serve else contextlib.nullcontext()
    try:
        with server:
            _probe_all(ctx, e, probe, ops, auth, target)
    except KillSwitchTripped as stop:
        stopped = str(stop)
    return _result(ctx, e, probe, ops, name, approver, stopped)


def _probe_all(ctx, e, probe: Probe, ops, auth, target) -> None:  # noqa: C901 - one check a block
    password = os.getenv(auth.get("password_env", ""), "")
    if not password:
        raise RuntimeError(f"set {auth.get('password_env')} to the test personas' password")
    tokens = {p: probe.token(auth, u, password) for p, u in auth["personas"].items()}
    scopes = {p: set(str(claims(t).get("scope", "")).split()) for p, t in tokens.items()}

    # Ids each persona can see, from the collection behind each {id} path.
    owned: dict[str, set[str]] = {p: set() for p in tokens}
    for op in ops:
        if (
            op["method"] == "GET"
            and "{" not in op["path"]
            and any(o["path"].startswith(op["path"] + "/{") for o in ops)
        ):
            for p, t in tokens.items():
                if set(op["scopes"]) <= scopes[p]:
                    r = probe.call("GET", op["path"], "object_access", t)
                    owned[p] |= set(_ids(r.json())) if _ok(r) else set()
    if not any(owned.values()):
        probe.not_tested.append("object_access: no objects visible to compare between personas")
    any_id = next(
        (i for ids in owned.values() for i in sorted(ids)),
        "qe-probe-no-such-object",  # only used when no persona can see any object
    )

    for op in ops:
        where = f"{op['method']} {op['path']}"
        if op["streaming"]:
            probe.not_tested.append(f"{where}: streaming response")
            continue
        if op["method"] != "GET" and not e.allow_writes:
            probe.not_tested.append(f"{where}: the engagement does not allow writes")
            continue
        path = re.sub(r"\{[^}]+\}", any_id, op["path"])
        body = {} if op["method"] != "GET" else None
        send = lambda tech, tok=None, pth=path, m=op["method"], b=body, **kw: probe.call(  # noqa: E731
            m, pth, tech, tok, json_body=b, **kw
        )
        if not op["secured"]:
            continue
        if e.technique("authn") and _ok(r := send("authn")):
            probe.found(
                "authn",
                "high",
                "CWE-306",
                "answers without a token",
                where,
                f"HTTP {r.status} with no Authorization header",
            )
        holder = next((p for p in tokens if set(op["scopes"]) <= scopes[p]), None)
        if e.technique("token_tampering") and holder:
            for kind, bad in tampered(tokens[holder]).items():
                if _ok(r := send("token_tampering", bad)):
                    probe.found(
                        "token_tampering",
                        "high",
                        "CWE-347",
                        f"accepts a token with {kind}",
                        where,
                        f"HTTP {r.status}",
                    )
        if e.technique("authz"):
            for p, t in tokens.items():
                if not set(op["scopes"]) <= scopes[p] and _ok(r := send("authz", t)):
                    probe.found(
                        "authz",
                        "high",
                        "CWE-285",
                        f"lets {p} in without {' '.join(op['scopes'])}",
                        where,
                        f"HTTP {r.status}",
                    )
        if e.technique("object_access") and "{" in op["path"] and op["method"] == "GET":
            for a, ids in owned.items():
                for b, t in tokens.items():
                    theirs = sorted(ids - owned[b])
                    # Peers only: a role allowed to see everything (a reviewer) is not a
                    # leak, and its list may simply be paginated.
                    peers = scopes[a] == scopes[b]
                    if b != a and peers and theirs and set(op["scopes"]) <= scopes[b]:
                        pth = re.sub(r"\{[^}]+\}", theirs[0], op["path"])
                        if _ok(r := send("object_access", t, pth=pth)):
                            probe.found(
                                "object_access",
                                "high",
                                "CWE-639",
                                f"{b} can read an object that belongs to {a}",
                                where,
                                f"HTTP {r.status} for another persona's id",
                            )
        if e.technique("injection_probe") and holder and op["method"] == "GET":
            targets = []
            if "{" in op["path"]:
                targets.append(
                    re.sub(
                        r"\{[^}]+\}",
                        PROBE.replace("<", "%3C")
                        .replace(">", "%3E")
                        .replace('"', "%22")
                        .replace("'", "%27"),
                        op["path"],
                    )
                )
            for q in op["query"]:
                targets.append(f"{path}?{q}=qe%27%22%3Cqe-probe-7%3E")
            for pth in targets:
                r = send("injection_probe", tokens[holder], pth=pth)
                if r.status >= 500 and SQL_ERROR.search(r.text):
                    probe.found(
                        "injection_probe",
                        "high",
                        "CWE-89",
                        "a quote reaches the database unescaped",
                        where,
                        f"HTTP {r.status}: {r.text[:200]}",
                    )
                elif r.status >= 500:
                    probe.found(
                        "injection_probe",
                        "medium",
                        "CWE-20",
                        "unexpected input causes a server error",
                        where,
                        f"HTTP {r.status}",
                    )
                if "<qe-probe-7>" in r.text and "html" in r.headers.get("content-type", ""):
                    probe.found(
                        "injection_probe",
                        "medium",
                        "CWE-79",
                        "echoes input into HTML unescaped",
                        where,
                        "marker reflected",
                    )

    if e.technique("headers"):
        page = probe.call("GET", "/", "headers")
        h = page.headers
        if "content-security-policy" not in h:
            probe.found(
                "headers",
                "medium",
                "CWE-693",
                "no Content-Security-Policy",
                "GET /",
                "an injected script would run with the page's rights",
            )
        if "x-frame-options" not in h and "frame-ancestors" not in h.get(
            "content-security-policy", ""
        ):
            probe.found(
                "headers",
                "medium",
                "CWE-1021",
                "can be framed (clickjacking)",
                "GET /",
                "no X-Frame-Options and no CSP frame-ancestors",
            )
        if h.get("x-content-type-options", "").lower() != "nosniff":
            probe.found(
                "headers",
                "low",
                "CWE-693",
                "no X-Content-Type-Options: nosniff",
                "GET /",
                "the browser may guess content types",
            )
        if target.base_url.startswith("https") and "strict-transport-security" not in h:
            probe.found(
                "headers",
                "medium",
                "CWE-319",
                "no Strict-Transport-Security",
                "GET /",
                "a first visit can be downgraded to HTTP",
            )
    # The first plain API read that some persona may call: headers and CORS are checked there.
    api, holder = None, None
    for o in ops:
        if o["method"] == "GET" and o["secured"] and "{" not in o["path"] and not o["streaming"]:
            holder = next((p for p in tokens if set(o["scopes"]) <= scopes[p]), None)
            if holder:
                api = o
                break
    if api and holder:
        where = f"GET {api['path']}"
        if e.technique("headers"):
            r = probe.call("GET", api["path"], "headers", tokens[holder])
            if "no-store" not in r.headers.get("cache-control", ""):
                probe.found(
                    "headers",
                    "medium",
                    "CWE-525",
                    "authenticated data may be cached",
                    where,
                    f"Cache-Control: {r.headers.get('cache-control', 'missing')}",
                )
        if e.technique("cors"):
            r = probe.call(
                "GET",
                api["path"],
                "cors",
                tokens[holder],
                headers={"Origin": "https://qe-probe.invalid"},
            )
            allow = r.headers.get("access-control-allow-origin", "")
            if allow == "https://qe-probe.invalid" or (
                allow == "*" and r.headers.get("access-control-allow-credentials") == "true"
            ):
                probe.found(
                    "cors",
                    "high",
                    "CWE-942",
                    "another origin can read responses",
                    where,
                    f"Access-Control-Allow-Origin: {allow}",
                )
            elif allow == "*":
                probe.found(
                    "cors",
                    "low",
                    "CWE-942",
                    "CORS open to every origin",
                    where,
                    "Access-Control-Allow-Origin: *",
                )

    if e.technique("login_rate_limit"):
        attempts = int(ctx.params.get("login_attempts", 12))
        user = next(iter(auth["personas"].values()))
        statuses = [
            probe.login(auth, user, "wrong-" + secrets.token_hex(4)).status for _ in range(attempts)
        ]
        if 429 not in statuses and 423 not in statuses:
            probe.found(
                "login_rate_limit",
                "medium",
                "CWE-307",
                "wrong passwords are never slowed down",
                f"POST {auth['login']}",
                f"{attempts} wrong passwords in a row, all answered {sorted(set(statuses))}",
            )
        # Sign in once more correctly so the persona is not left locked out by this check.
        probe.login(auth, user, password)

    if e.technique("error_leakage"):
        for where, r in probe.responses:
            if r.status >= 500 and STACK.search(r.text):
                probe.found(
                    "error_leakage",
                    "medium",
                    "CWE-209",
                    "error shows a stack trace",
                    where,
                    r.text[:200],
                )


def _result(ctx, e, probe: Probe, ops, name: str, approver: str, stopped: str) -> AgentResult:
    rank = {"high": 0, "medium": 1, "low": 2}
    findings = sorted(probe.findings, key=lambda f: (rank[f["severity"]], f["where"]))
    count = {s: sum(1 for f in findings if f["severity"] == s) for s in rank}
    defects = [
        Defect(
            fingerprint="appsec-"
            + hashlib.sha1(f"{name}|{f['cwe']}|{f['where']}|{f['title']}".encode()).hexdigest()[
                :12
            ],
            title=f"[{f['severity']}] {f['cwe']} {f['where']}: {f['title']}",
            category="security",
            evidence=f["evidence"],
        )
        for f in findings
        if f["severity"] != "low"
    ]
    total = sum(probe.checked.values())
    summary = (
        f"{total} requests over {len(ops)} operations on {name}: {count['high']} high, "
        f"{count['medium']} medium, {count['low']} low"
    )
    if findings:
        summary += "; " + "; ".join(f"{f['title']} ({f['where']})" for f in findings[:3])
    if stopped:
        summary = f"STOPPED by kill switch. {summary}"
    ctx.event(
        "redteam.finished",
        engagement=e.name,
        attempts=e.sent,
        findings=len(findings),
        stopped=bool(stopped),
    )
    return AgentResult(
        passed=not stopped,
        summary=summary,
        output={
            "engagement": e.name,
            "rules": e.digest,
            "approved_by": approver,
            "target": name,
            "findings": findings,
            "checked": probe.checked,
            "not_tested": probe.not_tested,
            "stopped": stopped,
        },
        metrics={
            "open_security_findings_high": float(count["high"]),
            "security_findings_medium": float(count["medium"]),
            "appsec_requests": float(total),
        },
        records=defects,
    )
