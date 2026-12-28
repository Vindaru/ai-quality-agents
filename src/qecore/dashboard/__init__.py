"""The dashboard: watch every run, agent and approval, and decide at the gates.

It binds to 127.0.0.1 by default. Approvals record the name the person types, which is enough on
one machine; a shared deployment needs single sign-on in front of it before anyone relies on that
name (a Phase 2 item).
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from qecore import ledger, monitor, traceability
from qecore.auth import AuthConfig, Identity
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.pipeline import load_pipeline
from qecore.redteam import DEFAULT_KILL, pull_kill_switch, repo_root
from qecore.store import Store

STATIC = Path(__file__).parent / "static"


class StartRun(BaseModel):
    pipeline: str  # a file name inside the pipelines folder, never a path


class Decision(BaseModel):
    approve: bool = False
    send_back: bool = False  # return the work to its stage, with the note as what to change
    role: str | None = Field(None, max_length=40)  # at a review gate: the role decided as
    by: str = Field("", max_length=80)  # ignored when single sign-on says who it is
    note: str = Field("", max_length=500)


def create_app(
    store: Store,
    pipelines_dir: Path,
    orchestrator: Orchestrator | None = None,
    *,
    background: bool = True,
    auth: AuthConfig | None = None,
) -> FastAPI:
    orch = orchestrator or Orchestrator(store)
    auth = auth or AuthConfig.from_env()
    app = FastAPI(title="QE platform", docs_url="/api/docs")

    @app.middleware("http")
    async def sign_in(request: Request, call_next):
        who = auth.identify({k.lower(): v for k, v in request.headers.items()})
        if who is None:
            return JSONResponse({"detail": "sign in through the company login"}, status_code=401)
        request.state.identity = who
        return await call_next(request)

    @app.get("/api/me")
    def me(request: Request) -> dict[str, object]:
        who: Identity = request.state.identity
        return {
            "user": who.user,
            "groups": sorted(who.groups),
            "verified": who.verified,
            "auth": auth.mode,
        }

    def advance(run_id: str) -> None:
        if background:
            threading.Thread(target=orch.advance, args=(run_id,), daemon=True).start()
        else:
            orch.advance(run_id)

    def pipeline_files() -> dict[str, Path]:
        files = sorted(pipelines_dir.glob("*.y*ml"))
        return {p.name: p for p in files if p.stem != "monitor"}  # the monitor file is not one

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/api/pipelines")
    def pipelines() -> list[dict[str, object]]:
        out = []
        for name, path in pipeline_files().items():
            try:
                p = load_pipeline(path)
                out.append(
                    {
                        "file": name,
                        "name": p.name,
                        "pack": p.pack,
                        "description": p.description,
                        "stages": [
                            {
                                "name": s.name,
                                "agent": s.agent,
                                "approval": bool(s.approval),
                                "approvers": s.approval.approvers if s.approval else [],
                                "review": s.review.model_dump() if s.review else None,
                            }
                            for s in p.stages
                        ],
                    }
                )
            except Exception as exc:  # noqa: BLE001 - show a broken file instead of hiding it
                out.append({"file": name, "error": str(exc)})
        return out

    @app.get("/api/runs")
    def runs() -> list[dict[str, object]]:
        orch.recover()  # a run whose process died shows as interrupted, ready to resume
        return store.runs()

    @app.post("/api/runs", status_code=202)
    def start(body: StartRun) -> dict[str, str]:
        path = pipeline_files().get(body.pipeline)
        if path is None:
            raise HTTPException(404, f"no pipeline {body.pipeline!r}")
        run_id = orch.start(path)
        advance(run_id)
        return {"run_id": run_id}

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, object]:
        record = store.run(run_id)
        if record is None:
            raise HTTPException(404, "no such run")
        stages: list[dict[str, object]] = []
        governance: dict[str, object] = {}
        # The file may have changed since the run started; its tasks still show.
        with contextlib.suppress(Exception):
            pipeline = load_pipeline(record["pipeline_path"])
            governance = {
                "profile": pipeline.governance.profile,
                "team": pipeline.governance.team,
            }
            stages = [
                {
                    "name": s.name,
                    "agent": s.agent,
                    "approval": bool(s.approval),
                    "approvers": s.approval.approvers if s.approval else [],
                    "review": s.review.model_dump() if s.review else None,
                }
                for s in pipeline.stages
            ]
        return {
            "run": record,
            "stages": stages,
            "tasks": store.tasks(run_id),
            "approvals": store.approvals(run_id=run_id),
            "governance": governance,
            "ledger": ledger.ledger(
                store, run_id, [str(s["name"]) for s in stages] if stages else None
            ),
            "events": store.events(run_id)[-300:],
            "spans": store.spans(run_id),
            "compliance": load_pack(record["pack"]).compliance,
            "records": store.record_counts(run_id),
            "traceability": traceability.build(lambda kind: store.records(run_id, kind)),
            # What the person at an open gate is approving: that stage's records.
            "gate_records": next(
                (
                    store.records(run_id, stage=a["stage"])[:1000]
                    for a in store.approvals(run_id=run_id)
                    if a["status"] == "pending"
                ),
                [],
            ),
        }

    @app.get("/api/runs/{run_id}/records")
    def records(run_id: str, kind: str | None = None, stage: str | None = None) -> list[dict]:
        if store.run(run_id) is None:
            raise HTTPException(404, "no such run")
        return store.records(run_id, kind, stage)

    @app.post("/api/runs/{run_id}/resume", status_code=202)
    def resume(run_id: str) -> dict[str, str]:
        if store.run(run_id) is None:
            raise HTTPException(404, "no such run")
        advance(run_id)
        return {"run_id": run_id}

    @app.post("/api/runs/{run_id}/approvals/{stage}")
    def decide(run_id: str, stage: str, body: Decision, request: Request) -> dict[str, object]:
        who: Identity = request.state.identity
        run = store.run(run_id)
        if run is None:
            raise HTTPException(404, "no such run")
        try:
            pipeline = load_pipeline(run["pipeline_path"])
            gate = pipeline.stage(stage).approval
        except (StopIteration, FileNotFoundError):
            pipeline, gate = None, None
        approvers = gate.approvers if gate else []
        role = body.role
        pending = store.approval(run_id, stage)
        if pending is not None and pending.get("roles") is not None:
            open_roles = _open_roles(pending)
            if role is None and len(open_roles) == 1:
                role = open_roles[0]
            if role is None:
                raise HTTPException(422, f"say which role you decide as: {', '.join(open_roles)}")
            # Who holds the role, from the pipeline's governance team; empty means anyone.
            approvers = pipeline.governance.team.get(role, []) if pipeline else []
        if who.verified:
            if not who.may_approve(approvers):
                label = f"{role} at {stage}" if role else stage
                raise HTTPException(403, f"{who.user} is not an approver for {label}")
            by = who.user
        elif approvers:
            raise HTTPException(403, f"{stage} names its approvers, so it needs single sign-on")
        else:
            if not body.by.strip():
                raise HTTPException(422, "type your name: this dashboard has no sign-in")
            by = f"{body.by.strip()} (unverified)"
        try:
            decided = orch.decide(
                run_id,
                stage,
                approve=body.approve,
                by=by,
                note=body.note,
                role=role,
                send_back=body.send_back,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if not decided:
            raise HTTPException(409, "this gate is not waiting for that decision")
        if body.approve or body.send_back:
            advance(run_id)
        return {
            "run_id": run_id,
            "stage": stage,
            "approved": body.approve,
            "sent_back": body.send_back,
            "role": role,
        }

    def _open_roles(gate: dict[str, object]) -> list[str]:
        rnd = int(gate.get("round") or 1)  # type: ignore[arg-type]
        done = {
            r["role"]
            for r in store.reviews(str(gate["run_id"]), str(gate["stage"]))
            if r["round"] == rnd
        }
        return [r for r in gate.get("roles") or [] if r not in done]  # type: ignore[union-attr]

    @app.get("/api/runs/{run_id}/ledger")
    def run_ledger(run_id: str) -> dict[str, object]:
        record = store.run(run_id)
        if record is None:
            raise HTTPException(404, "no such run")
        names = None
        with contextlib.suppress(Exception):
            names = [s.name for s in load_pipeline(record["pipeline_path"]).stages]
        return ledger.ledger(store, run_id, names)

    @app.get("/api/redteam/kill")
    def kill_state() -> dict[str, object]:
        path = repo_root(pipelines_dir) / DEFAULT_KILL
        return {"on": path.exists(), "detail": path.read_text()[:200] if path.exists() else ""}

    @app.post("/api/redteam/kill")
    def kill(request: Request) -> dict[str, object]:
        """Anyone who can open the dashboard may stop the red team; re-arming is CLI only."""
        who: Identity = request.state.identity
        pull_kill_switch(
            repo_root(pipelines_dir) / DEFAULT_KILL, who.user or "dashboard (unverified)"
        )
        for r in store.runs(limit=20):
            if r["status"] == "running":
                store.event(r["id"], "redteam.kill_switch", by=who.user or "dashboard (unverified)")
        return kill_state()

    @app.get("/api/approvals")
    def approvals(status: str | None = "pending") -> list[dict[str, object]]:
        """The review queue: each gate, and for review gates the roles still needed."""
        out = []
        for gate in store.approvals(status=status):
            roles = gate.get("roles")
            open_roles = _open_roles(gate) if roles is not None else []
            out.append({**gate, "waiting_for": open_roles if gate["status"] == "pending" else []})
        return out

    @app.get("/api/agents")
    def agents() -> list[dict[str, object]]:
        return store.agent_stats()

    @app.get("/api/monitor")
    def monitor_view() -> dict[str, object]:
        """The schedules in the monitor file (if there is one) and the latest alerts."""
        path = pipelines_dir / "monitor.yaml"
        rows: list[dict[str, object]] = []
        problem = ""
        if path.is_file():
            try:
                rows = monitor.schedule_rows(store, monitor.load(path))
            except (ValueError, OSError) as exc:
                problem = str(exc)
        return {
            "file": path.name if path.is_file() else "",
            "problem": problem,
            "schedules": rows,
            "alerts": store.alerts(30),
        }

    @app.get("/api/trends/{pipeline}")
    def trends_view(pipeline: str) -> dict[str, object]:
        return monitor.trends(store, pipeline)

    return app
