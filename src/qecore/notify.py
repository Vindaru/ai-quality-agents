"""Notifiers: tell other systems how a run stands, each time it changes.

A pipeline lists them::

    notify:
      - github: {review_status: pending}   # commit status + one PR comment

A notifier is called when a run starts waiting for a person and when it ends. It is skipped,
with an event saying why, when it is not configured (no token outside CI, for example). Its
failures are recorded as events and never change the run: a GitHub outage must not fail a
release check.
"""

from __future__ import annotations

import os
import traceback
from collections.abc import Callable
from typing import Any

from qecore import traceability
from qecore.guard import SensitiveDataGuard
from qecore.integrations.github import GitHubClient, target_from_env
from qecore.store import Store

Notifier = Callable[[dict[str, Any], dict[str, Any]], str]
NOTIFIERS: dict[str, Notifier] = {}
# How notifiers reach GitHub. Tests replace these.
github_client: Callable[[], GitHubClient | None] = GitHubClient.from_env
github_target = target_from_env


def notifier(name: str) -> Callable[[Notifier], Notifier]:
    def register(fn: Notifier) -> Notifier:
        NOTIFIERS[name] = fn
        return fn

    return register


def run_summary(store: Store, run_id: str) -> dict[str, Any]:
    run = store.run(run_id) or {}
    tasks = store.tasks(run_id)
    last: dict[str, dict[str, Any]] = {}
    for t in tasks:
        last[t["stage"]] = t
    release = next((t for t in reversed(tasks) if t["agent"] == "release_readiness"), None)
    approvals = store.approvals(run_id=run_id)
    dashboard = os.getenv("QE_DASHBOARD_URL", "").rstrip("/")
    return {
        "run": run,
        "stages": list(last.values()),
        "gates": (release or {}).get("output", {}).get("gates", []) if release else [],
        "approvals": approvals,
        "pending": next((a for a in approvals if a["status"] == "pending"), None),
        "trace": traceability.build(lambda kind: store.records(run_id, kind)),
        "url": f"{dashboard}/#run={run_id}" if dashboard else "",
        "risk": next(
            (t["output"]["risk"] for t in reversed(tasks) if (t.get("output") or {}).get("risk")),
            None,
        ),
        "root_causes": next(
            (
                t["output"]["root_causes"]
                for t in reversed(tasks)
                if "root_causes" in (t.get("output") or {})
            ),
            [],
        ),
    }


def _state(s: dict[str, Any], review_status: str) -> tuple[str, str]:
    run, verdict = s["run"], s["run"].get("verdict")
    if run["status"] == "waiting_approval":
        stage = s["pending"]["stage"] if s["pending"] else "a gate"
        return "pending", f"{verdict + ': ' if verdict else ''}waiting for a person at {stage}"
    if run["status"] == "passed":
        signed = [a for a in s["approvals"] if a["status"] == "approved"]
        by = f", signed off by {signed[-1]['decided_by']}" if signed else ""
        if verdict == "GO WITH REVIEW" and not signed:
            release = next(
                (t for t in reversed(s["stages"]) if t["agent"] == "release_readiness"), None
            )
            return review_status, (release or {}).get("summary") or "GO WITH REVIEW"
        return "success", f"{verdict or 'passed'}{by}"
    if run["status"] in ("failed", "rejected"):
        return "failure", run.get("summary") or run["status"]
    return "pending", "running"


def markdown(s: dict[str, Any]) -> str:
    run, t = s["run"], s["trace"]
    lines = [
        f"### QE platform: {run.get('pipeline')} · **{run.get('verdict') or run.get('status')}**",
        "",
    ]
    if s["pending"]:
        lines += [
            f"Waiting for a person at **{s['pending']['stage']}**: {s['pending']['prompt']}",
            "",
        ]
    if run.get("summary"):
        lines += [run["summary"], ""]
    lines += ["| Stage | Status | Result |", "|---|---|---|"]
    lines += [
        f"| {x['stage']} | {x['status']} | {(x['summary'] or '').replace('|', '/')[:160]} |"
        for x in s["stages"]
    ]
    if s.get("risk"):
        k = s["risk"]
        lines += [
            "",
            f"**Release risk {k['score']}/100 ({k['level']})**, confidence {k['confidence']:.0%}",
        ]
        lines += [
            f"- {f['factor'].replace('_', ' ')} (+{f['points']}): {f['why']}"
            for f in k["factors"][:4]
            if f["points"] > 0
        ]
    if s.get("root_causes"):
        lines += ["", "| Root cause | Kind | Tests | Next step |", "|---|---|---|---|"]
        lines += [
            f"| {c['id']} | {c['verdict']} | {len(c['tests'])} | {c['next_step']} |"
            for c in s["root_causes"][:5]
        ]
    if s["gates"]:
        lines += ["", "| Release gate | Value | Max | Result |", "|---|---|---|---|"]
        lines += [
            f"| {g['gate']} | {'–' if g['value'] is None else g['value']} | {g['max']} "
            f"| {g['state']} |"
            for g in s["gates"]
        ]
    tt = t["totals"]
    if tt["test_cases"]:
        lines += [
            "",
            f"Traceability: {tt['requirements']} requirements, {tt['test_cases']} test cases, "
            f"{tt['results']} results, {tt['defects']} defects.",
        ]
    for d in t["defects"]:
        key = f" ({d['tracker_key']})" if d.get("tracker_key") else ""
        on = f" on {d['requirement_id']}" if d.get("requirement_id") else ""
        lines.append(f"- {d['category']}{key}{on}: {d['title']}")
    decided = [a for a in s["approvals"] if a["status"] != "pending"]
    if decided:
        lines += [
            "",
            "Decisions: "
            + "; ".join(f"{a['stage']} {a['status']} by {a['decided_by']}" for a in decided),
        ]
    if s["url"]:
        lines += ["", f"[Open the run]({s['url']})"]
    return "\n".join(lines)


@notifier("github")
def github_notifier(summary: dict[str, Any], config: dict[str, Any]) -> str:
    client, target = github_client(), github_target()
    if client is None or target is None:
        return "skipped: no GITHUB_TOKEN or repository (runs outside GitHub Actions)"
    run = summary["run"]
    state, text = _state(summary, config.get("review_status", "pending"))
    context = config.get("context", f"qe-platform/{run['pipeline']}")
    client.set_status(target, state, text, context, summary["url"])
    if target.pr is None or not config.get("comment", True):
        return f"status {state}"
    done = client.upsert_comment(
        target, f"<!-- qe-platform:{run['pipeline']} -->", markdown(summary)
    )
    return f"status {state}, comment {done}"


@notifier("step_summary")
def step_summary_notifier(summary: dict[str, Any], config: dict[str, Any]) -> str:
    """Append the run's report to the GitHub Actions job page."""
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if not path:
        return "skipped: not running in GitHub Actions"
    if summary["run"]["status"] not in ("passed", "failed", "rejected"):
        return "skipped: written when the run ends"
    with open(path, "a", encoding="utf-8") as f:
        f.write(markdown(summary) + "\n")
    return "written"


def notify(
    store: Store, run_id: str, configs: list[dict[str, Any]], guard: SensitiveDataGuard
) -> None:
    if not configs:
        return
    summary = guard.mask(run_summary(store, run_id))  # nothing sensitive leaves the platform
    for entry in configs:
        for name, config in entry.items():
            fn = NOTIFIERS.get(name)
            try:
                if fn is None:
                    raise ValueError(f"unknown notifier {name!r}")
                result = fn(summary, config or {})
                store.event(
                    run_id,
                    "notify.sent" if not result.startswith("skipped") else "notify.skipped",
                    notifier=name,
                    result=result,
                )
            except Exception as exc:  # noqa: BLE001 - a notifier never fails a run
                store.event(
                    run_id,
                    "notify.failed",
                    notifier=name,
                    error=guard.mask("".join(traceback.format_exception_only(exc)).strip()),
                )
