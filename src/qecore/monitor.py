"""The monitor: scheduled runs, trends across runs, and alerts when something gets worse.

A monitor file lists what to run and when, and where alerts go::

    schedules:
      - {name: nightly-claims, pipeline: claimstream-qe.yaml, cron: "17 2 * * *"}  # UTC
      - {name: evals, pipeline: ai-quality-release.yaml, every: 6h}
    pack: healthcare                           # masks PHI in every alert before it leaves
    alerts:
      - webhook: {url_env: QE_ALERT_WEBHOOK}   # posts {"text": ...}; the URL is a secret
    rules: {risk_jump: 15, approval_waiting_hours: 24}

``python -m qecore monitor tick`` runs what is due and checks every finished run once. Run it
from cron, a systemd timer or a CI schedule, or keep ``monitor watch`` running. Each time slot is
claimed in the store before its run starts, so two monitors never run it twice, and a monitor
that was down catches up once, not once per missed slot.

Alerts compare a run with the previous finished run of the same pipeline, so they fire when
something changes, not on every run of a known problem: a worse verdict, a gate that newly
fails, a risk jump, new regressions, a broken stage, and the recovery when it clears.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from qecore.guard import SensitiveDataGuard
from qecore.store import Store

DONE = ("passed", "failed", "rejected")
RANK = {"GO": 0, "GO WITH REVIEW": 1, "NO-GO": 2}
DEFAULT_RULES = {"risk_jump": 15.0, "approval_waiting_hours": 24.0, "history": 30}


# --- schedules ----------------------------------------------------------------------------------


def _field(spec: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in spec.split(","):
        rng, _, step = part.partition("/")
        if rng == "*":
            start, end = low, high
        elif "-" in rng:
            a, b = rng.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = end = int(rng)
            if step:
                end = high
        if not (low <= start <= end <= high):
            raise ValueError(f"cron field {spec!r} is outside {low}-{high}")
        values.update(range(start, end + 1, int(step or 1)))
    return values


@dataclass
class Cron:
    """A five-field cron expression (minute hour day month weekday), in UTC."""

    text: str
    minutes: set[int] = field(init=False)
    hours: set[int] = field(init=False)
    days: set[int] = field(init=False)
    months: set[int] = field(init=False)
    weekdays: set[int] = field(init=False)
    any_day: bool = field(init=False)
    any_weekday: bool = field(init=False)

    def __post_init__(self) -> None:
        parts = self.text.split()
        if len(parts) != 5:
            raise ValueError(f"cron needs 5 fields (minute hour day month weekday): {self.text!r}")
        self.minutes = _field(parts[0], 0, 59)
        self.hours = _field(parts[1], 0, 23)
        self.days = _field(parts[2], 1, 31)
        self.months = _field(parts[3], 1, 12)
        self.weekdays = {d % 7 for d in _field(parts[4], 0, 7)}  # 0 and 7 are both Sunday
        self.any_day, self.any_weekday = parts[2] == "*", parts[4] == "*"

    def _day_matches(self, t: datetime) -> bool:
        if t.month not in self.months:
            return False
        day, weekday = t.day in self.days, (t.isoweekday() % 7) in self.weekdays
        if self.any_day or self.any_weekday:  # cron: both restricted means either may match
            return day and weekday
        return day or weekday

    def last_before(self, now: float) -> float:
        """The latest time at or before ``now`` that the expression names."""
        t = datetime.fromtimestamp(now, UTC).replace(second=0, microsecond=0)
        floor = t - timedelta(days=400)
        while t > floor:
            if not self._day_matches(t):
                t = t.replace(hour=0, minute=0) - timedelta(minutes=1)
            elif t.hour not in self.hours:
                t = t.replace(minute=0) - timedelta(minutes=1)
            elif t.minute in self.minutes:
                return t.timestamp()
            else:
                t -= timedelta(minutes=1)
        raise ValueError(f"cron {self.text!r} names no time in the last 400 days")

    def next_after(self, now: float) -> float:
        """The first time after ``now`` that the expression names."""
        t = datetime.fromtimestamp(now, UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        ceiling = t + timedelta(days=400)
        while t < ceiling:
            if not self._day_matches(t):
                t = t.replace(hour=0, minute=0) + timedelta(days=1)
            elif t.hour not in self.hours:
                t = t.replace(minute=0) + timedelta(hours=1)
            elif t.minute in self.minutes:
                return t.timestamp()
            else:
                t += timedelta(minutes=1)
        raise ValueError(f"cron {self.text!r} names no time in the next 400 days")


EVERY = re.compile(r"^(\d+)\s*([mhd])$")


def every_seconds(text: str) -> int:
    match = EVERY.match(str(text).strip())
    if not match:
        raise ValueError(f"every: must look like 30m, 6h or 1d, not {text!r}")
    seconds = int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]
    if seconds < 300:
        raise ValueError("every: the shortest interval is 5m")
    return seconds


@dataclass
class Schedule:
    name: str
    pipeline: Path
    cron: Cron | None = None
    every: int | None = None

    def last_slot(self, now: float) -> float:
        if self.cron:
            return self.cron.last_before(now)
        assert self.every
        return now - now % self.every  # aligned to the epoch: the same slots after a restart

    def next_slot(self, now: float) -> float:
        if self.cron:
            return self.cron.next_after(now)
        return self.last_slot(now) + float(self.every or 0)

    def missed_between(self, last: float, slot: float, cap: int = 1000) -> int:
        """How many slots fell strictly between ``last`` and ``slot``: runs that never happened."""
        if self.every:
            return max(0, int(round((slot - last) / self.every)) - 1)
        count, t = 0, slot
        while count < cap:
            t = self.cron.last_before(t - 60)  # type: ignore[union-attr]
            if t <= last:
                break
            count += 1
        return count


@dataclass
class Monitor:
    path: Path
    schedules: list[Schedule]
    alerts: list[dict[str, Any]]
    rules: dict[str, float]
    pack: str = "generic"  # its sensitive-data patterns mask every alert before it is sent


def load(path: Path) -> Monitor:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent
    schedules, names = [], set()
    for entry in data.get("schedules") or []:
        name = str(entry.get("name") or "")
        if not re.fullmatch(r"[\w.-]+", name) or name in names:
            raise ValueError(f"schedule names must be unique words: {name!r}")
        names.add(name)
        if ("cron" in entry) == ("every" in entry):
            raise ValueError(f"schedule {name}: give exactly one of cron or every")
        pipeline = (base / str(entry["pipeline"])).resolve()
        if not pipeline.is_file():
            raise ValueError(f"schedule {name}: {pipeline} not found")
        schedules.append(
            Schedule(
                name,
                pipeline,
                cron=Cron(str(entry["cron"])) if "cron" in entry else None,
                every=every_seconds(entry["every"]) if "every" in entry else None,
            )
        )
    rules = {**DEFAULT_RULES, **(data.get("rules") or {})}
    return Monitor(
        path, schedules, list(data.get("alerts") or []), rules, str(data.get("pack", "generic"))
    )


def due(store: Store, monitor: Monitor, now: float) -> list[tuple[Schedule, float, int]]:
    """Schedules whose latest slot has not run: (schedule, slot, slots missed before it).

    A schedule seen for the first time is armed, not run: adding one never starts a run at once.
    """
    out = []
    for s in monitor.schedules:
        slot = s.last_slot(now)
        state = store.schedule_state(s.name)
        if state is None:
            store.arm_schedule(s.name, slot)
            continue
        if slot > state["last_slot"]:
            missed = s.missed_between(state["last_slot"], slot)
            out.append((s, slot, missed))
    return out


# --- trends -------------------------------------------------------------------------------------


def trends(store: Store, pipeline: str, limit: int = 30) -> dict[str, Any]:
    """Each finished run of a pipeline, oldest first, with its verdict, risk and gate metrics."""
    points = []
    for run in reversed(store.recent_runs(pipeline, before=time.time() + 1, runs=limit)):
        tasks = store.tasks(run["id"])
        release = next((t for t in reversed(tasks) if t["agent"] == "release_readiness"), None)
        out = (release or {}).get("output") or {}
        risk = next(
            (t["output"]["risk"] for t in reversed(tasks) if (t.get("output") or {}).get("risk")),
            None,
        )
        metrics: dict[str, float] = {}
        for t in tasks:  # every stage's metrics; a later attempt of a stage replaces an earlier
            metrics.update((t.get("output") or {}).get("metrics") or {})
        metrics.update({g["gate"]: g["value"] for g in out.get("gates", [])})
        metrics = {k: float(v) for k, v in metrics.items() if _number(v)}
        if risk:
            metrics["release_risk_score"] = float(risk["score"])
        points.append(
            {
                "run": run["id"],
                "started": run["started_at"],
                "status": run["status"],
                "verdict": run.get("verdict"),
                "failing_gates": [g["gate"] for g in out.get("gates", []) if g["state"] == "fail"],
                "metrics": metrics,
            }
        )
    gates = {}
    for p in points:  # the gate bars, so a chart can draw its limit line
        release = next(
            (t for t in reversed(store.tasks(p["run"])) if t["agent"] == "release_readiness"),
            None,
        )
        for g in ((release or {}).get("output") or {}).get("gates", []):
            gates[g["gate"]] = {"max": g["max"], "blocks": g["blocks"]}
    return {"pipeline": pipeline, "points": points, "gates": gates}


def _number(v: Any) -> bool:
    return isinstance(v, int | float) and not isinstance(v, bool)


# --- alerts -------------------------------------------------------------------------------------


@dataclass
class Alert:
    key: str  # what it is about, so it is raised once per run
    severity: str  # critical, warning, info
    title: str
    detail: str = ""


def _gates(run: dict[str, Any] | None, store: Store) -> tuple[set[str], dict[str, Any]]:
    if run is None:
        return set(), {}
    tasks = store.tasks(run["id"])
    release = next((t for t in reversed(tasks) if t["agent"] == "release_readiness"), None)
    out = (release or {}).get("output") or {}
    risk = next(
        (t["output"]["risk"] for t in reversed(tasks) if (t.get("output") or {}).get("risk")),
        None,
    )
    rca = next(
        (
            t["output"]["root_causes"]
            for t in reversed(tasks)
            if "root_causes" in (t.get("output") or {})
        ),
        [],
    )
    failing = {g["gate"] for g in out.get("gates", []) if g["state"] == "fail"}
    broken = [
        t["stage"] for t in tasks if t["status"] == "failed" and t["agent"] != "release_readiness"
    ]
    return failing, {"risk": risk, "rca": rca, "broken": broken, "gates": out.get("gates", [])}


def compare(store: Store, run_id: str, rules: dict[str, float]) -> list[Alert]:
    """What changed for the worse (or got better) since the pipeline's previous finished run."""
    run = store.run(run_id)
    if run is None or run["status"] not in DONE:
        return []
    before = store.recent_runs(run["pipeline"], before=run["started_at"], runs=1)
    prev = before[0] if before else None
    now_fail, now = _gates(run, store)
    was_fail, was = _gates(prev, store)
    name, alerts = run["pipeline"], []

    verdict, old = run.get("verdict"), (prev or {}).get("verdict")
    worse = verdict and RANK.get(verdict, 0) > RANK.get(old or "GO", 0)
    if worse or (prev is None and verdict == "NO-GO"):
        severity = "critical" if verdict == "NO-GO" else "warning"
        was_text = f"was {old}" if old else "first run"
        alerts.append(
            Alert("verdict", severity, f"{name}: {verdict} ({was_text})", run.get("summary") or "")
        )
    elif old and verdict and RANK.get(verdict, 0) < RANK.get(old, 0):
        alerts.append(Alert("verdict", "info", f"{name}: back to {verdict} (was {old})"))

    old_values = {g["gate"]: g["value"] for g in was.get("gates", [])}
    for gate in sorted(now_fail & was_fail):  # already failing, and now further from its bar
        g = next(x for x in now["gates"] if x["gate"] == gate)
        before_value = old_values.get(gate)
        if _number(g["value"]) and _number(before_value) and g["value"] > before_value:
            alerts.append(
                Alert(
                    f"gate-worse:{gate}",
                    "critical" if g["blocks"] else "warning",
                    f"{name}: {gate} {before_value:g} -> {g['value']:g} (max {g['max']:g})",
                    "already failing, and worse than the last run",
                )
            )
    for gate in sorted(now_fail - was_fail):
        g = next(x for x in now["gates"] if x["gate"] == gate)
        severity = "critical" if g["blocks"] else "warning"
        alerts.append(
            Alert(
                f"gate:{gate}",
                severity,
                f"{name}: {gate} = {g['value']:g} (max {g['max']:g})",
                "newly failing" + ("" if g["blocks"] else ", for review"),
            )
        )
    if was_fail - now_fail and prev is not None:
        alerts.append(
            Alert(
                "gates-cleared",
                "info",
                f"{name}: gates pass again: {', '.join(sorted(was_fail - now_fail))}",
            )
        )

    score, old_score = (now["risk"] or {}).get("score"), (was.get("risk") or {}).get("score")
    if score is not None and old_score is not None and score - old_score >= rules["risk_jump"]:
        alerts.append(
            Alert(
                "risk",
                "warning",
                f"{name}: release risk {old_score:g} -> {score:g}/100",
                (now["risk"] or {}).get("level", ""),
            )
        )

    new = [c for c in now["rca"] if c["verdict"] == "new"]
    if new:
        tests = sorted({t for c in new for t in c["tests"]})
        suspect = next((c["suspects"][0]["file"] for c in new if c.get("suspects")), "")
        alerts.append(
            Alert(
                "new-regressions",
                "critical",
                f"{name}: {len(tests)} test{'s' if len(tests) != 1 else ''} started failing"
                " with this change",
                ", ".join(tests[:8]) + (f"; first suspect {suspect}" if suspect else ""),
            )
        )

    newly_broken = sorted(set(now["broken"]) - set(was.get("broken", [])))
    if newly_broken:
        alerts.append(
            Alert("broken", "warning", f"{name}: stages failed to run: {', '.join(newly_broken)}")
        )
    return alerts


def waiting(store: Store, rules: dict[str, float], now: float) -> list[tuple[str, Alert]]:
    """Approvals nobody has decided for longer than the rule allows."""
    limit = float(rules["approval_waiting_hours"]) * 3600
    out = []
    for a in store.approvals(status="pending"):
        if now - a["requested_at"] >= limit:
            hours = (now - a["requested_at"]) / 3600
            run = store.run(a["run_id"]) or {}
            out.append(
                (
                    a["run_id"],
                    Alert(
                        f"waiting:{a['stage']}",
                        "warning",
                        f"{run.get('pipeline', '?')}: {a['stage']} has waited {hours:.0f} h"
                        " for a person",
                    ),
                )
            )
    return out


# --- delivery -----------------------------------------------------------------------------------

Sender = Callable[[dict[str, Any], dict[str, Any]], str]
SENDERS: dict[str, Sender] = {}


def sender(name: str) -> Callable[[Sender], Sender]:
    def register(fn: Sender) -> Sender:
        SENDERS[name] = fn
        return fn

    return register


ICON = {"critical": "🔴", "warning": "🟠", "info": "🟢"}


def text(alert: dict[str, Any]) -> str:
    line = f"{ICON.get(alert['severity'], '')} [{alert['severity']}] {alert['title']}"
    if alert.get("detail"):
        line += f"\n{alert['detail']}"
    if alert.get("url"):
        line += f"\n{alert['url']}"
    return line


@sender("webhook")
def webhook_sender(alert: dict[str, Any], config: dict[str, Any]) -> str:
    """POST ``{"text": ...}``, which Slack, Mattermost and Rocket.Chat incoming webhooks read.
    The URL comes from an environment variable: a webhook URL is a secret."""
    env = str(config.get("url_env", "QE_ALERT_WEBHOOK"))
    url = os.getenv(env, "")
    if not url:
        return f"skipped: {env} is not set"
    local = re.match(r"^http://(127\.0\.0\.1|localhost)(:\d+)?/", url)
    if not url.startswith("https://") and not local:
        raise ValueError(f"{env} must be an https:// URL")
    body = json.dumps({"text": text(alert)}).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - scheme checked above
        return f"sent ({resp.status})"


def raise_alert(
    store: Store, monitor: Monitor, run_id: str, alert: Alert, guard: SensitiveDataGuard
) -> bool:
    """Record the alert and send it, once per run and key. Returns False if already raised."""
    if any(
        e["kind"] == "alert.raised" and e["data"].get("key") == alert.key
        for e in store.events(run_id)
    ):
        return False
    dashboard = os.getenv("QE_DASHBOARD_URL", "").rstrip("/")
    data = guard.mask(
        {
            "key": alert.key,
            "severity": alert.severity,
            "title": alert.title,
            "detail": alert.detail,
            "url": f"{dashboard}/#run={run_id}" if dashboard else "",
        }
    )
    store.event(run_id, "alert.raised", **data)
    for entry in monitor.alerts:
        for name, config in entry.items():
            try:
                fn = SENDERS.get(name)
                if fn is None:
                    raise ValueError(f"unknown alert target {name!r}")
                result = fn(data, config or {})
                kind = "alert.skipped" if result.startswith("skipped") else "alert.sent"
                store.event(run_id, kind, key=alert.key, target=name, result=result)
            except Exception as exc:  # noqa: BLE001 - a dead webhook never stops the monitor
                store.event(
                    run_id,
                    "alert.failed",
                    key=alert.key,
                    target=name,
                    error=guard.mask(f"{type(exc).__name__}: {exc}"),
                )
    return True


def tick(
    store: Store,
    monitor: Monitor,
    run_pipeline: Callable[[Path], str],
    guard: SensitiveDataGuard,
    now: float | None = None,
) -> dict[str, Any]:
    """One pass: run what is due, then check every finished run that was not checked yet."""
    now = time.time() if now is None else now
    started = []
    for schedule, slot, missed in due(store, monitor, now):
        if not store.claim_slot(schedule.name, slot):
            continue  # another monitor took it
        run_id = run_pipeline(schedule.pipeline)
        store.set_schedule_run(schedule.name, run_id)
        store.event(run_id, "monitor.scheduled", schedule=schedule.name, slot=slot, missed=missed)
        started.append({"schedule": schedule.name, "run": run_id, "missed": missed})
        if missed:
            raise_alert(
                store,
                monitor,
                run_id,
                Alert(
                    "missed",
                    "warning",
                    f"{schedule.name}: {missed} scheduled runs were missed"
                    " (the monitor was not running)",
                    "ran once now to catch up",
                ),
                guard,
            )

    raised = 0
    for run in store.unchecked_runs(store.monitor_since()):
        for alert in compare(store, run["id"], monitor.rules):
            raised += raise_alert(store, monitor, run["id"], alert, guard)
        store.event(run["id"], "monitor.checked")
    for run_id, alert in waiting(store, monitor.rules, now):
        raised += raise_alert(store, monitor, run_id, alert, guard)
    return {"started": started, "alerts": raised}


def schedule_rows(store: Store, monitor: Monitor, now: float | None = None) -> list[dict[str, Any]]:
    now = time.time() if now is None else now
    rows = []
    for s in monitor.schedules:
        state = store.schedule_state(s.name) or {}
        run = store.run(state["run_id"]) if state.get("run_id") else None
        rows.append(
            {
                "name": s.name,
                "pipeline": s.pipeline.name,
                "when": f"{s.cron.text} UTC" if s.cron else _every_text(s.every or 0),
                "next": s.next_slot(now),
                "last_run": run,
            }
        )
    return rows


def _every_text(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"every {seconds // 86400} d"
    if seconds % 3600 == 0:
        return f"every {seconds // 3600} h"
    return f"every {seconds // 60} min"


def default_path() -> Path:
    return Path(os.getenv("QE_MONITOR", "pipelines/monitor.yaml"))
