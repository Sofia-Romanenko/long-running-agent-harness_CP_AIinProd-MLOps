"""SQLite persistence: schema, connections and the transaction helper.

All writes run inside `BEGIN IMMEDIATE`, which takes SQLite's single write lock
up front. Every state transition is therefore serialized across all processes
(API, workers, sweepers) and is all-or-nothing. Rule used everywhere in the
code base: never `await` while a transaction is open.
"""
from __future__ import annotations

import contextlib
import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id            TEXT PRIMARY KEY,
    tenant_id         TEXT NOT NULL,
    idempotency_key   TEXT NOT NULL,
    request_hash      TEXT NOT NULL,
    request_json      TEXT NOT NULL,
    job_class         TEXT NOT NULL DEFAULT 'standard',
    priority          INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL,
    created_at        REAL NOT NULL,
    deadline_at       REAL NOT NULL,
    started_at        REAL,
    finished_at       REAL,
    updated_at        REAL NOT NULL,
    next_step         TEXT,              -- step to run next; NULL while waiting or terminal
    step_seq          INTEGER NOT NULL DEFAULT 0,  -- number of committed steps
    step_attempt      INTEGER NOT NULL DEFAULT 0,  -- attempts started for next_step
    ready_at          REAL NOT NULL,     -- runnable not before (retry back-off timer)
    enqueued_at       REAL NOT NULL,     -- when the job became ready for next_step
    lease_owner       TEXT,
    lease_until       REAL,              -- NULL = no active step
    lease_epoch       INTEGER NOT NULL DEFAULT 0,  -- fencing token
    in_commit_phase   INTEGER NOT NULL DEFAULT 0,  -- publish started: no preemption
    waiting_approval_id TEXT,
    context_json      TEXT NOT NULL DEFAULT '{}',
    max_steps         INTEGER NOT NULL,
    token_budget      INTEGER NOT NULL,
    tokens_used       INTEGER NOT NULL DEFAULT 0,  -- confirmed LLM usage across attempts
    llm_calls         INTEGER NOT NULL DEFAULT 0,
    tool_calls        INTEGER NOT NULL DEFAULT 0,
    terminal_reason   TEXT,
    UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS jobs_runnable ON jobs (status, ready_at);
CREATE INDEX IF NOT EXISTS jobs_tenant ON jobs (tenant_id, status);
CREATE INDEX IF NOT EXISTS jobs_lease ON jobs (lease_until);

CREATE TABLE IF NOT EXISTS step_results (
    job_id       TEXT NOT NULL,
    step_key     TEXT NOT NULL,         -- e.g. 003-draft
    step_name    TEXT NOT NULL,
    attempt      INTEGER NOT NULL,
    worker_id    TEXT NOT NULL,
    output_json  TEXT NOT NULL,
    started_at   REAL NOT NULL,
    completed_at REAL NOT NULL,
    PRIMARY KEY (job_id, step_key)
);

CREATE TABLE IF NOT EXISTS attempts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       TEXT NOT NULL,
    tenant_id    TEXT NOT NULL,
    step_key     TEXT NOT NULL,
    step_name    TEXT NOT NULL,
    attempt      INTEGER NOT NULL,
    lease_epoch  INTEGER NOT NULL,
    worker_id    TEXT NOT NULL,
    queue_wait_s REAL NOT NULL,
    started_at   REAL NOT NULL,
    ended_at     REAL,
    outcome      TEXT,                  -- ok|transient|permanent|lost|discarded|aborted|released
    error        TEXT
);
CREATE INDEX IF NOT EXISTS attempts_job ON attempts (job_id);

CREATE TABLE IF NOT EXISTS events (
    event_id     TEXT PRIMARY KEY,
    job_id       TEXT NOT NULL,
    type         TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    received_at  REAL NOT NULL,
    applied_at   REAL,
    outcome      TEXT NOT NULL,
    detail       TEXT,
    deliveries   INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS events_job ON events (job_id);

CREATE TABLE IF NOT EXISTS approvals (
    approval_id  TEXT PRIMARY KEY,
    job_id       TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    draft_hash   TEXT NOT NULL,
    requested_at REAL NOT NULL,
    resolved_at  REAL,
    status       TEXT NOT NULL,         -- pending|granted|rejected|expired|cancelled
    comment      TEXT,
    event_id     TEXT
);

CREATE TABLE IF NOT EXISTS transitions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       TEXT NOT NULL,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    at           REAL NOT NULL,
    reason       TEXT,
    event_id     TEXT,
    actor        TEXT
);
CREATE INDEX IF NOT EXISTS transitions_job ON transitions (job_id);


CREATE TABLE IF NOT EXISTS outbox (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id       TEXT NOT NULL UNIQUE,
    job_id       TEXT NOT NULL,
    topic        TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at   REAL NOT NULL,
    published_at REAL,
    attempts     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       TEXT NOT NULL,
    step_key     TEXT NOT NULL,
    attempt      INTEGER NOT NULL,
    kind         TEXT NOT NULL,         -- llm|tool|publish
    name         TEXT NOT NULL,
    provider     TEXT NOT NULL,         -- sim|anthropic|pubsvc
    worker_id    TEXT NOT NULL,
    started_at   REAL NOT NULL,
    ended_at     REAL,
    outcome      TEXT,                  -- ok|error|NULL (in flight / worker died)
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd     REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS calls_job ON calls (job_id);

CREATE TABLE IF NOT EXISTS tenants (
    tenant_id    TEXT PRIMARY KEY,
    weight       REAL NOT NULL DEFAULT 1.0,
    vtime        REAL NOT NULL DEFAULT 0.0,  -- weighted service received (seconds / weight)
    served_s     REAL NOT NULL DEFAULT 0.0,
    last_served_at REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS step_cost (
    job_class    TEXT NOT NULL,
    step_name    TEXT NOT NULL,
    ewma_s       REAL NOT NULL,
    PRIMARY KEY (job_class, step_name)
);

CREATE TABLE IF NOT EXISTS admissions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id    TEXT NOT NULL,
    job_class    TEXT,
    at           REAL NOT NULL,
    outcome      TEXT NOT NULL,          -- accepted|rejected|duplicate
    reason       TEXT,
    job_id       TEXT
);

CREATE TABLE IF NOT EXISTS reports (
    job_id       TEXT PRIMARY KEY,
    draft_hash   TEXT NOT NULL,
    content      TEXT NOT NULL,
    saved_at     REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS workers (
    worker_id    TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    pid          INTEGER NOT NULL,
    started_at   REAL NOT NULL,
    ready_at     REAL,
    heartbeat_at REAL,
    stopped_at   REAL,
    recovered_leases INTEGER NOT NULL DEFAULT 0
);
"""


def connect(path: str) -> sqlite3.Connection:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")      # a commit is on disk before we act on it
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(path: str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


@contextlib.contextmanager
def tx(conn: sqlite3.Connection):
    """Write transaction holding SQLite's write lock for its whole duration."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def now() -> float:
    return time.time()
