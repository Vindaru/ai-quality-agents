"""Release shield: a fast security tripwire on what a release changes.

It reads the lines a change adds (``git diff base...HEAD``) and flags the ones that commonly open
a gap: secrets, shell and eval calls, SQL built from strings, TLS or token checks switched off,
open CORS, risky CI settings, sensitive-looking data in code. It also lists what a security
reviewer should look at even when no rule fires: changed auth code, new dependencies, new routes.

It is deliberately small and read-only. It never sends a request to a running system, and it
does not replace the security team's SAST, dependency scanning, DAST or penetration tests: it
makes sure the obvious things are caught on every release, and reports them as findings with a
severity, a CWE and a location. ``open_security_findings_high`` feeds the release gate.

A line can carry ``qe-shield: ignore <RULE-ID> <reason>``. The finding is then recorded as
suppressed, with the reason, instead of disappearing.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, agent
from qecore.model import Defect

CODE = (
    "*.py",
    "*.ts",
    "*.tsx",
    "*.js",
    "*.jsx",
    "*.mjs",
    "*.cjs",
    "*.java",
    "*.go",
    "*.rb",
    "*.cs",
)
TESTS = ("tests/*", "*/tests/*", "*test*", "*spec*", "*fixtures*", "*/golden/*", "*/data/*")
EXAMPLE_DATA = re.compile(r"@example\.(?:com|org|net)\b|\.(?:test|invalid)\b|\b555-01\d\d\b", re.I)
PLACEHOLDER = re.compile(
    r"change.?me|example|dummy|placeholder|your[-_]|xxx|<[^>]+>|\$\{|\{\{|\{\w+\}", re.I
)


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str  # high, medium, low
    pattern: re.Pattern[str]
    message: str
    cwe: str = ""
    files: tuple[str, ...] = ("*",)


def _r(id_: str, sev: str, pattern: str, message: str, cwe: str = "", files=("*",)) -> Rule:
    return Rule(id_, sev, re.compile(pattern), message, cwe, files)


RULES = [
    _r("SECRET-AWS", "high", r"\bAKIA[0-9A-Z]{16}\b", "AWS access key in code", "CWE-798"),
    _r(
        "SECRET-KEY",
        "high",
        r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
        "private key in code",
        "CWE-798",
    ),
    _r(
        "SECRET-ASSIGN",
        "high",
        r"""(?i)\b(?:api[_-]?key|secret|passw(?:or)?d|token|auth)\w*\s*[:=]\s*["'][^"'\s\\]{8,}["']""",
        "hard-coded credential",
        "CWE-798",
    ),
    _r(
        "SECRET-TOKEN",
        "high",
        r"\b(?:ghp_[A-Za-z0-9]{36}|sk-ant-[A-Za-z0-9_-]{20,}|xox[bp]-[\w-]{10,})",
        "API token in code",
        "CWE-798",
    ),
    _r(
        "SHELL",
        "high",
        r"shell\s*=\s*True|\bos\.system\(|child_process\.exec\(\s*`",
        "command run through a shell",
        "CWE-78",
        CODE,
    ),
    _r(
        "EVAL",
        "high",
        r"(?<![\w.])(?:eval|exec)\(|new Function\(",
        "dynamic code execution",
        "CWE-95",
        CODE,
    ),
    _r(
        "SQL-STRING",
        "high",
        r"""(?i)["'`]\s*(?:select|insert|update|delete)\b[^"'`]*(?:["'`]\s*\+|\$\{|%s["']\s*%|\{\w+\})""",
        "SQL built from strings: use parameters",
        "CWE-89",
        CODE,
    ),
    _r(
        "TLS-OFF",
        "high",
        r"verify\s*=\s*False|rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED",
        "TLS certificate checks switched off",
        "CWE-295",
    ),
    _r(
        "JWT-NONE",
        "high",
        r"""(?i)algorithms?\s*[:=]\s*\[?\s*["']none["']|verify_signature["']?\s*:\s*False""",
        "token signature not checked",
        "CWE-347",
    ),
    _r(
        "DESERIALIZE",
        "high",
        r"pickle\.loads?\(|yaml\.load\((?![^)]*Loader=yaml\.SafeLoader)",
        "unsafe deserialization",
        "CWE-502",
        ("*.py",),
    ),
    _r(
        "CI-PRT",
        "high",
        r"\bpull_request_target\b",
        "pull_request_target runs fork code with secrets",
        "CWE-829",
        (".github/workflows/*",),
    ),
    _r(
        "CI-INJECT",
        "high",
        r"\$\{\{\s*github\.event\.[\w.]*(?:body|title|head_ref|message)",
        "untrusted event text in a workflow script",
        "CWE-94",
        (".github/workflows/*",),
    ),
    _r(
        "CI-PERMS",
        "medium",
        r"permissions:\s*write-all",
        "workflow token can write everything",
        "CWE-250",
        (".github/workflows/*",),
    ),
    _r(
        "CORS-ANY",
        "medium",
        r"""(?i)(?:origin|allow_origins|access-control-allow-origin)["']?\s*[:=]\s*\[?\s*["']\*""",
        "CORS open to every origin",
        "CWE-942",
    ),
    _r(
        "XSS-SINK",
        "medium",
        r"dangerouslySetInnerHTML|\.innerHTML\s*=|v-html=",
        "raw HTML sink",
        "CWE-79",
        CODE,
    ),
    _r(
        "DEBUG-ON",
        "medium",
        r"\bDEBUG\s*=\s*True\b|debug\s*=\s*True\)",
        "debug mode switched on",
        "CWE-489",
        CODE,
    ),
    _r(
        "WEAK-HASH",
        "low",
        r"""hashlib\.(?:md5|sha1)\(|createHash\(\s*["'](?:md5|sha1)["']""",
        "weak hash: fine for fingerprints, never for passwords or signatures",
        "CWE-328",
        CODE,
    ),
]
REVIEW_FILES = {
    "auth or permissions": (
        "*auth*",
        "*permission*",
        "*rbac*",
        "*role*",
        "*session*",
        "*middleware*",
    ),
    "dependencies": (
        "package.json",
        "*/package.json",
        "pyproject.toml",
        "requirements*.txt",
        "*/requirements*.txt",
        "go.mod",
        "pom.xml",
        "*.csproj",
    ),
    "CI and deployment": (
        ".github/workflows/*",
        "Dockerfile",
        "*/Dockerfile",
        "docker-compose*.yml",
        "*.tf",
        "*/k8s/*",
        "*.helm*",
    ),
    "database schema": ("*migration*", "*/migrations/*", "*schema*.sql", "*.prisma"),
}
ROUTE = re.compile(
    r"""\b(?:app|router)\.(?:get|post|put|patch|delete)\(\s*["'`]([^"'`]+)|@(?:app|router)\.(?:get|post|put|patch|delete)\(\s*["']([^"']+)"""
)
IGNORE = re.compile(r"qe-shield:\s*ignore\s+([A-Z-]+)\s+([^\"'`]+)")


DEFAULT_EXCLUDE = ("*.lock", "package-lock.json", "*.min.js")


def _match(path: str, globs: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(Path(path).name, g) for g in globs)


def added_lines(diff: str):
    """(file, line number, text) for every added line in a unified diff."""
    path, line_no = "", 0
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
        elif raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line_no = int(m[1]) if m else 0
        elif raw.startswith("+") and path:
            yield path, line_no, raw[1:]
            line_no += 1
        elif not raw.startswith("-"):
            line_no += 1


def scan(
    diff: str, changed: list[str], sensitive: dict[str, re.Pattern[str]], mask
) -> dict[str, Any]:
    findings, suppressed, routes = [], [], []
    for path, line_no, text in added_lines(diff):
        is_test = _match(path, TESTS)
        ignored = IGNORE.search(text)
        hits = [r for r in RULES if _match(path, r.files) and r.pattern.search(text)]
        if any(r.id.startswith("SECRET") for r in hits) and PLACEHOLDER.search(text):
            hits = [r for r in hits if not r.id.startswith("SECRET")]
        for kind, pattern in sensitive.items():
            if (
                pattern.search(text)
                and not _match(path, ("*.md",))
                and not EXAMPLE_DATA.search(text)
            ):
                sev = "low" if is_test else "medium"  # synthetic fixtures are expected in tests
                hits.append(
                    Rule(
                        f"DATA-{kind}", sev, pattern, f"{kind} pattern in a changed line", "CWE-359"
                    )
                )
        for rule in hits:
            sev = (
                "low"
                # In tests a risky call is a fixture, not exposure. Secrets and CI stay as they are.
                if is_test and not rule.id.startswith(("SECRET", "CI"))
                else rule.severity
            )
            item = {
                "rule": rule.id,
                "severity": sev,
                "cwe": rule.cwe,
                "message": rule.message,
                "file": path,
                "line": line_no,
                "snippet": mask(text.strip())[:200],
            }
            if ignored and ignored[1] == rule.id:
                suppressed.append({**item, "reason": ignored[2].strip()})
            else:
                findings.append(item)
        if (m := ROUTE.search(text)) and not is_test:
            routes.append({"file": path, "line": line_no, "route": m[1] or m[2]})
    review = [
        {"area": area, "files": [f for f in changed if _match(f, globs)]}
        for area, globs in REVIEW_FILES.items()
    ]
    review = [r for r in review if r["files"]]
    if routes:
        review.append(
            {
                "area": "new routes: check each requires sign-in and the right role",
                "files": [f"{r['file']}:{r['line']} {r['route']}" for r in routes],
            }
        )
    return {"findings": findings, "suppressed": suppressed, "review": review}


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()[:300]}")
    return out.stdout


@agent("release_shield")
def release_shield_agent(ctx: AgentContext) -> AgentResult:
    repo = (ctx.workdir / ctx.params.get("repo", "..")).resolve()
    base = ctx.params.get("base", "origin/main")
    if not re.fullmatch(r"[\w./-]+", base):
        raise ValueError("release_shield: base must be a branch, tag or commit")
    exclude = (*DEFAULT_EXCLUDE, *ctx.params.get("exclude", []))
    every = [f for f in _git(repo, "diff", "--name-only", f"{base}...HEAD").splitlines() if f]
    changed = [f for f in every if not _match(f, exclude)]
    excluded = [f for f in every if f not in changed]  # listed in the output, never hidden
    diff = (
        _git(repo, "diff", "--unified=0", "--no-color", f"{base}...HEAD", "--", *changed)
        if changed
        else ""
    )
    result = scan(diff, changed, ctx.pack.sensitive_patterns, ctx.guard.mask)

    counts = {
        s: sum(1 for f in result["findings"] if f["severity"] == s)
        for s in ("high", "medium", "low")
    }
    defects = [
        Defect(
            fingerprint=hashlib.sha1(
                f"{f['rule']}|{f['file']}|{f['snippet']}".encode()
            ).hexdigest()[:12],
            title=f"[{f['severity']}] {f['rule']}: {f['message']} ({f['file']}:{f['line']})",
            category="security",
            evidence=f"{f['cwe']} {f['snippet']}".strip(),
        )
        for f in result["findings"]
        if f["severity"] in ("high", "medium")
    ]
    parts = [
        f"{len(changed)} changed files vs {base}",
        f"{counts['high']} high, {counts['medium']} medium, {counts['low']} low",
    ]
    if excluded:
        parts.append(f"{len(excluded)} excluded by the pipeline")
    if result["suppressed"]:
        parts.append(f"{len(result['suppressed'])} suppressed with a reason")
    if result["review"]:
        parts.append("review: " + ", ".join(r["area"].split(":")[0] for r in result["review"]))
    return AgentResult(
        passed=True,  # the release gate decides; the stage fails only if git does
        summary="; ".join(parts),
        output={
            "base": base,
            "excluded": excluded,
            "changed_files": changed,
            "changed_lines": sum(1 for _ in added_lines(diff)),
            **result,
        },
        metrics={
            "open_security_findings_high": float(counts["high"]),
            "security_findings_medium": float(counts["medium"]),
            "security_review_areas": float(len(result["review"])),
        },
        records=defects,
    )
