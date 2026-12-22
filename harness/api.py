"""HTTP API: job creation, status, external events, cancellation, metrics.

    uvicorn harness.api:app --port 8080
"""
from __future__ import annotations

import contextlib
import os
import threading
import time
import uuid
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import db, log, store
from . import models as m
from .config import Config

log.setup("api", os.environ.get("HARNESS_LOG_DIR", "var/logs"))
L = log.get("api")
CFG = Config.from_env()
db.init(CFG.db_path)
_local = threading.local()



def _sweeper() -> None:
    """Deadline sweeper in the API process too, so jobs time out on schedule
    even while no worker is running (workers run the same idempotent sweep)."""
    c = db.connect(CFG.db_path)
    while True:
        try:
            store.sweep_deadlines(c)
        except Exception:
            L.exception("api sweeper error")
        time.sleep(CFG.sweep_s)


@contextlib.asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=_sweeper, name="deadline-sweeper", daemon=True).start()
    yield


app = FastAPI(title="long-running agent harness", lifespan=lifespan)


def conn():
    c = getattr(_local, "c", None)
    if c is None:
        c = _local.c = db.connect(CFG.db_path)
    return c


class JobRequest(BaseModel):
    tenant_id: str
    topic: str = "Q3 reliability review"
    job_class: Literal["standard", "short", "long"] = "standard"
    priority: int = 0
    deadline_s: float | None = Field(None, gt=0, description="relative to creation; covers queue + approval time")
    require_approval: bool = False
    max_steps: int | None = Field(None, gt=0, le=100)
    token_budget: int | None = Field(None, gt=0)
    docs_per_retrieval: int = Field(4, ge=1, le=20)
    faults: dict[str, Any] | None = None
    sim: dict[str, Any] | None = None
    idempotency_key: str | None = None


class EventIn(BaseModel):
    event_id: str
    type: str
    payload: dict[str, Any] = {}
    job_id: str | None = None


class CancelIn(BaseModel):
    event_id: str | None = None
    reason: str | None = None


def _public(job: dict) -> dict:
    job = dict(job)
    ctx = job.get("context") or {}
    job["context"] = {k: (v if k not in ("docs",) else [d["doc_id"] for d in v]) for k, v in ctx.items()}
    return job


@app.get("/health")
def health():
    return {"ok": True, "policy": CFG.policy}


@app.post("/jobs")
def create_job(body: JobRequest, idempotency_key: str | None = Header(None)):
    key = idempotency_key or body.idempotency_key
    if not key:
        raise HTTPException(400, "Idempotency-Key header (or idempotency_key field) is required")
    if body.faults and not CFG.allow_faults:
        raise HTTPException(400, "fault injection is disabled")
    req = body.model_dump(exclude_none=True)
    req["idempotency_key"] = key
    try:
        job, created = store.create_job(conn(), CFG, req)
    except m.IdempotencyConflict as e:
        raise HTTPException(409, str(e))
    except m.AdmissionRejected as e:
        return JSONResponse({"error": "admission_rejected", "reason": e.reason},
                            status_code=429, headers={"Retry-After": str(int(e.retry_after_s))})
    with log.bind(job_id=job["job_id"], tenant_id=job["tenant_id"]):
        log.info(L, "job created" if created else "duplicate create returned existing job")
    out = _public(store.get_job(conn(), job["job_id"], detail=False))
    out["created"] = created
    return JSONResponse(out, status_code=201 if created else 200)


@app.get("/jobs/{job_id}")
def get_job(job_id: str, detail: bool = True):
    job = store.get_job(conn(), job_id, detail=detail)
    if job is None:
        raise HTTPException(404, "job not found")
    return _public(job)


@app.get("/jobs")
def list_jobs(tenant_id: str | None = None, status: str | None = None, limit: int = 100):
    rows = conn().execute(
        "SELECT job_id, tenant_id, status, job_class, created_at, finished_at, terminal_reason FROM jobs "
        "WHERE (? IS NULL OR tenant_id=?) AND (? IS NULL OR status=?) ORDER BY created_at DESC LIMIT ?",
        (tenant_id, tenant_id, status, status, limit)).fetchall()
    return [dict(r) for r in rows]


def _event(job_id: str, ev: dict):
    if ev["type"] not in m.EVENT_TYPES:
        raise HTTPException(422, f"unknown event type; expected one of {sorted(m.EVENT_TYPES)}")
    with log.bind(job_id=job_id, event_id=ev["event_id"]):
        try:
            res = store.submit_event(conn(), CFG, {**ev, "job_id": job_id})
        except KeyError:
            raise HTTPException(404, "job not found")
    code = 409 if res["outcome"] in ("rejected",) else 200
    return JSONResponse(res, status_code=code)


@app.post("/jobs/{job_id}/events")
def post_event(job_id: str, body: EventIn):
    if body.job_id and body.job_id != job_id:
        raise HTTPException(422, "job_id in body does not match path")
    return _event(job_id, body.model_dump())


@app.post("/events")
def post_event_flat(body: EventIn):
    if not body.job_id:
        raise HTTPException(422, "job_id is required")
    return _event(body.job_id, body.model_dump())


@app.post("/jobs/{job_id}/cancel")
def cancel(job_id: str, body: CancelIn | None = None):
    body = body or CancelIn()
    ev = {"event_id": body.event_id or f"cancel-{uuid.uuid4().hex[:12]}", "type": m.EV_CANCEL,
          "payload": {"reason": body.reason} if body.reason else {}}
    return _event(job_id, ev)


@app.get("/metrics")
def metrics():
    return store.stats(conn())
