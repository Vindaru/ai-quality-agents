"""Phase 6: scheduled runs, alerts on change, and trends."""

from __future__ import annotations

import http.server
import json
import threading
from calendar import timegm
from pathlib import Path

import pytest
import yaml

from qecore import monitor
from qecore.agents import AgentResult, agent
from qecore.guard import SensitiveDataGuard
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.store import Store

GUARD = SensitiveDataGuard(load_pack("healthcare").sensitive_patterns)
STATE = {"defects": 0}


def utc(y, mo, d, h=0, mi=0) -> float:
    return float(timegm((y, mo, d, h, mi, 0)))


@agent("monitor_probe")
def monitor_probe(ctx) -> AgentResult:
    """A product whose defect count the test sets, with every generic gate measured."""
    n = STATE["defects"]
    return AgentResult(
        True,
        f"{n} defects; member SSN 123-45-6789 in a log line",  # masked before any alert
        metrics={
            "product_defects": float(n),
            "sensitive_data_leaks": 0.0,
            "requirements_without_tests": 0.0,
            "p1_tests_failing": 0.0,
        },
    )


def test_cron_finds_the_last_and_next_time_it_names():
    nightly = monitor.Cron("17 2 * * *")
    assert nightly.last_before(utc(2026, 12, 28, 1, 0)) == utc(2026, 12, 27, 2, 17)
    assert nightly.next_after(utc(2026, 12, 28, 1, 0)) == utc(2026, 12, 28, 2, 17)
    weekdays = monitor.Cron("43 5 * * 1-5")
    saturday = utc(2026, 12, 26, 12)  # 26 December 2026 is a Saturday
    assert weekdays.last_before(saturday) == utc(2026, 12, 25, 5, 43)
    assert weekdays.next_after(saturday) == utc(2026, 12, 28, 5, 43)
    assert monitor.Cron("*/15 * * * *").last_before(utc(2026, 1, 1, 10, 44)) == utc(
        2026, 1, 1, 10, 30
    )
    # Day of month and weekday both given: either one matches, as in cron.
    first_or_monday = monitor.Cron("0 0 1 * 1")
    assert first_or_monday.next_after(utc(2026, 12, 25)) == utc(2026, 12, 28)
    for bad in ("* * *", "61 * * * *", "0 25 * * *"):
        with pytest.raises(ValueError):
            monitor.Cron(bad)
    assert monitor.every_seconds("6h") == 21600
    with pytest.raises(ValueError):
        monitor.every_seconds("1m")


def setup(tmp_path: Path, schedule: dict, alerts: list | None = None) -> tuple:
    pipe = tmp_path / "probe.yaml"
    pipe.write_text(
        yaml.safe_dump(
            {
                "name": "probe",
                "stages": [
                    {"name": "probe", "agent": "monitor_probe"},
                    {"name": "release", "agent": "release_readiness"},
                ],
            }
        )
    )
    mon = tmp_path / "monitor.yaml"
    mon.write_text(
        yaml.safe_dump(
            {
                "pack": "healthcare",
                "schedules": [{"name": "probe-run", "pipeline": "probe.yaml", **schedule}],
                "alerts": alerts or [],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    orch = Orchestrator(store, use_langfuse_env=False)
    return store, orch, monitor.load(mon)


def test_a_slot_runs_once_even_with_two_monitors_and_a_down_monitor_catches_up_once(tmp_path):
    store, orch, mon = setup(tmp_path, {"every": "1h"})
    STATE["defects"] = 0
    t0 = utc(2026, 12, 28, 9, 30)
    assert monitor.tick(store, mon, orch.run, GUARD, now=t0)["started"] == []  # armed, not run
    first = monitor.tick(store, mon, orch.run, GUARD, now=t0 + 3600)["started"]
    assert [s["missed"] for s in first] == [0]
    assert monitor.tick(store, mon, orch.run, GUARD, now=t0 + 3700)["started"] == []  # same slot
    assert not store.claim_slot("probe-run", utc(2026, 12, 28, 10))  # a second monitor loses

    later = monitor.tick(store, mon, orch.run, GUARD, now=t0 + 4 * 3600)["started"]
    assert [s["missed"] for s in later] == [2]  # 11:00 and 12:00 never ran; 13:00 runs once
    alerts = [a for a in store.alerts() if a["key"] == "missed"]
    assert len(alerts) == 1 and "2 scheduled runs were missed" in alerts[0]["title"]


class Hook(http.server.BaseHTTPRequestHandler):
    got: list[dict] = []

    def do_POST(self):  # noqa: N802
        Hook.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def test_alerts_fire_when_things_change_not_on_every_run(tmp_path, monkeypatch):
    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("QE_TEST_HOOK", f"http://127.0.0.1:{server.server_port}/hook")
    Hook.got = []
    store, orch, mon = setup(tmp_path, {"every": "1h"}, [{"webhook": {"url_env": "QE_TEST_HOOK"}}])
    pipe = tmp_path / "probe.yaml"

    STATE["defects"] = 0
    history = orch.run(pipe)  # before the monitor ever ran: history, not news
    store.monitor_since()

    def run_and_tick(defects: int) -> list[dict]:
        STATE["defects"] = defects
        run_id = orch.run(pipe)
        monitor.tick(store, mon, orch.run, GUARD)
        return [e["data"] for e in store.events(run_id) if e["kind"] == "alert.raised"]

    assert run_and_tick(0) == []  # GO, as before
    broke = run_and_tick(2)
    assert {(a["key"], a["severity"]) for a in broke} == {
        ("verdict", "critical"),
        ("gate:product_defects", "critical"),
    }
    assert run_and_tick(2) == []  # still NO-GO, no worse: not repeated
    worse = run_and_tick(3)
    assert [(a["key"], a["title"]) for a in worse] == [
        ("gate-worse:product_defects", "probe: product_defects 2 -> 3 (max 0)")
    ]
    fixed = run_and_tick(0)
    assert {a["key"] for a in fixed} == {"verdict", "gates-cleared"}
    assert all(a["severity"] == "info" for a in fixed)

    assert not [e for e in store.events(history) if e["kind"].startswith("alert")]
    texts = [m["text"] for m in Hook.got]
    assert len(texts) == 5 and "[critical] probe: NO-GO (was GO)" in texts[0]
    assert not any("123-45-6789" in t for t in texts)  # masked before it left
    server.shutdown()


def test_a_webhook_must_be_https_and_a_dead_one_never_stops_the_monitor(tmp_path, monkeypatch):
    monkeypatch.setenv("QE_TEST_HOOK", "http://example.org/hook")
    store, orch, mon = setup(tmp_path, {"every": "1h"}, [{"webhook": {"url_env": "QE_TEST_HOOK"}}])
    store.monitor_since()
    STATE["defects"] = 1
    run_id = orch.run(tmp_path / "probe.yaml")
    monitor.tick(store, mon, orch.run, GUARD)
    failed = [e["data"] for e in store.events(run_id) if e["kind"] == "alert.failed"]
    assert failed and "https://" in failed[0]["error"]
    assert any(e["kind"] == "alert.raised" for e in store.events(run_id))


def test_a_gate_waiting_too_long_is_raised_once(tmp_path):
    pipe = tmp_path / "gate.yaml"
    pipe.write_text(
        yaml.safe_dump(
            {
                "name": "gate",
                "stages": [
                    {"name": "probe", "agent": "monitor_probe", "approval": {"prompt": "look"}},
                ],
            }
        )
    )
    store = Store(tmp_path / "qe.db")
    run_id = Orchestrator(store, use_langfuse_env=False).run(pipe)
    mon = monitor.Monitor(tmp_path / "m.yaml", [], [], {**monitor.DEFAULT_RULES})
    asked = store.approvals(run_id=run_id)[0]["requested_at"]
    monitor.tick(store, mon, lambda p: "", GUARD, now=asked + 3600)
    assert store.alerts() == []
    monitor.tick(store, mon, lambda p: "", GUARD, now=asked + 25 * 3600)
    monitor.tick(store, mon, lambda p: "", GUARD, now=asked + 26 * 3600)
    alerts = store.alerts()
    assert len(alerts) == 1 and "probe has waited 25 h for a person" in alerts[0]["title"]


def test_trends_list_each_run_with_its_verdict_and_gates(tmp_path):
    store, orch, _ = setup(tmp_path, {"every": "1h"})
    for n in (0, 2, 0):
        STATE["defects"] = n
        orch.run(tmp_path / "probe.yaml")
    data = monitor.trends(store, "probe")
    assert [p["verdict"] for p in data["points"]] == ["GO", "NO-GO", "GO"]
    assert [p["metrics"]["product_defects"] for p in data["points"]] == [0, 2, 0]
    assert data["points"][1]["failing_gates"] == ["product_defects"]
    assert data["gates"]["product_defects"] == {"max": 0.0, "blocks": True}
