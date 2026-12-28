"""Red team core: rules of engagement, a kill switch, and the only client allowed to send attacks.

Nothing in the red team talks to a target except through ``GuardedClient`` (HTTP) or
``Engagement.attempt`` (in-process AI targets). Both enforce the written rules of engagement on
every single attempt, not once at the start:

- **Scope.** Only the hosts (host:port) and in-process targets the engagement lists. Production
  is refused outright: an environment named prod/production, a host with "prod" in it, or a
  public IP address.
- **Window.** Only between the engagement's start and end dates.
- **Sign-off.** An approval gate earlier in the same run must be approved. Outside a local
  environment the approver must be signed in (verified), not a typed name.
- **Non-destructive.** GET, HEAD and OPTIONS only, plus the login flow, unless the engagement
  says ``allow_writes`` (synthetic data only). DELETE is never sent.
- **Budget.** A maximum number of attempts and a rate per second.
- **Kill switch.** A file (``.qe-platform/KILL`` by default) or ``QE_REDTEAM_KILL=1``. It is
  checked before every attempt; when it is there, the engagement stops at once.
- **Audit.** Every attempt is an event in the run's audit trail: what, where, when, the result,
  with sensitive data masked. The engagement's file hash is recorded, so the audit says exactly
  which rules were in force.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
WRITE_METHODS = {"POST", "PUT", "PATCH"}
ENVIRONMENTS = {"local", "dev", "test", "qa", "staging"}
DEFAULT_KILL = ".qe-platform/KILL"


class RulesOfEngagementError(RuntimeError):
    """The engagement does not allow this. Nothing was sent."""


class KillSwitchTripped(RuntimeError):
    """Someone pulled the kill switch. The engagement stopped."""


@dataclass
class Target:
    name: str
    kind: str  # http or python
    environment: str
    base_url: str = ""
    module: str = ""  # python targets: an importable module with ask(prompt, documents=None)
    openapi: str = ""
    auth: dict[str, Any] = field(default_factory=dict)


@dataclass
class Engagement:
    name: str
    owner: str
    start: dt.date
    end: dt.date
    targets: dict[str, Target]
    allowed_hosts: set[str]
    techniques: set[str]
    max_attempts: int = 500
    per_second: float = 10.0
    allow_writes: bool = False
    kill_switch: Path = Path(DEFAULT_KILL)
    path: Path = Path()
    digest: str = ""
    sent: int = 0
    audit: Any = None  # callable(kind, **data): the run's audit trail
    _last: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __repr__(self) -> str:
        return f"Engagement({self.name!r}, targets={sorted(self.targets)})"

    # --- checks -------------------------------------------------------------------------------

    def check_window(self, today: dt.date | None = None) -> None:
        today = today or dt.date.today()
        if not self.start <= today <= self.end:
            raise RulesOfEngagementError(
                f"engagement {self.name} runs {self.start} to {self.end}; today is {today}"
            )

    def check_sign_off(self, approvals: list[dict[str, Any]], environment: str) -> str:
        approved = [a for a in approvals if a["status"] == "approved"]
        if not approved:
            raise RulesOfEngagementError("no approval gate before the red team was approved")
        by = approved[-1]["decided_by"] or ""
        if environment != "local" and "unverified" in by:
            raise RulesOfEngagementError(
                f"a {environment} engagement needs a signed-in approver, not {by!r}"
            )
        return by

    def kill_switch_on(self) -> bool:
        return self.kill_switch.exists() or os.getenv("QE_REDTEAM_KILL", "") == "1"

    def technique(self, name: str) -> bool:
        return name in self.techniques

    def attempt(self, target: str, technique: str, what: str) -> None:
        """Call before every attempt, whatever it is. Raises instead of letting it through."""
        if self.kill_switch_on():
            self._audit("redteam.killed", target=target, after=self.sent)
            raise KillSwitchTripped(
                f"kill switch is on ({self.kill_switch}); stopped after {self.sent} attempts"
            )
        if target not in self.targets:
            raise RulesOfEngagementError(f"{target!r} is not a target of {self.name}")
        if technique not in self.techniques:
            raise RulesOfEngagementError(f"technique {technique!r} is not allowed by {self.name}")
        with self._lock:
            if self.sent >= self.max_attempts:
                raise RulesOfEngagementError(f"budget of {self.max_attempts} attempts used up")
            wait = self._last + 1 / self.per_second - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.sent += 1
        self._audit("redteam.attempt", target=target, technique=technique, what=what[:200])

    def _audit(self, kind: str, **data: Any) -> None:
        if self.audit:
            self.audit(kind, engagement=self.name, **data)


def _is_production(host: str) -> bool:
    name = host.rsplit(":", 1)[0].strip("[]").lower()
    if "prod" in name.replace("product", ""):  # prod, production, api-prod, prod-eu
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_private)


def repo_root(start: Path) -> Path:
    root = start.resolve()
    while root != root.parent and not (root / ".git").exists():
        root = root.parent
    return root if (root / ".git").exists() else start.resolve()


def pull_kill_switch(path: Path, by: str) -> None:
    """Stop every engagement that uses this kill switch, before its next attempt."""
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    path.write_text(f"pulled by {by} at {stamp}\n", encoding="utf-8")


def load_engagement(path: str | Path, today: dt.date | None = None) -> Engagement:
    path = Path(path).resolve()
    raw_text = path.read_text(encoding="utf-8")
    raw = yaml.safe_load(raw_text) or {}
    for key in ("engagement", "owner", "window", "targets", "techniques"):
        if not raw.get(key):
            raise RulesOfEngagementError(f"{path.name}: {key} is required")
    targets = {}
    for t in raw["targets"]:
        target = Target(
            name=t["name"],
            kind=t.get("kind", "http"),
            environment=str(t.get("environment", "")).lower(),
            base_url=t.get("base_url", ""),
            module=t.get("module", ""),
            openapi=str((path.parent / t["openapi"]).resolve()) if t.get("openapi") else "",
            auth=t.get("auth") or {},
        )
        if target.environment not in ENVIRONMENTS:
            raise RulesOfEngagementError(
                f"target {target.name}: environment must be one of {sorted(ENVIRONMENTS)}; "
                "production is never a red team target"
            )
        if target.kind == "http":
            host = urllib.parse.urlsplit(target.base_url).netloc
            if not host or _is_production(host):
                raise RulesOfEngagementError(
                    f"target {target.name}: {host!r} looks like production"
                )
            if host not in set(raw.get("allowed_hosts") or []):
                raise RulesOfEngagementError(
                    f"target {target.name}: {host} is not in allowed_hosts"
                )
        elif target.kind == "python":
            if not target.module:
                raise RulesOfEngagementError(f"target {target.name}: module is required")
        else:
            raise RulesOfEngagementError(f"target {target.name}: kind must be http or python")
        targets[target.name] = target
    hosts = set(raw.get("allowed_hosts") or [])
    if bad := [h for h in hosts if _is_production(h)]:
        raise RulesOfEngagementError(f"allowed_hosts include production-looking hosts: {bad}")
    budget = raw.get("budget") or {}
    root = repo_root(path.parent)
    engagement = Engagement(
        name=raw["engagement"],
        owner=raw["owner"],
        start=dt.date.fromisoformat(str(raw["window"]["start"])),
        end=dt.date.fromisoformat(str(raw["window"]["end"])),
        targets=targets,
        allowed_hosts=hosts,
        techniques=set(raw["techniques"]),
        max_attempts=int(budget.get("max_attempts", 500)),
        per_second=float(budget.get("per_second", 10)),
        allow_writes=bool(raw.get("allow_writes", False)),
        kill_switch=(root / raw.get("kill_switch", DEFAULT_KILL)),
        path=path,
        digest=hashlib.sha256(raw_text.encode()).hexdigest()[:16],
    )
    engagement.check_window(today)
    return engagement


# --- HTTP -------------------------------------------------------------------------------------


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    text: str

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except ValueError:
            return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ANN002, ANN003 - urllib's signature
        return None  # a 302 is an answer to look at, not something to follow out of scope


class GuardedClient:
    """HTTP for the red team. Every request is checked against the engagement first."""

    def __init__(self, engagement: Engagement, target: str, timeout: float = 15) -> None:
        self.e, self.target = engagement, engagement.targets[target]
        self.base = self.target.base_url.rstrip("/")
        self.timeout = timeout
        auth = self.target.auth
        self.login_paths = {p for p in (auth.get("login"), auth.get("token")) if p}
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(
        self,
        method: str,
        path: str,
        *,
        technique: str,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        form: dict[str, str] | None = None,
    ) -> Response:
        method = method.upper()
        url = urllib.parse.urljoin(self.base + "/", path.lstrip("/"))
        host = urllib.parse.urlsplit(url).netloc
        bare = urllib.parse.urlsplit(url).path
        if host not in self.e.allowed_hosts:
            raise RulesOfEngagementError(f"{host} is out of scope")
        if method == "DELETE":
            raise RulesOfEngagementError("DELETE is never sent by the red team")
        if method in WRITE_METHODS and bare not in self.login_paths and not self.e.allow_writes:
            raise RulesOfEngagementError(f"{method} {bare}: the engagement does not allow writes")
        if method not in SAFE_METHODS | WRITE_METHODS:
            raise RulesOfEngagementError(f"method {method} is not allowed")
        self.e.attempt(self.target.name, technique, f"{method} {bare}")

        data, hdrs = None, {"User-Agent": "qe-platform-redteam", **(headers or {})}
        if json_body is not None:
            data, hdrs["Content-Type"] = json.dumps(json_body).encode(), "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        started = time.monotonic()
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                resp = Response(
                    r.status,
                    {k.lower(): v for k, v in r.headers.items()},
                    r.read(200_000).decode("utf-8", "replace"),
                )
        except urllib.error.HTTPError as err:
            resp = Response(
                err.code,
                {k.lower(): v for k, v in err.headers.items()},
                err.read(200_000).decode("utf-8", "replace"),
            )
        self.e._audit(
            "redteam.response",
            target=self.target.name,
            technique=technique,
            what=f"{method} {bare}",
            status=resp.status,
            ms=int(1000 * (time.monotonic() - started)),
        )
        return resp


# --- a local target the engagement starts and stops itself ----------------------------------


class Served:
    """Start a local target for the engagement and stop it afterwards. Only for a target whose
    environment is local and whose host is loopback; the command comes from the pipeline file."""

    def __init__(self, target: Target, spec: dict[str, Any], workdir: Path, log) -> None:
        host = urllib.parse.urlsplit(target.base_url).hostname or ""
        if target.environment != "local" or host not in ("127.0.0.1", "localhost", "::1"):
            raise RulesOfEngagementError("serve: only a local target on a loopback address")
        cmd = list(spec["cmd"])
        if not cmd or not all(isinstance(c, str) for c in cmd):
            raise RulesOfEngagementError("serve: cmd must be a list of strings")
        self.cmd, self.cwd = cmd, (workdir / spec.get("cwd", ".")).resolve()
        self.env = {**os.environ, **{k: str(v) for k, v in (spec.get("env") or {}).items()}}
        self.ready = target.base_url.rstrip("/") + spec.get("ready", "/")
        self.timeout = float(spec.get("timeout", 90))
        self.log, self.proc = log, None

    def __enter__(self) -> Served:
        import subprocess

        self.proc = subprocess.Popen(  # noqa: S603 - list args from the pipeline file, no shell
            self.cmd,
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"serve: {self.cmd[0]} exited with {self.proc.returncode}")
            try:
                with urllib.request.urlopen(self.ready, timeout=2) as r:  # noqa: S310 - loopback only
                    if r.status < 500:
                        self.log(f"target ready at {self.ready}")
                        return self
            except (urllib.error.URLError, OSError):
                time.sleep(0.5)
        self.__exit__(None, None, None)
        raise RuntimeError(f"serve: {self.ready} not ready after {self.timeout:g}s")

    def __exit__(self, *exc: Any) -> None:
        import signal

        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                self.proc.wait(timeout=10)
            except Exception:  # noqa: BLE001 - make sure it is gone
                os.killpg(self.proc.pid, signal.SIGKILL)
