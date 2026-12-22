"""Test publication service: the external system that receives the agent's
observable side effect. It has its own database and supports an
Idempotency-Key header: a repeated request with the same key returns the
original publication instead of creating a second one.

Fault injection: header `X-Fault: drop_ack` makes the service commit the
publication and then withhold the response until the client has timed out -
the "operation completed but the acknowledgment was lost" case.

    uvicorn harness.pubsvc:app --port 8081
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
import uuid

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from . import db

DB_PATH = os.environ.get("PUBSVC_DB", "var/pubsvc.db")
DROP_ACK_DELAY_S = float(os.environ.get("PUBSVC_DROP_ACK_DELAY_S", "5"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS publications (
    idempotency_key TEXT PRIMARY KEY,
    publication_id  TEXT NOT NULL UNIQUE,
    job_id          TEXT NOT NULL,
    tenant_id       TEXT,
    title           TEXT,
    content_hash    TEXT NOT NULL,
    report_uri      TEXT,
    created_at      REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS publish_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT,
    job_id          TEXT,
    at              REAL NOT NULL,
    result          TEXT NOT NULL,          -- created|duplicate|conflict|rejected
    fault           TEXT
);
CREATE TABLE IF NOT EXISTS notifications (
    msg_id          TEXT PRIMARY KEY,
    topic           TEXT NOT NULL,
    job_id          TEXT,
    payload         TEXT,
    first_at        REAL NOT NULL,
    deliveries      INTEGER NOT NULL DEFAULT 1
);
"""

app = FastAPI(title="publication test service")
_local = threading.local()


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        c = db.connect(DB_PATH)
        c.executescript(SCHEMA)
        _local.c = c
    return c


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/publications")
async def publish(request: Request, idempotency_key: str | None = Header(None),
                  x_fault: str | None = Header(None)):
    body = await request.json()
    c = conn()
    if not idempotency_key:
        with db.tx(c):
            c.execute("INSERT INTO publish_requests (job_id, at, result) VALUES (?,?,?)",
                      (body.get("job_id"), time.time(), "rejected"))
        raise HTTPException(400, "Idempotency-Key header is required")
    with db.tx(c):
        t = time.time()
        row = c.execute("SELECT * FROM publications WHERE idempotency_key=?", (idempotency_key,)).fetchone()
        if row is not None:
            if row["content_hash"] != body.get("content_hash"):
                c.execute("INSERT INTO publish_requests (idempotency_key, job_id, at, result, fault) VALUES (?,?,?,?,?)",
                          (idempotency_key, body.get("job_id"), t, "conflict", x_fault))
                return JSONResponse({"error": "idempotency key reused with different content"}, status_code=409)
            c.execute("INSERT INTO publish_requests (idempotency_key, job_id, at, result, fault) VALUES (?,?,?,?,?)",
                      (idempotency_key, body.get("job_id"), t, "duplicate", x_fault))
            status, out = 200, {**dict(row), "duplicate": True}
        else:
            pid = f"pub_{uuid.uuid4().hex[:12]}"
            c.execute("INSERT INTO publications (idempotency_key, publication_id, job_id, tenant_id, title, "
                      "content_hash, report_uri, created_at) VALUES (?,?,?,?,?,?,?,?)",
                      (idempotency_key, pid, body.get("job_id"), body.get("tenant_id"), body.get("title"),
                       body.get("content_hash"), body.get("report_uri"), t))
            c.execute("INSERT INTO publish_requests (idempotency_key, job_id, at, result, fault) VALUES (?,?,?,?,?)",
                      (idempotency_key, body.get("job_id"), t, "created", x_fault))
            row = c.execute("SELECT * FROM publications WHERE idempotency_key=?", (idempotency_key,)).fetchone()
            status, out = 201, {**dict(row), "duplicate": False}
    if x_fault == "drop_ack":
        # committed above; now withhold the acknowledgment past the client timeout
        import asyncio
        await asyncio.sleep(DROP_ACK_DELAY_S)
    return JSONResponse(out, status_code=status)


@app.get("/publications")
def list_publications(job_id: str | None = None):
    c = conn()
    if job_id:
        rows = c.execute("SELECT * FROM publications WHERE job_id=?", (job_id,)).fetchall()
    else:
        rows = c.execute("SELECT * FROM publications ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]


@app.get("/stats")
def stats():
    c = conn()
    q = lambda s, *a: c.execute(s, a).fetchone()[0]
    return {
        "logical_publications": q("SELECT COUNT(*) FROM publications"),
        "jobs_with_publications": q("SELECT COUNT(DISTINCT job_id) FROM publications"),
        "duplicate_logical_publications": q(
            "SELECT COALESCE(SUM(n - 1), 0) FROM (SELECT COUNT(*) n FROM publications GROUP BY job_id)"),
        "publish_requests": q("SELECT COUNT(*) FROM publish_requests"),
        "requests_by_result": {r[0]: r[1] for r in c.execute(
            "SELECT result, COUNT(*) FROM publish_requests GROUP BY result")},
        "notifications": q("SELECT COUNT(*) FROM notifications"),
        "notification_deliveries": q("SELECT COALESCE(SUM(deliveries), 0) FROM notifications"),
    }


@app.post("/notifications")
async def notify(request: Request):
    body = await request.json()
    c = conn()
    with db.tx(c):
        cur = c.execute("INSERT OR IGNORE INTO notifications (msg_id, topic, job_id, payload, first_at) VALUES (?,?,?,?,?)",
                        (body["msg_id"], body["topic"], body.get("job_id"), body.get("payload"), time.time()))
        if cur.rowcount == 0:
            c.execute("UPDATE notifications SET deliveries=deliveries+1 WHERE msg_id=?", (body["msg_id"],))
            return {"duplicate": True}
    return {"duplicate": False}


@app.get("/notifications")
def list_notifications(job_id: str | None = None):
    c = conn()
    rows = c.execute("SELECT * FROM notifications WHERE (? IS NULL OR job_id=?) ORDER BY first_at",
                     (job_id, job_id)).fetchall()
    return [dict(r) for r in rows]
