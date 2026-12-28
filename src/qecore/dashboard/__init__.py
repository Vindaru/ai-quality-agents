"""The dashboard: watch every run, agent and approval, and decide at the gates.

It binds to 127.0.0.1 by default. Approvals record the name the person types, which is enough on
one machine; a shared deployment needs single sign-on in front of it before anyone relies on that
name (a Phase 2 item).
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from qecore import traceability
from qecore.orchestrator import Orchestrator
from qecore.packs import load_pack
from qecore.pipeline import load_pipeline
from qecore.store import Store

STATIC = Path(__file__).parent / "static"


class StartRun(BaseModel):
    pipeline: str  # a file name inside the pipelines folder, never a path


class Decision(BaseModel):
    approve: bool
    by: str = Field(min_length=1, max_length=80)
    note: str = Field("", max_length=500)


def create_app(
    store: Store,
    pipelines_dir: Path,
    orchestrator: Orchestrator | None = None,
    *,
    background: bool = True,
) -> FastAPI:
    orch = orchestrator or Orchestrator(store)
    app = FastAPI(title="QE platform", docs_url="/api/docs")

    def advance(run_id: str) -> None:
        if background:
            threading.Thread(target=orch.advance, args=(run_id,), daemon=True).start()
        else:
            orch.advance(run_id)

    def pipeline_files() -> dict[str, Path]:
        return {p.name: p for p in sorted(pipelines_dir.glob("*.y*ml"))}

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
                            {"name": s.name, "agent": s.agent, "approval": bool(s.approval)}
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
        stages = []
        # The file may have changed since the run started; its tasks still show.
        with contextlib.suppress(Exception):
            stages = [
                {"name": s.name, "agent": s.agent, "approval": bool(s.approval)}
                for s in load_pipeline(record["pipeline_path"]).stages
            ]
        return {
            "run": record,
            "stages": stages,
            "tasks": store.tasks(run_id),
            "approvals": store.approvals(run_id=run_id),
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
    def decide(run_id: str, stage: str, body: Decision) -> dict[str, object]:
        if not orch.decide(run_id, stage, approve=body.approve, by=body.by, note=body.note):
            raise HTTPException(409, "this gate is not waiting for a decision")
        if body.approve:
            advance(run_id)
        return {"run_id": run_id, "stage": stage, "approved": body.approve}

    @app.get("/api/approvals")
    def approvals(status: str | None = "pending") -> list[dict[str, object]]:
        return store.approvals(status=status)

    @app.get("/api/agents")
    def agents() -> list[dict[str, object]]:
        return store.agent_stats()

    return app
