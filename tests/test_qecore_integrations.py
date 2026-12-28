"""Phase 2: Jira in and out, GitHub status and comment, single sign-on and approvers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import qecore.agents.jira as jira_agents
import qecore.notify as notify
from qecore.agents import AgentResult, agent
from qecore.auth import AuthConfig, Identity
from qecore.integrations.fake_jira import FakeJira
from qecore.integrations.github import Target
from qecore.integrations.jira import JiraClient, adf_to_text, parse_criteria, text_to_adf
from qecore.model import Defect
from qecore.orchestrator import Orchestrator
from qecore.store import Store

ROOT = Path(__file__).resolve().parents[1]
SECRET = "s3cret-proxy-value-123"  # qe-shield: ignore SECRET-ASSIGN test-only proxy secret


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "qe.db")


@pytest.fixture
def fake_jira(monkeypatch):
    fake = FakeJira()
    fake.seed_from_markdown(ROOT / "qe-platform" / "requirements")
    server = fake.serve(0)
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(
        jira_agents, "client_factory", lambda: JiraClient(base, fake.email, fake.token)
    )
    yield fake
    server.shutdown()


def run_pipeline(tmp: Path, store: Store, stages: list[dict], **extra) -> str:
    path = tmp / "p.yaml"
    path.write_text(yaml.safe_dump({"name": "p", "pack": "healthcare", "stages": stages, **extra}))
    return Orchestrator(store, use_langfuse_env=False).run(path)


# --- Jira -----------------------------------------------------------------------------------------


def test_adf_round_trip_and_criteria_parsing():
    assert adf_to_text(text_to_adf("one\n\ntwo")) == "one\ntwo\n"
    text = (
        "Intro\nAcceptance criteria\n- AC-2: Given x, when y, then z\n- shows a banner\n"
        "Business rules\n- A note is at least 20 characters\n"
    )
    criteria, rules = parse_criteria("CARE-9", text)
    assert [c.id for c in criteria] == ["CARE-9.AC2", "CARE-9.AC3"]  # ids never collide
    assert criteria[0].text.startswith("Given x") and criteria[1].text == "shows a banner"
    assert rules == ["A note is at least 20 characters"]


def test_requirements_come_from_jira_over_http(tmp_path, store, fake_jira):
    run_id = run_pipeline(
        tmp_path,
        store,
        [
            {
                "name": "reqs",
                "agent": "jira_requirements",
                "params": {"jql": "project = CARE AND type = Story"},
            },
        ],
    )
    reqs = store.records(run_id, "requirement")
    assert [r["id"] for r in reqs] == ["CARE-101", "CARE-102", "CARE-103", "CARE-104"]
    assert sum(len(r["criteria"]) for r in reqs) == 17 and reqs[0]["priority"] == "P1"
    assert reqs[0]["source"].endswith("/browse/CARE-101")


def test_bad_jql_fails_the_stage_instead_of_matching_everything(tmp_path, store, fake_jira):
    run_id = run_pipeline(
        tmp_path,
        store,
        [
            {"name": "reqs", "agent": "jira_requirements", "params": {"jql": "projct = CARE"}},
        ],
    )
    assert store.run(run_id)["status"] == "failed"
    assert "HTTP 400" in store.tasks(run_id)[0]["error"]


DEFECTS: list[Defect] = []


@agent("test_defects")
def defects_agent(ctx) -> AgentResult:
    return AgentResult(True, "found", records=list(DEFECTS))


def test_defects_are_previewed_then_filed_once_per_root_cause(tmp_path, store, fake_jira):
    DEFECTS[:] = [
        Defect(
            fingerprint="abc123",
            title="Approve stores denied for MBR-123456",
            category="product-defect",
            requirement_id="CARE-102",
            evidence="SSN 123-45-6789",
        ),
        Defect(fingerprint="env1", title="DB down", category="environment"),  # not filed
    ]
    stages = [
        {"name": "triage", "agent": "test_defects"},
        {
            "name": "preview",
            "agent": "jira_defects",
            "params": {"project": "CARE"},
            "approval": {"prompt": "file?", "when": "defects_to_file"},
        },
        {"name": "file", "agent": "jira_defects", "params": {"project": "CARE", "mode": "file"}},
    ]
    orch = Orchestrator(store, use_langfuse_env=False)
    path = tmp_path / "p.yaml"
    path.write_text(yaml.safe_dump({"name": "p", "pack": "healthcare", "stages": stages}))
    run_id = orch.run(path)
    assert store.run(run_id)["status"] == "waiting_approval"  # nothing written yet
    assert len(fake_jira.issues) == 4

    orch.decide(run_id, "preview", approve=True, by="Dana")
    assert orch.advance(run_id) == "passed"
    [bug] = [i for i in fake_jira.issues.values() if i["fields"]["issuetype"]["name"] == "Bug"]
    text = adf_to_text(bug["fields"]["description"]) + bug["fields"]["summary"]
    assert "MBR-123456" not in text and "123-45-6789" not in text  # PHI never reaches Jira
    assert "qe-fp-abc123" in bug["fields"]["labels"]
    assert fake_jira.links == [(bug["key"], "CARE-102", "Relates")]
    filed = [d for d in store.records(run_id, "defect") if d["_stage"] == "file"]
    assert filed[0]["tracker_key"] == bug["key"]

    # The same root cause in a later run: a comment on the open issue, not a second bug.
    second = orch.run(path)
    assert store.run(second)["status"] == "passed"  # no new defects, so no gate
    assert sum(i["fields"]["issuetype"]["name"] == "Bug" for i in fake_jira.issues.values()) == 1
    assert "Seen again" in fake_jira.comments[bug["key"]][0]


def test_jira_client_needs_https_and_never_prints_the_token(monkeypatch):
    monkeypatch.setenv("JIRA_BASE_URL", "http://jira.example.com")
    monkeypatch.setenv("JIRA_EMAIL", "a@b.c")
    monkeypatch.setenv("JIRA_API_TOKEN", "tok-very-secret")
    with pytest.raises(RuntimeError, match="https"):
        JiraClient.from_env()
    monkeypatch.setenv("JIRA_BASE_URL", "https://x.atlassian.net")
    assert "tok-very-secret" not in repr(JiraClient.from_env())


# --- GitHub notifier ------------------------------------------------------------------------------


class FakeGitHub:
    def __init__(self, fail: bool = False):
        self.calls: list[tuple[str, str, object]] = []
        self.comments: list[dict] = []
        self.fail = fail

    def __call__(self, method, url, *, headers=None, body=None, timeout=20):
        if self.fail:
            raise RuntimeError("GitHub is down")
        assert headers["Authorization"] == "Bearer gh-token"
        self.calls.append((method, url, body))
        if method == "GET":
            return self.comments
        if method == "POST" and url.endswith("/comments"):
            self.comments.append({"id": len(self.comments) + 1, "body": body["body"]})
        if method == "PATCH":
            self.comments[0]["body"] = body["body"]
        return {}


@agent("test_pass")
def pass_agent(ctx) -> AgentResult:
    return AgentResult(True, "member MBR-222222 ok", metrics={"sensitive_data_leaks": 0})


def github(monkeypatch, fake: FakeGitHub):
    from qecore.integrations.github import GitHubClient

    monkeypatch.setattr(notify, "github_client", lambda: GitHubClient("gh-token", http=fake))
    monkeypatch.setattr(notify, "github_target", lambda: Target("acme/app", "abc", 7))


def test_github_status_follows_the_run_and_one_comment_is_kept(tmp_path, store, monkeypatch):
    fake = FakeGitHub()
    github(monkeypatch, fake)
    stages = [
        {"name": "check", "agent": "test_pass"},
        {"name": "release", "agent": "release_readiness", "approval": {"prompt": "sign off"}},
    ]
    path = tmp_path / "p.yaml"
    path.write_text(
        yaml.safe_dump(
            {"name": "p", "pack": "healthcare", "stages": stages, "notify": [{"github": {}}]}
        )
    )
    orch = Orchestrator(store, use_langfuse_env=False)
    run_id = orch.run(path)
    statuses = [b["state"] for m, u, b in fake.calls if u.endswith("/statuses/abc")]
    assert statuses == ["pending", "pending"]  # started, then waiting at the gate
    orch.decide(run_id, "release", approve=True, by="Dana")
    orch.advance(run_id)
    final = [b for m, u, b in fake.calls if u.endswith("/statuses/abc")][-1]
    assert final["state"] == "success" and "signed off by Dana" in final["description"]
    assert (
        len(fake.comments) == 1
        and "Decisions: release approved by Dana" in fake.comments[0]["body"]
    )
    assert "MBR-222222" not in json.dumps(fake.calls)


def test_a_github_outage_is_an_event_not_a_failed_run(tmp_path, store, monkeypatch):
    github(monkeypatch, FakeGitHub(fail=True))
    run_id = run_pipeline(
        tmp_path, store, [{"name": "check", "agent": "test_pass"}], notify=[{"github": {}}]
    )
    assert store.run(run_id)["status"] == "passed"
    assert "notify.failed" in [e["kind"] for e in store.events(run_id)]


def test_unknown_notifiers_are_refused_when_the_pipeline_loads(tmp_path, store):
    with pytest.raises(ValueError, match="unknown notifier"):
        run_pipeline(
            tmp_path, store, [{"name": "check", "agent": "test_pass"}], notify=[{"slack": {}}]
        )


# --- single sign-on -------------------------------------------------------------------------------


def test_proxy_identity_needs_the_shared_secret():
    auth = AuthConfig("proxy", SECRET)
    good = {
        "x-qe-proxy-secret": SECRET,
        "x-forwarded-email": "dana@corp.com",
        "x-forwarded-groups": "qa, release-managers",
    }
    who = auth.identify(good)
    assert who.verified and who.groups == {"qa", "release-managers"}
    assert auth.identify({**good, "x-qe-proxy-secret": "guess"}) is None  # spoofed headers
    assert auth.identify({"x-qe-proxy-secret": SECRET}) is None  # no user
    assert who.may_approve(["group:release-managers"]) and not who.may_approve(["boss@corp.com"])
    assert not Identity().may_approve(["group:qa"]) and Identity().may_approve([])


def test_proxy_mode_needs_a_real_secret(monkeypatch):
    monkeypatch.setenv("QE_AUTH", "proxy")
    monkeypatch.setenv("QE_AUTH_PROXY_SECRET", "short")
    with pytest.raises(RuntimeError, match="16"):
        AuthConfig.from_env()


def test_dashboard_signs_people_in_and_enforces_approvers(tmp_path, store):
    pytest.importorskip("fastapi", reason='the dashboard is the optional "platform" extra')
    from fastapi.testclient import TestClient

    from qecore.dashboard import create_app

    folder = tmp_path / "pipelines"
    folder.mkdir()
    (folder / "p.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "p",
                "pack": "healthcare",
                "stages": [
                    {
                        "name": "check",
                        "agent": "test_pass",
                        "approval": {"prompt": "ok?", "approvers": ["group:release-managers"]},
                    }
                ],
            }
        )
    )
    orch = Orchestrator(store, use_langfuse_env=False)
    client = TestClient(
        create_app(store, folder, orch, background=False, auth=AuthConfig("proxy", SECRET))
    )
    assert client.get("/api/runs").status_code == 401  # not through the proxy

    def as_(user, groups=""):
        return {
            "X-QE-Proxy-Secret": SECRET,
            "X-Forwarded-Email": user,
            "X-Forwarded-Groups": groups,
        }

    run_id = client.post(
        "/api/runs", json={"pipeline": "p.yaml"}, headers=as_("dev@corp.com")
    ).json()["run_id"]
    decide = f"/api/runs/{run_id}/approvals/check"
    assert (
        client.post(decide, json={"approve": True}, headers=as_("dev@corp.com", "qa")).status_code
        == 403
    )
    ok = client.post(
        decide,
        json={"approve": True, "by": "someone else"},
        headers=as_("rm@corp.com", "release-managers"),
    )
    assert ok.status_code == 200
    assert store.approval(run_id, "check")["decided_by"] == "rm@corp.com"  # typed name ignored
    assert client.get("/api/me", headers=as_("rm@corp.com")).json()["verified"] is True

    # Without sign-in, the same gate cannot be decided from the dashboard.
    local = TestClient(create_app(store, folder, orch, background=False, auth=AuthConfig()))
    second = local.post("/api/runs", json={"pipeline": "p.yaml"}).json()["run_id"]
    refused = local.post(f"/api/runs/{second}/approvals/check", json={"approve": True, "by": "x"})
    assert refused.status_code == 403


def test_cli_refuses_to_serve_beyond_localhost_without_sign_in(monkeypatch, capsys):
    from qecore.__main__ import main

    monkeypatch.delenv("QE_AUTH", raising=False)
    assert main(["--db", ":memory:", "dashboard", "--host", "0.0.0.0"]) == 1
    assert "Refusing" in capsys.readouterr().out
