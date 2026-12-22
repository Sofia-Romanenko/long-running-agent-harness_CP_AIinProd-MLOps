"""Job store: every state change of the harness goes through this module.

Each public function is one SQLite write transaction. Preconditions (status,
lease epoch, approval status, deadline) are checked inside the transaction, so
concurrent actors (API, several workers, sweepers) are linearized and the first
committed transition wins. Losers observe the new state and are recorded as
late / stale / discarded instead of overwriting it.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Callable

from . import log
from . import models as m
from .config import Config
from .db import now, tx

L = log.get("store")
RUNNABLE = (
    "status IN ('QUEUED','RUNNING') AND next_step IS NOT NULL "
    "AND (lease_until IS NULL OR lease_until <= :now) AND ready_at <= :now "
    "AND (deadline_at > :now OR in_commit_phase = 1)"
)
FIRST_STEP = "retrieve"
LLM_STEPS = frozenset({"extract", "draft", "decide", "revise"})


def _j(x) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), default=str)


def _weights(cfg: Config) -> dict[str, float]:
    out = {}
    for part in filter(None, (cfg.tenant_weights or "").split(",")):
        k, _, v = part.partition("=")
        out[k.strip()] = float(v)
    return out


# --------------------------------------------------------------------------
# transitions
# --------------------------------------------------------------------------

def _transition(conn, job_id: str, frm: str | None, to: str, at: float, reason: str,
                event_id: str | None = None, actor: str | None = None) -> None:
    if to not in m.ALLOWED.get(frm, set()):
        # Guard against programming errors: never reachable through the API.
        raise m.InvalidTransition(f"{job_id}: {frm} -> {to} ({reason})")
    conn.execute(
        "INSERT INTO transitions (job_id, from_status, to_status, at, reason, event_id, actor) "
        "VALUES (?,?,?,?,?,?,?)", (job_id, frm, to, at, reason, event_id, actor))
    log.info(L, "transition", job_id=job_id, from_status=frm, to_status=to,
             reason=reason, event_id=event_id, actor=actor)


def _outbox(conn, job_id: str, topic: str, payload: dict, at: float, msg_id: str | None = None):
    conn.execute(
        "INSERT OR IGNORE INTO outbox (msg_id, job_id, topic, payload_json, created_at) VALUES (?,?,?,?,?)",
        (msg_id or f"{topic}:{job_id}:{uuid.uuid4().hex[:12]}", job_id, topic, _j(payload), at))


def _terminal(conn, job: sqlite3.Row, to: str, at: float, reason: str,
              event_id: str | None = None, actor: str | None = None) -> None:
    """Move a job to a terminal state. The step lease (if any) is kept so the
    executing worker still counts against concurrency limits until it notices
    and releases it; its result will be discarded by the epoch/status check."""
    _transition(conn, job["job_id"], job["status"], to, at, reason, event_id, actor)
    conn.execute(
        "UPDATE jobs SET status=?, finished_at=?, updated_at=?, next_step=NULL, "
        "waiting_approval_id=NULL, terminal_reason=? WHERE job_id=?",
        (to, at, at, reason, job["job_id"]))
    approval_status = {m.CANCELLED: "cancelled", m.TIMED_OUT: "expired"}.get(to, "cancelled")
    conn.execute(
        "UPDATE approvals SET status=?, resolved_at=? WHERE job_id=? AND status='pending'",
        (approval_status, at, job["job_id"]))
    _outbox(conn, job["job_id"], "job.finished",
            {"job_id": job["job_id"], "status": to, "reason": reason}, at,
            msg_id=f"job.finished:{job['job_id']}")


# --------------------------------------------------------------------------
# admission
# --------------------------------------------------------------------------

def request_hash(req: dict) -> str:
    core = {k: v for k, v in req.items() if k not in ("idempotency_key",)}
    return hashlib.sha256(_j(core).encode()).hexdigest()


def create_job(conn, cfg: Config, req: dict) -> tuple[dict, bool]:
    """Create a job or return the existing one for (tenant_id, idempotency_key).

    Raises IdempotencyConflict when the key was used with a different request
    and AdmissionRejected when the queue limits are reached."""
    tenant = req["tenant_id"]
    key = req["idempotency_key"]
    rh = request_hash(req)
    with tx(conn):
        t = now()
        row = conn.execute("SELECT * FROM jobs WHERE tenant_id=? AND idempotency_key=?",
                           (tenant, key)).fetchone()
        if row is not None:
            if row["request_hash"] != rh:
                raise m.IdempotencyConflict(
                    f"idempotency key {key!r} was already used with a different request")
            conn.execute("INSERT INTO admissions (tenant_id, job_class, at, outcome, job_id) "
                         "VALUES (?,?,?,?,?)", (tenant, row["job_class"], t, "duplicate", row["job_id"]))
            return dict(row), False

        # Admission bounds all unfinished jobs, not just runnable work.
        # WAITING_EVENT jobs release their execution leases but retain their
        # admission reservation until terminal, so a burst of approvals cannot
        # bypass either admission limit.
        unfinished_total = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('QUEUED','RUNNING','WAITING_EVENT')").fetchone()[0]
        unfinished_tenant = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN ('QUEUED','RUNNING','WAITING_EVENT') AND tenant_id=?",
            (tenant,)).fetchone()[0]
        reason = None
        if unfinished_total >= cfg.max_queued_jobs:
            reason = f"global queue limit reached ({unfinished_total}/{cfg.max_queued_jobs})"
        elif cfg.max_queued_per_tenant and unfinished_tenant >= cfg.max_queued_per_tenant:
            reason = f"tenant queue limit reached ({unfinished_tenant}/{cfg.max_queued_per_tenant})"
        if reason:
            conn.execute("INSERT INTO admissions (tenant_id, job_class, at, outcome, reason) "
                         "VALUES (?,?,?,?,?)", (tenant, req.get("job_class"), t, "rejected", reason))
            log.info(L, "admission rejected", tenant_id=tenant, reason=reason)
            rejected = reason
        else:
            rejected = None
            row = _insert_job(conn, cfg, req, rh, t)
    if rejected:
        # raised only after the transaction has committed the admission record
        raise m.AdmissionRejected(rejected, retry_after_s=1.0)
    return dict(row), True


def _insert_job(conn, cfg: Config, req: dict, rh: str, t: float) -> sqlite3.Row:
        tenant, key = req["tenant_id"], req["idempotency_key"]
        job_id = req.get("job_id") or f"job_{uuid.uuid4().hex[:16]}"
        deadline_at = t + float(req.get("deadline_s") or cfg.default_deadline_s)
        conn.execute(
            "INSERT INTO jobs (job_id, tenant_id, idempotency_key, request_hash, request_json, job_class, "
            "priority, status, created_at, deadline_at, updated_at, next_step, ready_at, enqueued_at, "
            "max_steps, token_budget) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, tenant, key, rh, _j(req), req.get("job_class") or "standard",
             int(req.get("priority", cfg.default_priority)), m.QUEUED, t, deadline_at, t,
             FIRST_STEP, t, t,
             int(req.get("max_steps") or cfg.default_max_steps),
             int(req.get("token_budget") or cfg.default_token_budget)))
        _transition(conn, job_id, None, m.QUEUED, t, "admitted", actor="api")
        # weighted-fair bookkeeping: a tenant that was idle starts at the
        # current virtual time of backlogged tenants (no saved-up credit).
        w = _weights(cfg).get(tenant, 1.0)
        conn.execute("INSERT OR IGNORE INTO tenants (tenant_id, weight) VALUES (?,?)", (tenant, w))
        others = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE tenant_id=? AND status IN ('QUEUED','RUNNING') AND job_id<>?",
            (tenant, job_id)).fetchone()[0]
        if others == 0:
            floor = conn.execute(
                "SELECT MIN(t.vtime) FROM tenants t WHERE t.tenant_id<>? AND EXISTS "
                "(SELECT 1 FROM jobs j WHERE j.tenant_id=t.tenant_id AND j.status IN ('QUEUED','RUNNING'))",
                (tenant,)).fetchone()[0]
            if floor is not None:
                conn.execute("UPDATE tenants SET vtime=MAX(vtime, ?) WHERE tenant_id=?", (floor, tenant))
        conn.execute("INSERT INTO admissions (tenant_id, job_class, at, outcome, job_id) VALUES (?,?,?,?,?)",
                     (tenant, req.get("job_class"), t, "accepted", job_id))
        return conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()


# --------------------------------------------------------------------------
# scheduling: claim the next step
# --------------------------------------------------------------------------

def _budget_reason(job, step: str | None, *, seq: int | None = None,
                   tokens: int | None = None) -> str | None:
    seq = job["step_seq"] if seq is None else seq
    tokens = job["tokens_used"] if tokens is None else tokens
    if seq >= job["max_steps"]:
        return f"step budget exhausted: {seq}/{job['max_steps']} steps used"
    if tokens > job["token_budget"] or (step in LLM_STEPS and tokens == job["token_budget"]):
        return f"token budget exhausted: {tokens}/{job['token_budget']} tokens used"
    return None


def _cost_estimate(conn, job_class: str, step: str) -> float:
    r = conn.execute("SELECT ewma_s FROM step_cost WHERE job_class=? AND step_name=?",
                     (job_class, step)).fetchone()
    return r[0] if r else 1.0


def _pick(conn, cfg: Config, t: float) -> sqlite3.Row | None:
    active = {r[0]: r[1] for r in conn.execute(
        "SELECT tenant_id, COUNT(*) FROM jobs WHERE lease_until > ? GROUP BY tenant_id", (t,))}
    cap = cfg.max_active_per_tenant
    p = {"now": t}
    if cfg.policy == "fifo":
        for row in conn.execute(f"SELECT * FROM jobs WHERE {RUNNABLE} ORDER BY enqueued_at, created_at LIMIT 200", p):
            if not cap or active.get(row["tenant_id"], 0) < cap:
                return row
        return None
    # weighted fair: least virtual service first, then oldest service turn
    tenants = conn.execute(
        f"SELECT t.tenant_id FROM tenants t WHERE EXISTS (SELECT 1 FROM jobs WHERE {RUNNABLE} "
        "AND jobs.tenant_id=t.tenant_id) ORDER BY t.vtime, t.last_served_at", p).fetchall()
    for (tenant,) in tenants:
        if cap and active.get(tenant, 0) >= cap:
            continue
        # within a tenant: priority with aging (+1 per aging_s waited), then oldest
        return conn.execute(
            f"SELECT * FROM jobs WHERE {RUNNABLE} AND tenant_id=:tenant "
            "ORDER BY priority + (:now - enqueued_at) / :aging DESC, enqueued_at LIMIT 1",
            {**p, "tenant": tenant, "aging": cfg.aging_s}).fetchone()
    return None


def claim_next(conn, cfg: Config, worker_id: str, max_attempts_for: Callable[[str], int]) -> m.Claim | None:
    with tx(conn):
        t = now()
        active_total = conn.execute("SELECT COUNT(*) FROM jobs WHERE lease_until > ?", (t,)).fetchone()[0]
        if active_total >= cfg.max_active_steps:
            return None
        while True:
            job = _pick(conn, cfg, t)
            if job is None:
                return None
            step = job["next_step"]
            step_key = f"{job['step_seq'] + 1:03d}-{step}"
            if job["lease_owner"] is not None:
                # previous holder's lease expired: that attempt is lost
                conn.execute(
                    "UPDATE attempts SET outcome='lost', ended_at=?, error='lease expired (worker lost)' "
                    "WHERE job_id=? AND lease_epoch=? AND outcome IS NULL", (t, job["job_id"], job["lease_epoch"]))
                log.info(L, "lease expired, reclaiming", job_id=job["job_id"], step=step_key,
                         previous_owner=job["lease_owner"])
            # Check again at claim time, including recovery after a call
            # returned but the step result was never committed. An already
            # started publication must still be reconciled via its idempotency key.
            budget_error = _budget_reason(job, step) if not job["in_commit_phase"] else None
            if budget_error:
                conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE job_id=?", (job["job_id"],))
                _terminal(conn, job, m.FAILED, t, budget_error, actor=worker_id)
                continue
            attempt = job["step_attempt"] + 1
            max_attempts = max_attempts_for(step)
            if attempt > max_attempts:
                # crash loop guard: lost attempts count against the retry budget
                conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE job_id=?", (job["job_id"],))
                _terminal(conn, job, m.FAILED, t,
                          f"step {step} exhausted {max_attempts} attempts (last attempt lost: worker died or timed out)",
                          actor=worker_id)
                continue
            epoch = job["lease_epoch"] + 1
            commit_phase = 1 if step == "publish" else job["in_commit_phase"]
            conn.execute(
                "UPDATE jobs SET status='RUNNING', lease_owner=?, lease_until=?, lease_epoch=?, step_attempt=?, "
                "started_at=COALESCE(started_at, ?), updated_at=?, in_commit_phase=? WHERE job_id=?",
                (worker_id, t + cfg.lease_ttl_s, epoch, attempt, t, t, commit_phase, job["job_id"]))
            if job["status"] == m.QUEUED:
                _transition(conn, job["job_id"], m.QUEUED, m.RUNNING, t, "first step claimed", actor=worker_id)
            est = _cost_estimate(conn, job["job_class"], step)
            tenant = conn.execute("SELECT weight FROM tenants WHERE tenant_id=?", (job["tenant_id"],)).fetchone()
            w = tenant["weight"] if tenant else 1.0
            conn.execute("UPDATE tenants SET vtime=vtime+?, last_served_at=? WHERE tenant_id=?",
                         (est / w, t, job["tenant_id"]))
            cur = conn.execute(
                "INSERT INTO attempts (job_id, tenant_id, step_key, step_name, attempt, lease_epoch, worker_id, "
                "queue_wait_s, started_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (job["job_id"], job["tenant_id"], step_key, step, attempt, epoch, worker_id,
                 max(0.0, t - job["enqueued_at"]), t))
            return m.Claim(
                job_id=job["job_id"], tenant_id=job["tenant_id"], job_class=job["job_class"],
                step_name=step, step_key=step_key, attempt=attempt, epoch=epoch, worker_id=worker_id,
                attempt_row=cur.lastrowid, claimed_at=t, request=json.loads(job["request_json"]),
                context=json.loads(job["context_json"]), estimated_cost_s=est)


def _fenced(conn, claim: m.Claim, t: float) -> tuple[sqlite3.Row, str | None]:
    """Return (job, reason) where reason is set if this claim may not commit."""
    job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (claim.job_id,)).fetchone()
    if job["lease_epoch"] != claim.epoch:
        return job, f"fenced: lease epoch {claim.epoch} superseded by {job['lease_epoch']}"
    if job["status"] in m.TERMINAL:
        return job, f"job already {job['status']}"
    if t >= job["deadline_at"] and not job["in_commit_phase"]:
        _terminal(conn, job, m.TIMED_OUT, t,
                  f"deadline exceeded before step {claim.step_key} committed", actor=claim.worker_id)
        return job, "deadline exceeded at commit"
    return job, None


def _charge(conn, claim: m.Claim, actual_s: float, t: float, learn: bool) -> None:
    w = conn.execute("SELECT weight FROM tenants WHERE tenant_id=?", (claim.tenant_id,)).fetchone()
    w = w["weight"] if w else 1.0
    conn.execute("UPDATE tenants SET vtime=vtime+?, served_s=served_s+? WHERE tenant_id=?",
                 ((actual_s - claim.estimated_cost_s) / w, actual_s, claim.tenant_id))
    if learn:
        conn.execute(
            "INSERT INTO step_cost (job_class, step_name, ewma_s) VALUES (?,?,?) "
            "ON CONFLICT(job_class, step_name) DO UPDATE SET ewma_s = 0.8*ewma_s + 0.2*excluded.ewma_s",
            (claim.job_class, claim.step_name, actual_s))


def _release(conn, claim: m.Claim, job: sqlite3.Row) -> None:
    if job["lease_epoch"] == claim.epoch:
        conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE job_id=? AND lease_epoch=?",
                     (claim.job_id, claim.epoch))


def _end_attempt(conn, claim: m.Claim, outcome: str, t: float, error: str | None = None):
    conn.execute("UPDATE attempts SET outcome=?, ended_at=?, error=? WHERE id=?",
                 (outcome, t, error, claim.attempt_row))


def record_call_end(conn, call_id: int, outcome: str, tin: int = 0,
                    tout: int = 0, cost: float = 0.0) -> None:
    """Record confirmed call usage exactly once, independently of step commit."""
    with tx(conn):
        call = conn.execute("SELECT job_id, kind FROM calls WHERE id=? AND outcome IS NULL",
                            (call_id,)).fetchone()
        if call is None:
            return
        conn.execute("UPDATE calls SET ended_at=?, outcome=?, input_tokens=?, output_tokens=?, cost_usd=? "
                     "WHERE id=?", (now(), outcome, tin, tout, cost, call_id))
        if outcome == "ok":
            if call["kind"] == "llm":
                conn.execute("UPDATE jobs SET llm_calls=llm_calls+1, tokens_used=tokens_used+? WHERE job_id=?",
                             (tin + tout, call["job_id"]))
            else:
                conn.execute("UPDATE jobs SET tool_calls=tool_calls+1 WHERE job_id=?", (call["job_id"],))


def complete_step(conn, cfg: Config, claim: m.Claim, result: m.StepResult) -> str:
    """Persist a step result and schedule what comes next, atomically.
    Returns 'committed' or 'discarded: <why>'."""
    with tx(conn):
        t = now()
        job, why = _fenced(conn, claim, t)
        _charge(conn, claim, t - claim.claimed_at, t, learn=True)
        if why:
            _end_attempt(conn, claim, "discarded", t, why)
            _release(conn, claim, job)
            log.info(L, "late step result discarded", job_id=claim.job_id, step=claim.step_key,
                     attempt=claim.attempt, reason=why)
            return f"discarded: {why}"
        conn.execute(
            "INSERT INTO step_results (job_id, step_key, step_name, attempt, worker_id, output_json, started_at, completed_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (claim.job_id, claim.step_key, claim.step_name, claim.attempt, claim.worker_id,
             _j(result.output), claim.claimed_at, t))
        _end_attempt(conn, claim, "ok", t)
        ctx = json.loads(job["context_json"])
        ctx.update(result.context_patch)
        seq = job["step_seq"] + 1
        tokens = job["tokens_used"] + result.tokens
        nxt = result.next
        if isinstance(nxt, (m.Goto, m.WaitApproval)):
            next_step = nxt.step if isinstance(nxt, m.Goto) else None
            budget_error = _budget_reason(job, next_step, seq=seq, tokens=tokens)
            if budget_error:
                nxt = m.Fail(budget_error)
        elif tokens > job["token_budget"] and not job["in_commit_phase"]:
            nxt = m.Fail(f"token budget exhausted: {tokens}/{job['token_budget']} tokens used")
        conn.execute(
            "UPDATE jobs SET context_json=?, step_seq=?, step_attempt=0, tokens_used=?, updated_at=?, "
            "lease_owner=NULL, lease_until=NULL WHERE job_id=?",
            (_j(ctx), seq, tokens, t, claim.job_id))
        if isinstance(nxt, m.Goto):
            conn.execute("UPDATE jobs SET next_step=?, ready_at=?, enqueued_at=? WHERE job_id=?",
                         (nxt.step, t, t, claim.job_id))
        elif isinstance(nxt, m.WaitApproval):
            n = conn.execute("SELECT COUNT(*) FROM approvals WHERE job_id=?", (claim.job_id,)).fetchone()[0] + 1
            approval_id = f"apr_{claim.job_id[4:12]}_{n}_{uuid.uuid4().hex[:6]}"
            conn.execute("INSERT INTO approvals (approval_id, job_id, seq, draft_hash, requested_at, status) "
                         "VALUES (?,?,?,?,?, 'pending')", (approval_id, claim.job_id, n, nxt.draft_hash, t))
            conn.execute("UPDATE jobs SET status='WAITING_EVENT', next_step=NULL, waiting_approval_id=? WHERE job_id=?",
                         (approval_id, claim.job_id))
            _transition(conn, claim.job_id, m.RUNNING, m.WAITING_EVENT, t,
                        f"approval requested ({approval_id})", actor=claim.worker_id)
            _outbox(conn, claim.job_id, "approval.requested",
                    {"job_id": claim.job_id, "approval_id": approval_id, "draft_hash": nxt.draft_hash,
                     "deadline_at": job["deadline_at"]}, t, msg_id=f"approval.requested:{approval_id}")
        elif isinstance(nxt, m.Succeed):
            _terminal(conn, job, m.SUCCEEDED, t, f"completed after {seq} steps", actor=claim.worker_id)
        elif isinstance(nxt, m.Fail):
            _terminal(conn, job, m.FAILED, t, nxt.reason, actor=claim.worker_id)
        return "committed"


def fail_step(conn, cfg: Config, claim: m.Claim, error: str, transient: bool,
              max_attempts: int, backoff_s: float) -> str:
    with tx(conn):
        t = now()
        job, why = _fenced(conn, claim, t)
        _charge(conn, claim, t - claim.claimed_at, t, learn=False)
        kind = "transient" if transient else "permanent"
        if why:
            _end_attempt(conn, claim, "discarded", t, f"{kind}: {error}; {why}")
            _release(conn, claim, job)
            return f"discarded: {why}"
        _end_attempt(conn, claim, kind, t, error)
        # A response may have been billed before parsing or another part of
        # the step failed; such usage must constrain the retry as well.
        budget_error = _budget_reason(job, claim.step_name) if not job["in_commit_phase"] else None
        if budget_error:
            conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE job_id=?", (job["job_id"],))
            _terminal(conn, job, m.FAILED, t, budget_error, actor=claim.worker_id)
            return "failed"
        if transient and claim.attempt < max_attempts:
            ready = t + backoff_s
            conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL, ready_at=?, enqueued_at=?, updated_at=? "
                         "WHERE job_id=?", (ready, ready, t, claim.job_id))
            return f"retry in {backoff_s:.2f}s"
        conn.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE job_id=?", (claim.job_id,))
        if transient:
            reason = (f"step {claim.step_name} failed after {claim.attempt}/{max_attempts} attempts; "
                      f"retries exhausted; last transient error: {error}")
        else:
            reason = f"step {claim.step_name} failed with a permanent error on attempt {claim.attempt}: {error}"
        _terminal(conn, job, m.FAILED, t, reason, actor=claim.worker_id)
        return "failed"


def abort_step(conn, claim: m.Claim, outcome: str, error: str) -> None:
    """The worker stopped executing the step without a result (lease lost,
    cancellation observed, or graceful shutdown). 'released' gives the attempt
    back so a graceful restart does not consume the retry budget."""
    with tx(conn):
        t = now()
        job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (claim.job_id,)).fetchone()
        _charge(conn, claim, t - claim.claimed_at, t, learn=False)
        _end_attempt(conn, claim, outcome, t, error)
        if job["lease_epoch"] == claim.epoch:
            extra = ", step_attempt=step_attempt-1" if outcome == "released" and job["status"] not in m.TERMINAL else ""
            conn.execute(f"UPDATE jobs SET lease_owner=NULL, lease_until=NULL{extra} WHERE job_id=?", (claim.job_id,))


def renew_lease(conn, cfg: Config, claim: m.Claim) -> bool:
    with tx(conn):
        t = now()
        cur = conn.execute(
            "UPDATE jobs SET lease_until=? WHERE job_id=? AND lease_epoch=? AND lease_owner=? "
            "AND status NOT IN ('SUCCEEDED','FAILED','CANCELLED','TIMED_OUT')",
            (t + cfg.lease_ttl_s, claim.job_id, claim.epoch, claim.worker_id))
        return cur.rowcount == 1


# --------------------------------------------------------------------------
# timers
# --------------------------------------------------------------------------

def sweep_deadlines(conn) -> int:
    with tx(conn):
        t = now()
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status IN ('QUEUED','RUNNING','WAITING_EVENT') "
            "AND deadline_at <= ? AND in_commit_phase = 0", (t,)).fetchall()
        for job in rows:
            where = job["status"] if job["status"] != m.RUNNING else f"RUNNING/{job['next_step'] or 'step'}"
            _terminal(conn, job, m.TIMED_OUT, t, f"deadline exceeded while {where}", actor="sweeper")
        return len(rows)


# --------------------------------------------------------------------------
# external events
# --------------------------------------------------------------------------

def submit_event(conn, cfg: Config, ev: dict) -> dict:
    """Apply an external event exactly once per event_id.

    Outcomes: applied | duplicate (same event_id seen before; original outcome
    returned) | late (job already terminal) | stale (approval already resolved
    or superseded) | unknown_correlation | invalid_state | rejected (cancel
    during the publish commit phase) | invalid."""
    event_id, job_id, etype = ev["event_id"], ev["job_id"], ev["type"]
    payload = ev.get("payload") or {}
    with tx(conn):
        t = now()
        prev = conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
        if prev is not None:
            conn.execute("UPDATE events SET deliveries=deliveries+1 WHERE event_id=?", (event_id,))
            job = conn.execute("SELECT status FROM jobs WHERE job_id=?", (prev["job_id"],)).fetchone()
            log.info(L, "duplicate event ignored", event_id=event_id, job_id=job_id, original=prev["outcome"])
            return {"event_id": event_id, "outcome": prev["outcome"], "detail": prev["detail"],
                    "duplicate": True, "job_status": job["status"] if job else None}
        job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if job is None:
            raise KeyError(job_id)
        # the deadline is authoritative even if the sweeper has not run yet
        if job["status"] not in m.TERMINAL and t >= job["deadline_at"] and not job["in_commit_phase"]:
            _terminal(conn, job, m.TIMED_OUT, t, f"deadline exceeded while {job['status']}", actor="api")
            job = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        outcome, detail, applied_at = _apply_event(conn, job, etype, payload, event_id, t)
        conn.execute(
            "INSERT INTO events (event_id, job_id, type, payload_json, received_at, applied_at, outcome, detail) "
            "VALUES (?,?,?,?,?,?,?,?)", (event_id, job_id, etype, _j(payload), t, applied_at, outcome, detail))
        status = conn.execute("SELECT status FROM jobs WHERE job_id=?", (job_id,)).fetchone()[0]
        log.info(L, "event processed", event_id=event_id, job_id=job_id, type=etype, outcome=outcome, detail=detail)
        return {"event_id": event_id, "outcome": outcome, "detail": detail, "duplicate": False, "job_status": status}


def _apply_event(conn, job, etype, payload, event_id, t):
    status = job["status"]
    if etype == m.EV_CANCEL:
        if status in m.TERMINAL:
            return "late", f"job already {status}", None
        if job["in_commit_phase"]:
            return "rejected", "publish (commit phase) in progress; job will finish", None
        _terminal(conn, job, m.CANCELLED, t, payload.get("reason") or "cancel requested", event_id, actor="api")
        return "applied", f"{status} -> CANCELLED", t
    if etype in (m.EV_APPROVAL_GRANTED, m.EV_APPROVAL_REJECTED):
        approval_id = payload.get("approval_id")
        if not approval_id:
            return "invalid", "payload.approval_id is required", None
        if status in m.TERMINAL:
            return "late", f"job already {status}", None
        apr = conn.execute("SELECT * FROM approvals WHERE approval_id=? AND job_id=?",
                           (approval_id, job["job_id"])).fetchone()
        if apr is None:
            return "unknown_correlation", f"no approval {approval_id} for this job", None
        if apr["status"] != "pending":
            return "stale", f"approval {approval_id} already {apr['status']}", None
        if status != m.WAITING_EVENT:
            return "invalid_state", f"job is {status}, not WAITING_EVENT", None
        granted = etype == m.EV_APPROVAL_GRANTED
        conn.execute("UPDATE approvals SET status=?, resolved_at=?, comment=?, event_id=? WHERE approval_id=?",
                     ("granted" if granted else "rejected", t, payload.get("comment"), event_id, approval_id))
        nxt = "publish" if granted else "revise"
        budget_error = _budget_reason(job, nxt)
        if budget_error:
            _terminal(conn, job, m.FAILED, t, budget_error, event_id, actor="api")
            return "applied", f"WAITING_EVENT -> FAILED ({budget_error})", t
        ctx = json.loads(job["context_json"])
        if not granted:
            ctx["feedback"] = payload.get("comment") or "Please improve the draft."
        conn.execute(
            "UPDATE jobs SET status='RUNNING', next_step=?, waiting_approval_id=NULL, ready_at=?, enqueued_at=?, "
            "updated_at=?, context_json=? WHERE job_id=?", (nxt, t, t, t, _j(ctx), job["job_id"]))
        _transition(conn, job["job_id"], m.WAITING_EVENT, m.RUNNING, t,
                    f"approval {'granted' if granted else 'rejected'} ({approval_id})", event_id, actor="api")
        return "applied", f"WAITING_EVENT -> RUNNING (next: {nxt})", t
    return "invalid", f"unknown event type {etype}", None


# --------------------------------------------------------------------------
# workers / recovery
# --------------------------------------------------------------------------

def register_worker(conn, worker_id: str, name: str, pid: int) -> int:
    """Register a worker incarnation. Leases held by earlier incarnations of
    the same worker name are dead by construction (one live process per name)
    and are expired immediately instead of waiting for the TTL."""
    with tx(conn):
        t = now()
        conn.execute("UPDATE workers SET stopped_at=COALESCE(stopped_at, ?) WHERE name=? AND worker_id<>?",
                     (t, name, worker_id))
        cur = conn.execute(
            "UPDATE jobs SET lease_until=? WHERE substr(lease_owner, 1, ?) = ? AND lease_owner <> ? "
            "AND lease_until > ?", (t, len(name) + 1, name + "/", worker_id, t))
        n = cur.rowcount
        conn.execute("INSERT INTO workers (worker_id, name, pid, started_at, heartbeat_at, recovered_leases) "
                     "VALUES (?,?,?,?,?,?)", (worker_id, name, pid, t, t, n))
        return n


def worker_ready(conn, worker_id: str) -> None:
    with tx(conn):
        conn.execute("UPDATE workers SET ready_at=? WHERE worker_id=?", (now(), worker_id))


def worker_heartbeat(conn, worker_id: str, stopped: bool = False) -> None:
    with tx(conn):
        t = now()
        conn.execute("UPDATE workers SET heartbeat_at=?, stopped_at=? WHERE worker_id=?",
                     (t, t if stopped else None, worker_id))


# --------------------------------------------------------------------------
# reads
# --------------------------------------------------------------------------

def _rows(conn, sql, *args):
    return [dict(r) for r in conn.execute(sql, args)]


def get_job(conn, job_id: str, detail: bool = True) -> dict | None:
    r = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    if r is None:
        return None
    job = dict(r)
    job["request"] = json.loads(job.pop("request_json"))
    job["context"] = json.loads(job.pop("context_json"))
    job["active_step"] = job["lease_owner"] is not None and (job["lease_until"] or 0) > now()
    if detail:
        job["steps"] = _rows(conn, "SELECT step_key, step_name, attempt, worker_id, started_at, completed_at, output_json "
                                   "FROM step_results WHERE job_id=? ORDER BY step_key", job_id)
        for s in job["steps"]:
            s["output"] = json.loads(s.pop("output_json"))
        job["attempts"] = _rows(conn, "SELECT * FROM attempts WHERE job_id=? ORDER BY id", job_id)
        job["approvals"] = _rows(conn, "SELECT * FROM approvals WHERE job_id=? ORDER BY seq", job_id)
        job["events"] = _rows(conn, "SELECT * FROM events WHERE job_id=? ORDER BY received_at", job_id)
        job["transitions"] = _rows(conn, "SELECT * FROM transitions WHERE job_id=? ORDER BY id", job_id)
        job["calls"] = _rows(conn, "SELECT * FROM calls WHERE job_id=? ORDER BY id", job_id)
    return job


def stats(conn) -> dict:
    t = now()
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    by_status = {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status")}
    return {
        "at": t,
        "jobs_by_status": by_status,
        "runnable": q(f"SELECT COUNT(*) FROM jobs WHERE {RUNNABLE.replace(':now', '?')}", t, t, t),
        "active_steps": q("SELECT COUNT(*) FROM jobs WHERE lease_until > ?", t),
        "waiting_event": by_status.get(m.WAITING_EVENT, 0),
        "oldest_runnable_age_s": q(
            f"SELECT COALESCE(MAX(? - enqueued_at), 0) FROM jobs WHERE {RUNNABLE.replace(':now', '?')}", t, t, t, t),
        "active_by_tenant": {r[0]: r[1] for r in conn.execute(
            "SELECT tenant_id, COUNT(*) FROM jobs WHERE lease_until > ? GROUP BY tenant_id", (t,))},
        "outbox_pending": q("SELECT COUNT(*) FROM outbox WHERE published_at IS NULL"),
    }
