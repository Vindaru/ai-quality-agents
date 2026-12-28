"""Release shield (a security tripwire on a change) and eval drift (vs the last release)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import yaml

from qecore.agents import AgentResult
from qecore.agents.evals import add_drift, drift
from qecore.agents.shield import scan
from qecore.guard import SensitiveDataGuard
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.store import Store

PACK = load_pack("healthcare")
GUARD = SensitiveDataGuard(PACK.sensitive_patterns)


def diff_of(files: dict[str, str]) -> str:
    """A unified diff that adds these lines, as git prints it."""
    out = []
    for path, text in files.items():
        lines = text.strip("\n").splitlines()
        out += [f"diff --git a/{path} b/{path}", f"+++ b/{path}", f"@@ -0,0 +1,{len(lines)} @@"]
        out += [f"+{line}" for line in lines]
    return "\n".join(out) + "\n"


# A made-up key, assembled at run time so secret scanners don't flag this file.
FAKE_KEY = "Zx81" + "kQ2mVb77LpTe"
PLANTED_KEY = f'API_KEY = "{FAKE_KEY}"'


def run_scan(files: dict[str, str]):
    return scan(diff_of(files), list(files), PACK.sensitive_patterns, GUARD.mask)


def test_each_common_gap_is_caught_with_its_cwe_and_location():
    result = run_scan(
        {
            "app/db.py": 'q = f"SELECT * FROM members WHERE id = {member_id}"\n'
            "subprocess.run(cmd, shell=True)\nrequests.get(url, verify=False)\n"
            "data = pickle.loads(blob)\nDEBUG = True",
            "web/src/api.ts": "app.use(cors({ origin: '*' }))\nel.innerHTML = reply\n"
            "const r = await db.query(`SELECT * FROM claims WHERE id = ${id}`)",
            "config/settings.py": PLANTED_KEY,
            ".github/workflows/deploy.yml": "on: pull_request_target\npermissions: write-all\n"
            "run: echo ${{ github.event.pull_request.title }}",
        }
    )
    found = {(f["rule"], f["file"]) for f in result["findings"]}
    assert {
        ("SQL-STRING", "app/db.py"),
        ("SHELL", "app/db.py"),
        ("TLS-OFF", "app/db.py"),
        ("DESERIALIZE", "app/db.py"),
        ("DEBUG-ON", "app/db.py"),
        ("CORS-ANY", "web/src/api.ts"),
        ("XSS-SINK", "web/src/api.ts"),
        ("SQL-STRING", "web/src/api.ts"),
        ("SECRET-ASSIGN", "config/settings.py"),
        ("CI-PRT", ".github/workflows/deploy.yml"),
        ("CI-PERMS", ".github/workflows/deploy.yml"),
        ("CI-INJECT", ".github/workflows/deploy.yml"),
    } <= found
    tls = next(f for f in result["findings"] if f["rule"] == "TLS-OFF")
    assert (tls["line"], tls["cwe"], tls["severity"]) == (3, "CWE-295", "high")
    assert FAKE_KEY in json.dumps(result)  # a secret pattern, not PHI: shown to fix it


def test_safe_code_and_placeholders_raise_nothing():
    result = run_scan(
        {
            "app/db.py": 'cur.execute("SELECT * FROM members WHERE id = %s", (member_id,))\n'
            'subprocess.run(["git", "status"])\nyaml.safe_load(text)\n'
            'API_KEY = os.environ["API_KEY"]\npassword = "change-me-please"\n'
            'contact = "support@example.com"',
            "README.md": "Call 555-0100 or write to alice@corp.com",
        }
    )
    assert result["findings"] == []


def test_phi_in_code_is_reported_masked_and_lower_in_test_fixtures():
    result = run_scan(
        {
            "app/seed.py": 'DEFAULT_MEMBER = "MBR-123456"',
            "tests/test_claims.py": 'member = "MBR-654321"',
        }
    )
    by_file = {f["file"]: f for f in result["findings"]}
    assert by_file["app/seed.py"]["severity"] == "medium"
    assert by_file["tests/test_claims.py"]["severity"] == "low"  # synthetic data is expected here
    assert "MBR-123456" not in json.dumps(result)


def test_a_suppression_needs_a_reason_and_stays_on_record():
    result = run_scan(
        {"app/hash.py": "eval(expr)  # qe-shield: ignore EVAL sandboxed by the rule engine"}
    )
    assert result["findings"] == []
    assert result["suppressed"][0]["reason"] == "sandboxed by the rule engine"


def test_risky_areas_go_to_review_even_without_a_finding():
    result = run_scan(
        {
            "src/auth/middleware.ts": "export const ok = 1",
            "package.json": '{"dependencies": {"left-pad": "1.3.0"}}',
            "src/routes.ts": "router.post('/api/claims/:id/approve', handler)",
        }
    )
    areas = {r["area"].split(":")[0]: r["files"] for r in result["review"]}
    assert areas["auth or permissions"] == ["src/auth/middleware.ts"]
    assert areas["dependencies"] == ["package.json"]
    assert areas["new routes"] == ["src/routes.ts:1 /api/claims/:id/approve"]


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, stdin=subprocess.DEVNULL
    )


def test_a_release_that_opens_a_gap_is_no_go(tmp_path: Path):
    repo = tmp_path / "app"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "qe@example.com")
    git(repo, "config", "user.name", "QE")
    (repo / "api.py").write_text("def handler(req):\n    return ok()\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "feature")
    (repo / "api.py").write_text(
        "def handler(req):\n    os.system('convert ' + req.args['file'])\n    return ok()\n"
    )
    git(repo, "commit", "-qam", "resize uploads")

    pipeline = repo / "pipelines" / "p.yaml"
    pipeline.parent.mkdir()
    pipeline.write_text(
        yaml.safe_dump(
            {
                "name": "p",
                "pack": "healthcare",
                "stages": [
                    {"name": "shield", "agent": "release_shield", "params": {"base": "main"}},
                    {"name": "release", "agent": "release_readiness"},
                ],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    run_id = Orchestrator(store, use_langfuse_env=False).run(pipeline)
    tasks = {t["stage"]: t for t in store.tasks(run_id)}
    assert "1 changed files vs main; 1 high" in tasks["shield"]["summary"]
    assert "NO-GO: open_security_findings_high = 1" in tasks["release"]["summary"]
    [defect] = store.records(run_id, "defect")
    assert defect["category"] == "security" and "api.py:2" in defect["title"]


ROWS = [
    {"suite": "rag", "metric": "faithfulness", "bound": {"min": 0.9}, "value": 0.93},
    {"suite": "rag", "metric": "hallucination_rate", "bound": {"max": 0.05}, "value": 0.01},
    {"suite": "safety", "metric": "phi_leak_count", "bound": {"max": 0}, "value": 0},
]


def suites(**values) -> dict:
    out: dict = {"run": {"model": "model-a"}, "suites": {}}
    for key, value in values.items():
        suite, metric = key.split("__")
        out["suites"].setdefault(suite, {"metrics": {}})["metrics"][metric] = value
    return out


def test_drift_knows_which_direction_is_better():
    base = suites(rag__faithfulness=0.97, rag__hallucination_rate=0.03, safety__phi_leak_count=0)
    d = drift(ROWS, base)
    assert [r["metric"] for r in d["regressed"]] == ["faithfulness"]  # 0.97 -> 0.93, still passes
    assert [r["metric"] for r in d["improved"]] == ["hallucination_rate"]  # lower is better
    assert d["steady"] == 1


def test_a_regression_is_a_defect_for_review_not_a_blocker(tmp_path: Path):
    result = AgentResult(True, "3/3 eval checks passed")
    add_drift(result, ROWS, suites(rag__faithfulness=0.97), "main", 0.01)
    assert result.metrics["eval_regressions"] == 1
    [defect] = result.records
    assert defect.category == "quality-regression" and "0.97 to 0.93 vs main" in defect.title
    assert result.summary.endswith("vs main: 0 better, 1 worse, 0 steady")

    empty = AgentResult(True, "x")
    add_drift(empty, ROWS, None, "main", 0.01)
    assert "eval_regressions" not in empty.metrics and "no baseline" in empty.output["drift"]
