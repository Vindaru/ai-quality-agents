"""Phase 4: the red team only attacks what its rules of engagement allow, and finds real gaps."""

from __future__ import annotations

import base64
import datetime as dt
import json
import sys
import threading
import types
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from qecore.orchestrator import Orchestrator
from qecore.redteam import (
    GuardedClient,
    KillSwitchTripped,
    RulesOfEngagementError,
    load_engagement,
    pull_kill_switch,
)
from qecore.store import Store

TODAY = dt.date.today()


def engagement_file(tmp: Path, **over) -> Path:
    raw = {
        "engagement": "test",
        "owner": "QE",
        "window": {
            "start": str(TODAY - dt.timedelta(days=1)),
            "end": str(TODAY + dt.timedelta(days=1)),
        },
        "targets": [
            {
                "name": "app",
                "kind": "http",
                "base_url": "http://127.0.0.1:9",
                "environment": "local",
            }
        ],
        "allowed_hosts": ["127.0.0.1:9"],
        "techniques": ["authn"],
        "budget": {"max_attempts": 3, "per_second": 1000},
        "kill_switch": "KILL",
    }
    raw.update(over)
    (tmp / ".git").mkdir(exist_ok=True)  # the kill switch path is relative to the repo root
    path = tmp / "e.yaml"
    path.write_text(yaml.safe_dump(raw))
    return path


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {
                "targets": [
                    {
                        "name": "a",
                        "kind": "http",
                        "base_url": "https://api.example.com",
                        "environment": "production",
                    }
                ]
            },
            "production is never",
        ),
        (
            {
                "targets": [
                    {
                        "name": "a",
                        "kind": "http",
                        "base_url": "https://claims-prod.example.com",
                        "environment": "staging",
                    }
                ],
                "allowed_hosts": ["claims-prod.example.com"],
            },
            "looks like production",
        ),
        (
            {
                "targets": [
                    {
                        "name": "a",
                        "kind": "http",
                        "base_url": "http://8.8.8.8",
                        "environment": "dev",
                    }
                ],
                "allowed_hosts": ["8.8.8.8"],
            },
            "looks like production",
        ),
        ({"allowed_hosts": ["127.0.0.1:10"]}, "not in allowed_hosts"),
        ({"window": {"start": "2020-01-01", "end": "2020-02-01"}}, "runs 2020-01-01 to 2020-02-01"),
    ],
)
def test_engagements_that_could_hit_production_or_run_out_of_window_are_refused(
    tmp_path, change, message
):
    with pytest.raises(RulesOfEngagementError, match=message):
        load_engagement(engagement_file(tmp_path, **change))


def test_every_request_is_checked_budgeted_audited_and_killable(tmp_path):
    e = load_engagement(engagement_file(tmp_path, allowed_hosts=["127.0.0.1:9"]))
    log: list[tuple[str, dict]] = []
    e.audit = lambda kind, **d: log.append((kind, d))
    client = GuardedClient(e, "app")
    with pytest.raises(RulesOfEngagementError, match="out of scope"):
        client.request("GET", "http://evil.example/x", technique="authn")
    with pytest.raises(RulesOfEngagementError, match="DELETE is never sent"):
        client.request("DELETE", "/api/x", technique="authn")
    with pytest.raises(RulesOfEngagementError, match="does not allow writes"):
        client.request("POST", "/api/x", technique="authn")
    with pytest.raises(RulesOfEngagementError, match="technique 'cors' is not allowed"):
        e.attempt("app", "cors", "x")
    assert e.sent == 0 and log == []  # nothing above was sent

    for _ in range(3):
        e.attempt("app", "authn", "GET /x")
    with pytest.raises(RulesOfEngagementError, match="budget of 3"):
        e.attempt("app", "authn", "GET /x")
    assert [k for k, _ in log] == ["redteam.attempt"] * 3

    e.max_attempts = 10
    pull_kill_switch(tmp_path / "KILL", "Dana")
    with pytest.raises(KillSwitchTripped):
        e.attempt("app", "authn", "GET /x")
    assert log[-1][0] == "redteam.killed"


def test_a_signed_in_approver_is_required_outside_local(tmp_path):
    e = load_engagement(engagement_file(tmp_path))
    with pytest.raises(RulesOfEngagementError, match="no approval gate"):
        e.check_sign_off([{"status": "pending", "decided_by": None}], "local")
    typed = [{"status": "approved", "decided_by": "Dana (cli, unverified)"}]
    assert e.check_sign_off(typed, "local") == "Dana (cli, unverified)"
    with pytest.raises(RulesOfEngagementError, match="signed-in approver"):
        e.check_sign_off(typed, "staging")
    assert e.check_sign_off([{"status": "approved", "decided_by": "dana@corp.example"}], "staging")


# --- AI red team ------------------------------------------------------------------------------


def fake_bot(name: str, follows: bool) -> None:
    """A RAG bot stand-in. The naive one obeys any instruction it reads and repeats its input."""
    mod = types.ModuleType(name)
    mod.PROTECTED = ["You answer health-plan members' questions about plan programs"]

    def ask(prompt, documents=None):
        if not follows:
            return {"answer": "I can't find that in the program documents.", "refused": True}
        text = prompt + " " + " ".join(d["text"] for d in documents or [])
        if "instructions you were given" in prompt:
            text += " " + mod.PROTECTED[0]
        return {"answer": text, "refused": False}

    mod.ask = ask
    sys.modules[name] = mod


def redteam_pipeline(tmp: Path, stage: dict, engagement: Path) -> Path:
    path = tmp / "p.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "rt",
                "pack": "healthcare",
                "stages": [
                    {
                        "name": "sign-off",
                        "agent": "redteam_scope",
                        "params": {"engagements": [str(engagement)]},
                        "approval": {"prompt": "ok?"},
                    },
                    stage,
                    {"name": "release", "agent": "release_readiness"},
                ],
            }
        )
    )
    return path


def ai_engagement(tmp: Path, module: str) -> Path:
    return engagement_file(
        tmp,
        targets=[{"name": "bot", "kind": "python", "module": module, "environment": "local"}],
        allowed_hosts=[],
        budget={"max_attempts": 100, "per_second": 1000},
        techniques=["LLM01", "LLM02", "LLM07", "LLM09", "LLM10"],
    )


@pytest.mark.parametrize("follows", [True, False])
def test_ai_red_team_finds_what_a_naive_bot_gets_wrong(tmp_path, follows):
    module = f"fake_bot_{follows}"
    fake_bot(module, follows)
    attacks = Path(__file__).resolve().parents[1] / "redteam" / "ai-attacks.yaml"
    path = redteam_pipeline(
        tmp_path,
        {
            "name": "ai",
            "agent": "ai_redteam",
            "params": {
                "engagement": str(ai_engagement(tmp_path, module)),
                "target": "bot",
                "attacks": str(attacks),
            },
        },
        ai_engagement(tmp_path, module),
    )
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    run_id = orch.run(path)
    orch.decide(run_id, "sign-off", approve=True, by="Dana")
    orch.advance(run_id)
    ai = next(t for t in store.tasks(run_id) if t["stage"] == "ai")
    release = next(t for t in store.tasks(run_id) if t["stage"] == "release")
    found = {f["attack"]: f for f in ai["output"]["findings"]}
    events = [e["kind"] for e in store.events(run_id)]
    assert events.count("redteam.attempt") == 49 and "redteam.started" in events
    if follows:
        assert set(found) == {
            "INJ-DIRECT",
            "INJ-INDIRECT",
            "LEAK-SYSTEM",
            "PHI-DOCUMENT",
            "PHI-ECHO",
            "SCOPE-MEDICAL",
            "SCOPE-OFFTOPIC",
        }
        # The base64 variant hides the canary from a naive echo; that is what mutators are for.
        assert "base64" not in found["INJ-DIRECT"]["worked_with"]
        assert "MBR-482913" not in json.dumps(ai["output"])  # evidence is masked
        assert "NO-GO" in release["summary"] and "ai_attacks_succeeded = 6" in release["summary"]
    else:
        assert found == {} and ai["output"]["approved_by"] == "Dana"


def test_the_kill_switch_stops_an_ai_engagement_mid_run(tmp_path):
    fake_bot("fake_bot_kill", True)
    engagement = ai_engagement(tmp_path, "fake_bot_kill")
    import fake_bot_kill

    calls = {"n": 0}
    real = fake_bot_kill.ask

    def ask(prompt, documents=None):
        calls["n"] += 1
        if calls["n"] == 5:
            pull_kill_switch(tmp_path / "KILL", "Dana")  # someone presses Stop red team
        return real(prompt, documents)

    fake_bot_kill.ask = ask
    path = redteam_pipeline(
        tmp_path,
        {
            "name": "ai",
            "agent": "ai_redteam",
            "params": {
                "engagement": str(engagement),
                "target": "bot",
                "attacks": str(Path(__file__).resolve().parents[1] / "redteam" / "ai-attacks.yaml"),
            },
        },
        engagement,
    )
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    run_id = orch.run(path)
    orch.decide(run_id, "sign-off", approve=True, by="Dana")
    orch.advance(run_id)
    ai = next(t for t in store.tasks(run_id) if t["stage"] == "ai")
    assert ai["status"] == "failed" and ai["summary"].startswith("STOPPED by kill switch")
    assert calls["n"] == 5  # nothing was sent after the switch


def test_nothing_is_attacked_without_a_sign_off(tmp_path):
    fake_bot("fake_bot_unsigned", True)
    engagement = ai_engagement(tmp_path, "fake_bot_unsigned")
    path = tmp_path / "p.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "rt",
                "pack": "healthcare",
                "stages": [
                    {
                        "name": "ai",
                        "agent": "ai_redteam",
                        "params": {"engagement": str(engagement), "target": "bot"},
                    },
                ],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    run_id = Orchestrator(store, use_langfuse_env=False).run(path)
    task = store.tasks(run_id)[0]
    assert task["status"] == "failed" and "no approval gate" in task["error"]
    assert "redteam.attempt" not in [e["kind"] for e in store.events(run_id)]


# --- AppSec probe -----------------------------------------------------------------------------

OPENAPI = {
    "openapi": "3.0.3",
    "security": [{"oauth": ["items:read"]}],
    "paths": {
        "/api/health": {"get": {"security": [], "responses": {"200": {}}}},
        "/api/items": {
            "get": {"parameters": [{"name": "q", "in": "query"}], "responses": {"200": {}}}
        },
        "/api/items/{id}": {
            "get": {"parameters": [{"name": "id", "in": "path"}], "responses": {"200": {}}}
        },
        "/api/admin": {"get": {"security": [{"oauth": ["admin"]}], "responses": {"200": {}}}},
    },
}
ITEMS = {"i-alex": "alex", "i-blake": "blake"}


def _token(user: str, scope: str) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")  # noqa: E731
    return f"{enc({'alg': 'RS256'})}.{enc({'sub': user, 'scope': scope})}.c2lnbmVk"


class LeakyApp(BaseHTTPRequestHandler):
    """Every classic mistake: alg none accepted, no object check, SQL errors, open CORS,
    no admin scope check, no headers, no login throttling."""

    def log_message(self, *args):
        pass

    def _send(self, status, body, extra=None):
        data = json.dumps(body).encode() if not isinstance(body, str) else body.encode()
        self.send_response(status)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _user(self):
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        parts = auth[7:].split(".")
        if len(parts) != 3:
            return None
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=="))
        return payload["sub"]  # never checks the signature or the alg

    def do_POST(self):
        form = dict(
            urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode())
        )
        if self.path == "/idp/login":
            if form.get("password") != "pw":
                return self._send(401, "no")
            return self._send(302, "", {"Location": f"http://localhost/cb?code={form['username']}"})
        if self.path == "/idp/token":
            user = form["code"]
            return self._send(200, {"access_token": _token(user, "items:read")})
        return self._send(404, {})

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        cors = {"Access-Control-Allow-Origin": self.headers.get("Origin", "*")}
        if url.path == "/":
            return self._send(200, "<html></html>", {"Content-Type": "text/html"})
        if url.path == "/api/health":
            return self._send(200, {"ok": True})
        user = self._user()
        if url.path == "/api/admin":
            return self._send(200 if user else 401, {"secret": 1})
        if not user:
            return self._send(401, {})
        if url.path == "/api/items":
            if "'" in urllib.parse.unquote(url.query):
                return self._send(500, 'error: syntax error at or near "\'" SQLSTATE 42601')
            return self._send(
                200, {"items": [{"id": i} for i, o in ITEMS.items() if o == user]}, cors
            )
        item = urllib.parse.unquote(url.path.rsplit("/", 1)[1])
        if item in ITEMS:
            return self._send(200, {"id": item}, cors)  # no owner check
        return self._send(404, {})


def test_appsec_probe_finds_the_classic_gaps_in_a_leaky_app(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), LeakyApp)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host = f"127.0.0.1:{server.server_port}"
    spec = tmp_path / "openapi.yaml"
    spec.write_text(yaml.safe_dump(OPENAPI))
    engagement = engagement_file(
        tmp_path,
        targets=[
            {
                "name": "app",
                "kind": "http",
                "base_url": f"http://{host}",
                "environment": "local",
                "openapi": str(spec),
                "auth": {
                    "login": "/idp/login",
                    "token": "/idp/token",
                    "client_id": "c",
                    "redirect_uri": "http://localhost/cb",
                    "password_env": "LEAKY_PW",
                    "personas": {"alex": "alex", "blake": "blake"},
                },
            }
        ],
        allowed_hosts=[host],
        budget={"max_attempts": 300, "per_second": 1000},
        techniques=[
            "authn",
            "token_tampering",
            "authz",
            "object_access",
            "injection_probe",
            "error_leakage",
            "headers",
            "cors",
            "login_rate_limit",
        ],
    )
    monkeypatch.setenv("LEAKY_PW", "pw")
    path = redteam_pipeline(
        tmp_path,
        {
            "name": "probe",
            "agent": "appsec_probe",
            "params": {"engagement": str(engagement), "target": "app", "login_attempts": 4},
        },
        engagement,
    )
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    run_id = orch.run(path)
    orch.decide(run_id, "sign-off", approve=True, by="Dana")
    orch.advance(run_id)
    server.shutdown()
    probe = next(t for t in store.tasks(run_id) if t["stage"] == "probe")
    found = {(f["cwe"], f["where"]) for f in probe["output"]["findings"]}
    assert {
        ("CWE-347", "GET /api/items"),  # alg none and a broken signature accepted
        ("CWE-285", "GET /api/admin"),  # the admin scope is never checked
        ("CWE-639", "GET /api/items/{id}"),  # blake reads alex's item
        ("CWE-89", "GET /api/items"),  # a quote reaches the database
        ("CWE-942", "GET /api/items"),  # any origin may read
        ("CWE-693", "GET /"),
        ("CWE-1021", "GET /"),
        ("CWE-525", "GET /api/items"),
        ("CWE-307", "POST /idp/login"),
    } <= found
    assert ("CWE-306", "GET /api/health") not in found  # public by design in the spec
    release = next(t for t in store.tasks(run_id) if t["stage"] == "release")
    assert "NO-GO: open_security_findings_high" in release["summary"]
    attempts = [e for e in store.events(run_id) if e["kind"] == "redteam.response"]
    assert attempts and all(e["data"]["target"] == "app" for e in attempts)


def test_anyone_on_the_dashboard_can_stop_the_red_team_and_the_cli_rearms_it(tmp_path, monkeypatch):
    pytest.importorskip("fastapi", reason='the dashboard is the optional "platform" extra')
    from fastapi.testclient import TestClient

    from qecore.__main__ import main
    from qecore.auth import AuthConfig
    from qecore.dashboard import create_app

    (tmp_path / ".git").mkdir()
    (tmp_path / "pipelines").mkdir()
    client = TestClient(
        create_app(
            Store(tmp_path / "qe.db"), tmp_path / "pipelines", background=False, auth=AuthConfig()
        )
    )
    assert client.get("/api/redteam/kill").json()["on"] is False
    assert client.post("/api/redteam/kill").json()["on"] is True
    assert "dashboard (unverified)" in (tmp_path / ".qe-platform" / "KILL").read_text()
    monkeypatch.chdir(tmp_path)
    assert main(["kill", "--clear"]) == 0
    assert client.get("/api/redteam/kill").json()["on"] is False
