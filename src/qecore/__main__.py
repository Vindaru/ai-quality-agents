"""Command line for the QE platform.

    python -m qecore run pipelines/ai-quality-release.yaml
    python -m qecore status [RUN_ID]
    python -m qecore approve RUN_ID STAGE --by "Your Name" [--note "..."]
    python -m qecore reject  RUN_ID STAGE --by "Your Name" --note "why"
    python -m qecore send-back RUN_ID STAGE --by "Your Name" --note "what to change"
        (review gates: add --role qa_lead, security_lead, ... when more than one is open)
    python -m qecore ledger RUN_ID        # each stage's work, usage, review and handoff
    python -m qecore benchmark [--update-baseline]   # planted problems: how many are caught
    python -m qecore resume RUN_ID
    python -m qecore dashboard            # http://127.0.0.1:8090
    python -m qecore monitor tick         # run what is due, raise alerts (from cron or CI)
    python -m qecore monitor watch        # the same, every minute, until stopped
    python -m qecore monitor trends PIPELINE

The event store is ``.qe-platform/qe.db`` in the current folder, or the path in ``QE_DB``.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from qecore.orchestrator import Orchestrator
from qecore.store import Store


def _store(args: argparse.Namespace) -> Store:
    return Store(args.db or os.getenv("QE_DB") or ".qe-platform/qe.db")


def _print_run(store: Store, run_id: str) -> None:
    run = store.run(run_id)
    if run is None:
        print(f"no run {run_id}")
        return
    verdict = f"  verdict {run['verdict']}" if run["verdict"] else ""
    print(f"\n{run['pipeline']}  {run['id']}  [{run['status']}]{verdict}  pack={run['pack']}")
    gates = {a["stage"]: a for a in store.approvals(run_id=run_id)}
    tasks = store.tasks(run_id)
    last_attempt = {t["stage"]: t["attempt"] for t in tasks}  # tasks are in start order
    for task in tasks:
        took = f"{task['duration_ms']:>6} ms" if task["duration_ms"] is not None else "   ..."
        print(f"  {task['status']:<11} {task['stage']:<20} {took}  {task['summary'] or ''}"[:160])
        gate = gates.get(task["stage"])
        if gate and task["attempt"] == last_attempt[task["stage"]]:
            who = f" by {gate['decided_by']}" if gate["decided_by"] else ""
            print(
                f"  {'':<11} └ approval: {gate['status']}{who}  {gate['note'] or gate['prompt']}"[
                    :160
                ]
            )
    if run["status"] == "waiting_approval":
        gate = next(a for a in store.approvals(run_id=run_id) if a["status"] == "pending")
        stage, roles = gate["stage"], gate.get("roles")
        if roles is None:
            print(
                "\n  waiting for a person. To continue:\n"
                f'    python -m qecore approve {run_id} {stage} --by "Your Name"'
            )
        else:
            rnd = int(gate.get("round") or 1)
            done = {r["role"] for r in store.reviews(run_id, stage) if r["round"] == rnd}
            print(f"\n  waiting for review at {stage}. To continue, each of these confirms:")
            for role in roles:
                if role not in done:
                    print(
                        f"    python -m qecore approve {run_id} {stage} --role {role}"
                        ' --by "Your Name"'
                    )
    elif run["summary"]:
        print(f"\n  {run['summary']}")


def _stage_names(store: Store, run_id: str) -> list[str] | None:
    from qecore.pipeline import load_pipeline

    try:
        return [s.name for s in load_pipeline(store.run(run_id)["pipeline_path"]).stages]
    except Exception:  # noqa: BLE001 - the file may have moved; fall back to the tasks
        return None


def _monitor(args: argparse.Namespace, store: Store, orch: Orchestrator) -> int:
    from qecore import monitor
    from qecore.guard import SensitiveDataGuard
    from qecore.packs import load_pack

    if args.action == "trends":
        if not args.pipeline:
            print("monitor trends needs a pipeline name, e.g. claimstream-qe")
            return 1
        data = monitor.trends(store, args.pipeline)
        for p in data["points"]:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(p["started"]))
            risk = p["metrics"].get("release_risk_score")
            risk_text = f"risk {risk:>3.0f}" if risk is not None else "risk   -"
            gates = ", ".join(p["failing_gates"]) or "-"
            print(
                f"{when}  {p['run']}  {p['verdict'] or p['status']:<15} {risk_text}  fails: {gates}"
            )
        if not data["points"]:
            print(f"no finished runs of {args.pipeline}")
        return 0

    config = monitor.load(args.config or monitor.default_path())
    guard = SensitiveDataGuard(load_pack(config.pack).sensitive_patterns)
    while True:
        result = monitor.tick(store, config, orch.run, guard)
        stamp = time.strftime("%H:%M:%S")
        for s in result["started"]:
            print(f"{stamp}  {s['schedule']}: started {s['run']}")
        if result["alerts"] or args.action == "tick":
            print(f"{stamp}  {result['alerts']} new alerts")
        if args.action == "tick":
            return 0
        time.sleep(max(10, args.interval))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m qecore", description="QE platform orchestrator"
    )
    parser.add_argument("--db", help="event store path (default .qe-platform/qe.db or $QE_DB)")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="start a pipeline and run until a gate or the end")
    run.add_argument("pipeline", type=Path)
    status = sub.add_parser("status", help="show a run, or the latest runs")
    status.add_argument("run_id", nargs="?")
    for name in ("approve", "reject", "send-back"):
        p = sub.add_parser(name, help=f"{name} at an approval or review gate")
        p.add_argument("run_id")
        p.add_argument("stage")
        p.add_argument("--by", required=True, help="your name, recorded in the audit trail")
        p.add_argument("--note", default="", required=name == "send-back")
        p.add_argument("--role", help="the role you decide as, at a review gate")
    book = sub.add_parser("ledger", help="each stage's work, usage, review and handoff")
    book.add_argument("run_id")
    bench = sub.add_parser("benchmark", help="score the platform on planted problems")
    bench.add_argument(
        "--update-baseline",
        action="store_true",
        help="write today's scores to benchmark/baseline.json",
    )
    bench.add_argument("--json", type=Path, help="also write the full result here")
    bench.add_argument("--keep", type=Path, help="build the workspace here and keep it")
    resume = sub.add_parser("resume", help="continue a run (after an approval or a restart)")
    resume.add_argument("run_id")
    kill = sub.add_parser("kill", help="stop every red team engagement now (the kill switch)")
    kill.add_argument("--by", default="", help="your name, written into the kill switch file")
    kill.add_argument("--clear", action="store_true", help="re-arm: remove the kill switch")
    mon = sub.add_parser("monitor", help="scheduled runs, alerts and trends")
    mon.add_argument("action", choices=["tick", "watch", "trends"])
    mon.add_argument("pipeline", nargs="?", help="for trends: the pipeline name")
    mon.add_argument("--config", type=Path, help="monitor file (default pipelines/monitor.yaml)")
    mon.add_argument("--interval", type=int, default=60, help="watch: seconds between ticks")
    dash = sub.add_parser("dashboard", help="serve the dashboard")
    dash.add_argument("--host", default="127.0.0.1")
    dash.add_argument("--port", type=int, default=8090)
    dash.add_argument("--pipelines", type=Path, default=Path("pipelines"))
    args = parser.parse_args(argv)

    if args.command == "kill":
        from qecore.redteam import DEFAULT_KILL, pull_kill_switch, repo_root

        path = repo_root(Path.cwd()) / DEFAULT_KILL
        if args.clear:
            path.unlink(missing_ok=True)
            print(f"kill switch cleared: {path}")
        else:
            pull_kill_switch(path, args.by or os.getenv("USER", "cli"))
            print(f"kill switch pulled: {path}. Red team attempts stop before the next request.")
        return 0

    if args.command == "benchmark":
        from qecore import benchmark

        return benchmark.main(args.update_baseline, args.json, args.keep)

    store = _store(args)
    orch = Orchestrator(store)
    if args.command == "run":
        run_id = orch.run(args.pipeline)
        _print_run(store, run_id)
        return 0 if store.run(run_id)["status"] in ("passed", "waiting_approval") else 1
    if args.command == "status":
        if args.run_id:
            _print_run(store, args.run_id)
        else:
            for r in store.runs(20):
                print(
                    f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(r['started_at']))}  "
                    f"{r['id']}  "
                    f"{r['status']:<17} {r['verdict'] or '':<15} {r['pipeline']}"
                )
        return 0
    if args.command in ("approve", "reject", "send-back"):
        try:
            decided = orch.decide(
                args.run_id,
                args.stage,
                approve=args.command == "approve",
                by=f"{args.by.strip()} (cli, unverified)" if args.by.strip() else "",
                note=args.note,
                role=args.role,
                send_back=args.command == "send-back",
            )
        except ValueError as exc:
            print(f"not recorded: {exc}")
            return 1
        if not decided:
            print(f"{args.stage} is not waiting for that decision in {args.run_id}")
            return 1
        if args.command != "reject":
            orch.advance(args.run_id)
        _print_run(store, args.run_id)
        return 0
    if args.command == "ledger":
        from qecore import ledger

        if store.run(args.run_id) is None:
            print(f"no run {args.run_id}")
            return 1
        print(ledger.text(ledger.ledger(store, args.run_id, _stage_names(store, args.run_id))))
        return 0
    if args.command == "resume":
        orch.advance(args.run_id)
        _print_run(store, args.run_id)
        return 0
    if args.command == "monitor":
        return _monitor(args, store, orch)
    if args.command == "dashboard":
        try:
            import uvicorn
        except ImportError:
            print('The dashboard needs the platform extra: pip install -e ".[platform]"')
            return 1
        from qecore.auth import AuthConfig
        from qecore.dashboard import create_app

        auth = AuthConfig.from_env()
        if args.host not in ("127.0.0.1", "localhost", "::1") and auth.mode == "none":
            print("Refusing to serve beyond this machine without sign-in. Put the dashboard")
            print("behind your login proxy and set QE_AUTH=proxy (see docs/platform/README.md).")
            return 1

        print(
            f"QE platform dashboard on http://{args.host}:{args.port}  (event store {store.path})"
        )
        uvicorn.run(
            create_app(store, args.pipelines.resolve(), orch, auth=auth),
            host=args.host,
            port=args.port,
            log_level="warning",
        )
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
