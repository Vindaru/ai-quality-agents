"""The event store: the single source of truth for every run, task, approval and span.

SQLite by default, so the platform runs anywhere with no setup. Every write is a short
transaction, so the dashboard can read while a pipeline runs. ``events`` is append-only: it is the
audit trail of who and what did each thing, and when.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,       -- requirement, test_case, test_result, defect
    key TEXT NOT NULL,        -- its id, test id or fingerprint
    data TEXT NOT NULL,
    PRIMARY KEY (run_id, stage, kind, key)
);
CREATE INDEX IF NOT EXISTS records_kind ON records (run_id, kind);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    pipeline TEXT NOT NULL,
    pipeline_path TEXT NOT NULL,
    pack TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    verdict TEXT,
    summary TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    stage TEXT NOT NULL,
    agent TEXT NOT NULL,
    status TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    duration_ms INTEGER,
    summary TEXT,
    output TEXT,
    error TEXT,
    trace_id TEXT,
    tokens INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0,
    worker TEXT  -- host:pid of the process running it, to tell a live task from an orphan
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    stage TEXT NOT NULL,
    prompt TEXT,
    status TEXT NOT NULL,
    requested_at REAL NOT NULL,
    decided_at REAL,
    decided_by TEXT,
    note TEXT,
    UNIQUE (run_id, stage)
);
-- One person's decision in one role at a review gate. A gate needs every role it names;
-- a send-back starts a new round, and earlier rounds stay as history.
CREATE TABLE IF NOT EXISTS reviews (
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    round INTEGER NOT NULL,
    role TEXT NOT NULL,
    decision TEXT NOT NULL,   -- approved, rejected, sent_back
    decided_by TEXT NOT NULL,
    note TEXT,
    decided_at REAL NOT NULL,
    PRIMARY KEY (run_id, stage, round, role)
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS spans (
    id TEXT PRIMARY KEY,
    trace_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    name TEXT NOT NULL,
    started_at REAL NOT NULL,
    duration_ms INTEGER,
    status TEXT,
    attributes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS schedules (
    name TEXT PRIMARY KEY,
    last_slot REAL NOT NULL,  -- the latest time slot claimed (or armed) for this schedule
    run_id TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tasks_run ON tasks(run_id);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id);
CREATE INDEX IF NOT EXISTS spans_run ON spans(run_id);
"""


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in ("output", "attributes", "data", "usage", "roles"):
        if isinstance(out.get(key), str):
            out[key] = json.loads(out[key])
    return out


# Columns added after the first release of the schema: (table, column, type).
ADDED_COLUMNS = [
    ("tasks", "worker", "TEXT"),
    ("tasks", "usage", "TEXT"),  # AgentResult.usage(): tokens in and out, tool calls, progress
    ("approvals", "roles", "TEXT"),  # the roles a review gate needs, as JSON; NULL: anyone
    ("approvals", "round", "INTEGER DEFAULT 1"),
]


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as db:
            db.executescript(SCHEMA)
            for table, column, kind in ADDED_COLUMNS:  # stores created by an earlier version
                have = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                if column not in have:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    @contextmanager
    def _conn(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def _write(self, sql: str, params: tuple[Any, ...]) -> None:
        with self._lock, self._conn() as db:
            db.execute(sql, params)

    def _one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        with self._conn() as db:
            return _row(db.execute(sql, params).fetchone())

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self._conn() as db:
            return [_row(r) for r in db.execute(sql, params).fetchall()]  # type: ignore[misc]

    # --- events (append-only audit trail) -----------------------------------------------------

    def event(self, run_id: str, kind: str, **data: Any) -> None:
        self._write(
            "INSERT INTO events (run_id, ts, kind, data) VALUES (?, ?, ?, ?)",
            (run_id, time.time(), kind, json.dumps(data, default=str)),
        )

    def events(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM events WHERE run_id = ? ORDER BY seq", (run_id,))

    # --- runs -----------------------------------------------------------------------------------

    def create_run(self, pipeline: str, pipeline_path: str, pack: str) -> str:
        run_id = new_id("run")
        self._write(
            "INSERT INTO runs (id, pipeline, pipeline_path, pack, trace_id, status, started_at)"
            " VALUES (?, ?, ?, ?, ?, 'running', ?)",
            (run_id, pipeline, pipeline_path, pack, uuid.uuid4().hex, time.time()),
        )
        return run_id

    def set_run(
        self, run_id: str, status: str, *, verdict: str | None = None, summary: str | None = None
    ) -> None:
        done = status in ("passed", "failed", "rejected")
        self._write(
            "UPDATE runs SET status = ?, verdict = COALESCE(?, verdict),"
            " summary = COALESCE(?, summary),"
            " finished_at = CASE WHEN ? THEN ? ELSE NULL END WHERE id = ?",
            (status, verdict, summary, done, time.time(), run_id),
        )

    def run(self, run_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM runs WHERE id = ?", (run_id,))

    def runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))

    # --- tasks ----------------------------------------------------------------------------------

    def start_task(
        self, run_id: str, stage: str, agent: str, attempt: int, trace_id: str, worker: str = ""
    ) -> str:
        task_id = new_id("task")
        self._write(
            "INSERT INTO tasks"
            " (id, run_id, stage, agent, status, attempt, started_at, trace_id, worker)"
            " VALUES (?, ?, ?, ?, 'running', ?, ?, ?, ?)",
            (task_id, run_id, stage, agent, attempt, time.time(), trace_id, worker),
        )
        return task_id

    def finish_task(
        self,
        task_id: str,
        status: str,
        *,
        summary: str = "",
        output: dict[str, Any] | None = None,
        error: str = "",
        tokens: int = 0,
        cost_usd: float = 0.0,
        usage: dict[str, Any] | None = None,
    ) -> None:
        now = time.time()
        self._write(
            "UPDATE tasks SET status = ?, finished_at = ?,"
            " duration_ms = CAST((? - started_at) * 1000 AS INTEGER),"
            " summary = ?, output = ?, error = ?, tokens = ?, cost_usd = ?, usage = ?"
            " WHERE id = ?",
            (
                status,
                now,
                now,
                summary,
                json.dumps(output or {}, default=str),
                error,
                tokens,
                cost_usd,
                json.dumps(usage) if usage is not None else None,
                task_id,
            ),
        )

    def tasks(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM tasks WHERE run_id = ? ORDER BY started_at", (run_id,))

    def running_tasks(self, run_id: str | None = None) -> list[dict[str, Any]]:
        if run_id is None:
            return self._all("SELECT * FROM tasks WHERE status = 'running'")
        return self._all("SELECT * FROM tasks WHERE run_id = ? AND status = 'running'", (run_id,))

    def last_task(self, run_id: str, stage: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM tasks WHERE run_id = ? AND stage = ? ORDER BY attempt DESC LIMIT 1",
            (run_id, stage),
        )

    def agent_stats(self) -> list[dict[str, Any]]:
        return self._all(
            "SELECT agent, COUNT(*) AS tasks, SUM(status = 'passed') AS passed,"
            " SUM(status = 'failed') AS failed,"
            " SUM(status = 'running') AS running, CAST(AVG(duration_ms) AS INTEGER) AS avg_ms,"
            " SUM(tokens) AS tokens, ROUND(SUM(cost_usd), 4) AS cost_usd,"
            " MAX(started_at) AS last_seen"
            " FROM tasks GROUP BY agent ORDER BY last_seen DESC"
        )

    # --- approvals ------------------------------------------------------------------------------

    def request_approval(
        self, run_id: str, stage: str, prompt: str, roles: list[str] | None = None, round: int = 1
    ) -> str:
        approval_id = new_id("appr")
        self._write(
            "INSERT OR IGNORE INTO approvals"
            " (id, run_id, stage, prompt, status, requested_at, roles, round)"
            " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
            (
                approval_id,
                run_id,
                stage,
                prompt,
                time.time(),
                json.dumps(roles) if roles is not None else None,
                round,
            ),
        )
        return approval_id

    def add_review(
        self, run_id: str, stage: str, round: int, role: str, decision: str, by: str, note: str
    ) -> bool:
        """Record one role's decision once; a second decision for the role is refused."""
        with self._lock, self._conn() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO reviews"
                " (run_id, stage, round, role, decision, decided_by, note, decided_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, stage, round, role, decision, by, note, time.time()),
            )
            return cur.rowcount == 1

    def reviews(self, run_id: str, stage: str | None = None) -> list[dict[str, Any]]:
        if stage is None:
            return self._all(
                "SELECT * FROM reviews WHERE run_id = ? ORDER BY decided_at", (run_id,)
            )
        return self._all(
            "SELECT * FROM reviews WHERE run_id = ? AND stage = ? ORDER BY decided_at",
            (run_id, stage),
        )

    def send_back(self, run_id: str, stage: str) -> bool:
        """Reopen a stage a reviewer sent back: its gate is cleared (the reviews stay) and its
        last task is marked sent_back, so the next advance runs it again."""
        with self._lock, self._conn() as db:
            cur = db.execute(
                "DELETE FROM approvals WHERE run_id = ? AND stage = ? AND status = 'pending'",
                (run_id, stage),
            )
            if cur.rowcount != 1:
                return False
            db.execute(
                "UPDATE tasks SET status = 'sent_back' WHERE id = (SELECT id FROM tasks"
                " WHERE run_id = ? AND stage = ? ORDER BY attempt DESC LIMIT 1)",
                (run_id, stage),
            )
            return True

    def approval(self, run_id: str, stage: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM approvals WHERE run_id = ? AND stage = ?", (run_id, stage))

    def decide(self, run_id: str, stage: str, status: str, by: str, note: str) -> bool:
        """Record a decision once; a second decision on the same gate is refused (returns False)."""
        with self._lock, self._conn() as db:
            cur = db.execute(
                "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, note = ?"
                " WHERE run_id = ? AND stage = ? AND status = 'pending'",
                (status, time.time(), by, note, run_id, stage),
            )
            return cur.rowcount == 1

    def approvals(
        self, run_id: str | None = None, status: str | None = None
    ) -> list[dict[str, Any]]:
        sql, params = (
            "SELECT a.*, r.pipeline FROM approvals a JOIN runs r ON r.id = a.run_id WHERE 1=1",
            [],
        )
        if run_id:
            sql, params = sql + " AND a.run_id = ?", [*params, run_id]
        if status:
            sql, params = sql + " AND a.status = ?", [*params, status]
        return self._all(sql + " ORDER BY a.requested_at", tuple(params))

    # --- monitor --------------------------------------------------------------------------------

    def schedule_state(self, name: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM schedules WHERE name = ?", (name,))

    def arm_schedule(self, name: str, slot: float) -> None:
        self._write("INSERT OR IGNORE INTO schedules (name, last_slot) VALUES (?, ?)", (name, slot))

    def claim_slot(self, name: str, slot: float) -> bool:
        """Take a time slot for a schedule, atomically: only one monitor gets each slot."""
        with self._lock, self._conn() as db:
            cur = db.execute(
                "UPDATE schedules SET last_slot = ? WHERE name = ? AND last_slot < ?",
                (slot, name, slot),
            )
            return cur.rowcount == 1

    def set_schedule_run(self, name: str, run_id: str) -> None:
        self._write("UPDATE schedules SET run_id = ? WHERE name = ?", (run_id, name))

    def monitor_since(self) -> float:
        """When the monitor first ran here; runs that ended before it are history, not news."""
        self._write(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('monitor_since', ?)",
            (str(time.time()),),
        )
        row = self._one("SELECT value FROM meta WHERE key = 'monitor_since'")
        return float(row["value"]) if row else time.time()

    def unchecked_runs(self, since: float) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM runs WHERE status IN ('passed', 'failed', 'rejected')"
            " AND finished_at >= ? AND id NOT IN"
            " (SELECT run_id FROM events WHERE kind = 'monitor.checked') ORDER BY started_at",
            (since,),
        )

    def alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT e.run_id, e.ts, e.data, r.pipeline FROM events e JOIN runs r ON r.id = e.run_id"
            " WHERE e.kind = 'alert.raised' ORDER BY e.seq DESC LIMIT ?",
            (limit,),
        )
        return [
            {**r["data"], "run_id": r["run_id"], "ts": r["ts"], "pipeline": r["pipeline"]}
            for r in rows
        ]

    # --- spans ----------------------------------------------------------------------------------

    def replace_records(
        self, run_id: str, stage: str, task_id: str, rows: list[tuple[str, str, dict[str, Any]]]
    ) -> None:
        """Store a stage's records, replacing what an earlier attempt of the stage stored."""
        with self._lock, self._conn() as db:
            db.execute("DELETE FROM records WHERE run_id = ? AND stage = ?", (run_id, stage))
            db.executemany(
                "INSERT OR REPLACE INTO records (run_id, stage, task_id, kind, key, data)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(run_id, stage, task_id, kind, key, json.dumps(data)) for kind, key, data in rows],
            )

    def records(
        self, run_id: str, kind: str | None = None, stage: str | None = None
    ) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM records WHERE run_id = ?", [run_id]
        if kind:
            sql, args = sql + " AND kind = ?", [*args, kind]
        if stage:
            sql, args = sql + " AND stage = ?", [*args, stage]
        rows = self._all(sql + " ORDER BY rowid", tuple(args))
        return [{**r["data"], "_stage": r["stage"], "_kind": r["kind"]} for r in rows]

    def history(
        self, pipeline: str, kind: str, before: float, runs: int = 20
    ) -> list[dict[str, Any]]:
        """Records of one kind from the last finished runs of a pipeline, newest run first.
        Each carries ``_run``, ``_started`` and ``_verdict``."""
        prior = self._all(
            "SELECT id, started_at, verdict FROM runs WHERE pipeline = ? AND started_at < ?"
            " AND status IN ('passed', 'failed', 'rejected') ORDER BY started_at DESC LIMIT ?",
            (pipeline, before, runs),
        )
        return [
            {**rec, "_run": r["id"], "_started": r["started_at"], "_verdict": r["verdict"]}
            for r in prior
            for rec in self.records(r["id"], kind)
        ]

    def recent_runs(self, pipeline: str, before: float, runs: int = 20) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM runs WHERE pipeline = ? AND started_at < ?"
            " AND status IN ('passed', 'failed', 'rejected') ORDER BY started_at DESC LIMIT ?",
            (pipeline, before, runs),
        )

    def record_counts(self, run_id: str) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for r in self._all(
            "SELECT stage, kind, COUNT(*) AS n FROM records WHERE run_id = ? GROUP BY stage, kind",
            (run_id,),
        ):
            out.setdefault(r["stage"], {})[r["kind"]] = r["n"]
        return out

    def add_span(self, span: dict[str, Any]) -> None:
        self._write(
            "INSERT INTO spans"
            " (id, trace_id, run_id, name, started_at, duration_ms, status, attributes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                span["id"],
                span["trace_id"],
                span["run_id"],
                span["name"],
                span["started_at"],
                span["duration_ms"],
                span["status"],
                json.dumps(span["attributes"], default=str),
            ),
        )

    def spans(self, run_id: str) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM spans WHERE run_id = ? ORDER BY started_at", (run_id,))
