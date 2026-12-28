"""The ledger: each stage's work, who confirmed it, and where it went next.

Built from the store, so it is the same for the dashboard, the CLI and an export:

    Brief -> baseline (confirmed by PO) -> Scribe: 45 cases (confirmed by QA Lead) -> Forge ...

For every stage it shows the agent, status, attempts and send-backs, the records it produced,
what it used (tokens in and out, cost, tool calls and failures), its progress, its review
(roles, who decided, who is still needed, and since when), and the stage it handed work to.
"""

from __future__ import annotations

import time
from collections import Counter
from typing import Any

from qecore.store import Store


def _usage(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Every attempt counts: a stage sent back twice used three attempts' tokens."""
    total: dict[str, Any] = {
        "tokens_in": 0,
        "tokens_out": 0,
        "tokens": 0,
        "cost_usd": 0.0,
        "tool_failures": 0,
    }
    calls: Counter[str] = Counter()
    for task in tasks:
        u = task.get("usage") or {}
        for key in ("tokens_in", "tokens_out", "tool_failures"):
            total[key] += int(u.get(key, 0) or 0)
        total["tokens"] += int(u.get("tokens") or task.get("tokens") or 0)
        total["cost_usd"] += float(u.get("cost_usd") or task.get("cost_usd") or 0)
        calls.update({k: int(v) for k, v in (u.get("tool_calls") or {}).items()})
    total["cost_usd"] = round(total["cost_usd"], 6)
    total["tool_calls"] = dict(calls)
    total["tool_calls_total"] = sum(calls.values())
    total["duration_ms"] = sum(int(t.get("duration_ms") or 0) for t in tasks)
    return total


def _progress(task: dict[str, Any] | None, live: dict[str, Any] | None) -> dict[str, Any]:
    """Counted in work items, never from time. A finished stage that counted nothing is 100%."""
    if task is None:
        return {"percent": 0, "done": 0, "planned": 0}
    if task["status"] == "running":
        if live and live.get("planned"):
            done, planned = int(live["done"]), int(live["planned"])
            return {
                "percent": round(100 * min(done, planned) / planned),
                "done": done,
                "planned": planned,
            }
        return {"percent": None, "done": 0, "planned": 0}
    u = task.get("usage") or {}
    planned, done = int(u.get("work_planned") or 0), int(u.get("work_done") or 0)
    if planned:
        return {
            "percent": round(100 * min(done, planned) / planned),
            "done": done,
            "planned": planned,
        }
    return {
        "percent": 100 if task["status"] in ("passed", "failed") else 0,
        "done": done,
        "planned": planned,
    }


def ledger(store: Store, run_id: str, stage_names: list[str] | None = None) -> dict[str, Any]:
    run = store.run(run_id)
    if run is None:
        raise ValueError(f"no run {run_id}")
    tasks = store.tasks(run_id)
    events = store.events(run_id)
    by_stage: dict[str, list[dict[str, Any]]] = {}
    for t in tasks:
        by_stage.setdefault(t["stage"], []).append(t)
    names = stage_names or list(dict.fromkeys(t["stage"] for t in tasks))
    counts = store.record_counts(run_id)
    approvals = {a["stage"]: a for a in store.approvals(run_id=run_id)}
    reviews = store.reviews(run_id)
    live: dict[str, dict[str, Any]] = {}
    handoffs: dict[str, dict[str, Any]] = {}
    sent_back: Counter[str] = Counter()
    for e in events:
        stage = e["data"].get("stage", "")
        if e["kind"] == "stage.progress":
            live[stage] = e["data"]
        elif e["kind"] == "handoff.sent":
            handoffs[stage] = {**e["data"], "at": e["ts"]}
        elif e["kind"] == "stage.sent_back":
            sent_back[stage] += 1

    now = time.time()
    entries = []
    for i, name in enumerate(names):
        attempts = by_stage.get(name, [])
        last = attempts[-1] if attempts else None
        gate = approvals.get(name)
        review = None
        if gate is not None:
            rnd = int(gate.get("round") or 1)
            decided = {
                r["role"]: {
                    "decision": r["decision"],
                    "by": r["decided_by"],
                    "note": r["note"],
                    "at": r["decided_at"],
                }
                for r in reviews
                if r["stage"] == name and r["round"] == rnd
            }
            roles = gate.get("roles")
            waiting = (
                [r for r in roles if r not in decided]
                if roles is not None and gate["status"] == "pending"
                else []
            )
            review = {
                "status": gate["status"],
                "prompt": gate["prompt"],
                "roles": roles,
                "decisions": decided,
                "waiting_for": waiting,
                "round": rnd,
                "decided_by": gate["decided_by"],
                "waiting_hours": round((now - gate["requested_at"]) / 3600, 1)
                if gate["status"] == "pending"
                else 0,
            }
        entries.append(
            {
                "stage": name,
                "agent": last["agent"] if last else "",
                "status": last["status"] if last else "not started",
                "attempts": len(attempts),
                "sent_back": sent_back[name],
                "records": counts.get(name, {}),
                "usage": _usage(attempts),
                "progress": _progress(last, live.get(name)),
                "review": review,
                "to": names[i + 1] if i + 1 < len(names) else "",
                "handed_off": name in handoffs,
                "handoff": handoffs.get(name),
            }
        )
    totals = _usage(tasks)
    planned = sum(1 for _ in names)
    finished = sum(1 for e in entries if e["handed_off"])
    return {
        "run_id": run_id,
        "pipeline": run["pipeline"],
        "stages": entries,
        "totals": {
            **totals,
            "stages": planned,
            "stages_handed_off": finished,
            "progress": round(100 * finished / planned) if planned else 0,
        },
        "waiting": [
            {
                "stage": e["stage"],
                "roles": e["review"]["waiting_for"] or ["anyone"],
                "hours": e["review"]["waiting_hours"],
            }
            for e in entries
            if e["review"] and e["review"]["status"] == "pending"
        ],
    }


def text(book: dict[str, Any]) -> str:
    """The ledger as plain lines, for the CLI."""
    lines = [
        f"{book['pipeline']}  {book['run_id']}  "
        f"{book['totals']['stages_handed_off']}/{book['totals']['stages']} stages handed off,"
        f" {book['totals']['tokens']} tokens, ${book['totals']['cost_usd']:.4f},"
        f" {book['totals']['tool_calls_total']} tool calls"
    ]
    for e in book["stages"]:
        recs = ", ".join(f"{n} {k}" for k, n in e["records"].items()) or "no records"
        pct = e["progress"]["percent"]
        line = f"  {e['stage']:<20} {e['status']:<12} {'' if pct is None else f'{pct}%':>5}  {recs}"
        if e["sent_back"]:
            line += f"  (sent back {e['sent_back']}x)"
        r = e["review"]
        if r:
            if r["status"] == "pending":
                line += f"  waiting for {', '.join(r['waiting_for'] or ['a decision'])}"
            else:
                line += f"  {r['status']} by {r['decided_by']}"
        if e["handed_off"] and e["to"]:
            line += f"  -> {e['to']}"
        lines.append(line)
    return "\n".join(lines)
