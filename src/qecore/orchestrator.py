"""The orchestrator: runs a pipeline's agents in order, stops at approval gates, and resumes.

It is durable because it keeps no state of its own: every decision is read back from the event
store. ``advance`` walks the stages from the top each time and skips what is already done, so the
same call starts a run, continues it after an approval, and recovers it after a crash (a task
that was still "running" when the process died is marked interrupted and run again). A run can
wait at a gate for days.
"""

from __future__ import annotations

import contextlib
import os
import socket
import threading
import traceback
from collections import Counter
from pathlib import Path
from typing import Any

from qecore.agents import AgentContext, AgentResult, get_agent
from qecore.guard import SensitiveDataGuard
from qecore.model import ApprovalStatus, RunStatus, TaskStatus, record_key, record_kind
from qecore.notify import notify
from qecore.packs import Pack, load_pack
from qecore.pipeline import Pipeline, Stage, load_pipeline
from qecore.store import Store
from qecore.tracing import Exporter, LangfuseExporter, Tracer

TERMINAL = {RunStatus.PASSED, RunStatus.FAILED, RunStatus.REJECTED}
WORKER = f"{socket.gethostname()}:{os.getpid()}"


def worker_alive(worker: str | None) -> bool:
    """Whether the process that started a task still exists. Another host's is assumed alive."""
    host, _, pid = (worker or "").rpartition(":")
    if not pid.isdigit():
        return False  # no owner recorded
    if host != socket.gethostname():
        return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Orchestrator:
    def __init__(
        self, store: Store, exporter: Exporter | None = None, *, use_langfuse_env: bool = True
    ) -> None:
        self.store = store
        self.exporter = (
            exporter
            if exporter is not None
            else (LangfuseExporter.from_env() if use_langfuse_env else None)
        )
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def _lock(self, run_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(run_id, threading.Lock())

    # --- public API -----------------------------------------------------------------------------

    def start(self, pipeline_path: str | Path) -> str:
        pipeline = load_pipeline(pipeline_path)
        run_id = self.store.create_run(pipeline.name, str(pipeline.path), pipeline.pack)
        self.store.event(
            run_id,
            "run.started",
            pipeline=pipeline.name,
            pack=pipeline.pack,
            stages=len(pipeline.stages),
        )
        self._notify(run_id, pipeline)
        return run_id

    def run(self, pipeline_path: str | Path) -> str:
        run_id = self.start(pipeline_path)
        self.advance(run_id)
        return run_id

    def advance(self, run_id: str) -> str:
        """Run every stage that can run now. Returns the run's status afterwards."""
        with self._lock(run_id):
            run = self.store.run(run_id)
            if run is None:
                raise ValueError(f"no run {run_id}")
            if run["status"] in TERMINAL:
                return run["status"]
            pipeline = load_pipeline(run["pipeline_path"])
            pack = load_pack(pipeline.pack)
            guard = SensitiveDataGuard(pack.sensitive_patterns)
            tracer = Tracer(self.store, guard, self.exporter)
            try:
                status = self._advance(run, pipeline, pack, guard, tracer)
            finally:
                tracer.flush()
            if status != RunStatus.RUNNING:  # stopped at a gate, or finished
                self._notify(run_id, pipeline, guard)
            return status

    def _notify(
        self, run_id: str, pipeline: Pipeline, guard: SensitiveDataGuard | None = None
    ) -> None:
        if not pipeline.notify:
            return
        guard = guard or SensitiveDataGuard(load_pack(pipeline.pack).sensitive_patterns)
        notify(self.store, run_id, pipeline.notify, guard)

    def recover(self, run_id: str | None = None) -> list[str]:
        """Mark tasks whose process has died as interrupted. Returns the runs they belonged to."""
        runs = []
        for task in self.store.running_tasks(run_id):
            if worker_alive(task["worker"]):
                continue
            self.store.finish_task(
                task["id"], TaskStatus.INTERRUPTED, error="the process stopped during the task"
            )
            self.store.event(
                task["run_id"], "task.interrupted", stage=task["stage"], attempt=task["attempt"]
            )
            runs.append(task["run_id"])
        return runs

    def decide(self, run_id: str, stage: str, *, approve: bool, by: str, note: str = "") -> bool:
        """Record a person's decision at a gate. Returns False if the gate was not pending."""
        if not by.strip():
            raise ValueError("a decision needs the name of the person who made it")
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        if not self.store.decide(run_id, stage, status, by.strip(), note):
            return False
        self.store.event(
            run_id, "approval.decided", stage=stage, decision=status.value, by=by.strip(), note=note
        )
        if not approve:
            self.store.set_run(
                run_id, RunStatus.REJECTED, summary=f"rejected at {stage} by {by.strip()}"
            )
            self.store.event(run_id, "run.finished", status=RunStatus.REJECTED.value)
            run = self.store.run(run_id)
            with contextlib.suppress(Exception):  # the pipeline file may have moved since
                self._notify(run_id, load_pipeline(run["pipeline_path"]))
        else:
            self.store.set_run(
                run_id, RunStatus.RUNNING, summary=f"approved at {stage}, continuing"
            )
        return True

    # --- internals ------------------------------------------------------------------------------

    def _advance(
        self,
        run: dict[str, Any],
        pipeline: Pipeline,
        pack: Pack,
        guard: SensitiveDataGuard,
        tracer: Tracer,
    ) -> str:
        run_id = run["id"]
        running = self.store.running_tasks(run_id)
        if any(worker_alive(t["worker"]) for t in running):
            return RunStatus.RUNNING  # another process is working on this run right now
        self.recover(run_id)

        outputs: dict[str, dict[str, Any]] = {}
        statuses: dict[str, str] = {}
        for stage in pipeline.stages:
            last = self.store.last_task(run_id, stage.name)
            done = last is not None and (
                last["status"] == TaskStatus.PASSED
                or (
                    last["status"] == TaskStatus.FAILED
                    and (stage.continue_on_failure or last["attempt"] > stage.retries)
                )
            )
            if not done:
                last = self._execute(
                    run, pipeline, stage, pack, guard, tracer, outputs, statuses, last
                )
            outputs[stage.name], statuses[stage.name] = last["output"] or {}, last["status"]
            if stage.agent == "release_readiness" and last["output"].get("verdict"):
                self.store.set_run(run_id, RunStatus.RUNNING, verdict=last["output"]["verdict"])

            if last["status"] == TaskStatus.FAILED and not stage.continue_on_failure:
                return self._finish(
                    run_id, RunStatus.FAILED, f"{stage.name} failed: {last['summary']}"
                )
            needs_review = stage.approval is not None and (
                stage.approval.when is None
                or (last["output"] or {}).get("metrics", {}).get(stage.approval.when, 0) > 0
            )
            if needs_review and last["status"] == TaskStatus.PASSED:
                gate = self.store.approval(run_id, stage.name)
                if gate is None:
                    self.store.request_approval(run_id, stage.name, stage.approval.prompt)
                    self.store.event(
                        run_id, "approval.requested", stage=stage.name, prompt=stage.approval.prompt
                    )
                    gate = self.store.approval(run_id, stage.name)
                if gate["status"] == ApprovalStatus.PENDING:
                    self.store.set_run(
                        run_id,
                        RunStatus.WAITING_APPROVAL,
                        summary=f"waiting for approval: {stage.name}",
                    )
                    return RunStatus.WAITING_APPROVAL
                if gate["status"] == ApprovalStatus.REJECTED:
                    return RunStatus.REJECTED

        failed = [name for name, s in statuses.items() if s == TaskStatus.FAILED]
        summary = f"failed (continued): {', '.join(failed)}" if failed else "all stages passed"
        return self._finish(run_id, RunStatus.PASSED, summary)

    def _execute(
        self,
        run: dict[str, Any],
        pipeline: Pipeline,
        stage: Stage,
        pack: Pack,
        guard: SensitiveDataGuard,
        tracer: Tracer,
        outputs: dict[str, dict[str, Any]],
        statuses: dict[str, str],
        last: dict[str, Any] | None,
    ) -> dict[str, Any]:
        run_id, agent = run["id"], get_agent(stage.agent)
        first = 1 if last is None or last["status"] == TaskStatus.PASSED else last["attempt"] + 1
        # An interrupted task always gets one more attempt: the process died, not the agent.
        final = max(stage.retries + 1, first)
        for attempt in range(first, final + 1):
            self.store.event(
                run_id, "stage.started", stage=stage.name, agent=stage.agent, attempt=attempt
            )
            task_id = self.store.start_task(
                run_id, stage.name, stage.agent, attempt, run["trace_id"], WORKER
            )
            ctx = AgentContext(
                run_id=run_id,
                stage=stage.name,
                params=stage.params,
                workdir=pipeline.workdir,
                run_started=run["started_at"],
                outputs=dict(outputs),
                statuses=dict(statuses),
                pack=pack,
                guard=guard,
                log=lambda message, s=stage.name: self.store.event(
                    run_id, "stage.log", stage=s, message=guard.mask(message)
                ),
                records=lambda kind, s=stage.name: [
                    r for r in self.store.records(run_id, kind) if r["_stage"] != s
                ],
                history=lambda kind: self.store.history(
                    pipeline.name, kind, run["started_at"], int(stage.params.get("history", 20))
                ),
                past_runs=lambda: self.store.recent_runs(
                    pipeline.name, run["started_at"], int(stage.params.get("history", 20))
                ),
                approvals=lambda: self.store.approvals(run_id=run_id),
                event=lambda kind, s=stage.name, **data: self.store.event(
                    run_id, kind, stage=s, **guard.mask(data)
                ),
            )
            error = ""
            with tracer.span(
                run_id, run["trace_id"], stage.name, agent=stage.agent, attempt=attempt
            ) as attrs:
                try:
                    result = agent(ctx)
                except Exception as exc:  # noqa: BLE001 - an agent crash is a failed task, not a crashed platform
                    error = guard.mask("".join(traceback.format_exception_only(exc)).strip())
                    result = AgentResult(passed=False, summary=f"agent error: {error}")
                attrs.update(
                    passed=result.passed,
                    summary=result.summary,
                    metrics=result.metrics,
                    tokens=result.tokens,
                    records=dict(Counter(record_kind(r) for r in result.records)),
                )
            status = TaskStatus.PASSED if result.passed else TaskStatus.FAILED
            self.store.replace_records(
                run_id,
                stage.name,
                task_id,
                [
                    (record_kind(r), record_key(r), guard.mask(r.model_dump()))
                    for r in result.records
                ],
            )
            self.store.finish_task(
                task_id,
                status,
                summary=guard.mask(result.summary),
                output=guard.mask({**result.output, "metrics": result.metrics}),
                error=error,
                tokens=result.tokens,
                cost_usd=result.cost_usd,
            )
            self.store.event(
                run_id,
                f"stage.{status.value}",
                stage=stage.name,
                attempt=attempt,
                summary=guard.mask(result.summary),
            )
            if result.passed:
                break
        task = self.store.last_task(run_id, stage.name)
        assert task is not None
        return task

    def _finish(self, run_id: str, status: RunStatus, summary: str) -> str:
        self.store.set_run(run_id, status, summary=summary)
        self.store.event(run_id, "run.finished", status=status.value, summary=summary)
        return status
