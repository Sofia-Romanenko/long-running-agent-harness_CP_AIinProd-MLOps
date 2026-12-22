"""Fast, in-process checks of the store guarantees (no worker processes)."""
import threading
import time

import pytest

from harness import db, store
from harness import models as m

MAXA = lambda step: 3  # noqa: E731


def mk(conn, cfg, key, tenant="alice", **kw):
    req = {"tenant_id": tenant, "idempotency_key": key, "topic": "t", **kw}
    return store.create_job(conn, cfg, req)


def result(next_, **out):
    return m.StepResult(output=out, next=next_)


def drive_to_waiting(conn, cfg, job_id):
    """Run steps synthetically until the job waits for approval."""
    for nxt in (m.Goto("extract"), m.Goto("draft"), m.Goto("decide"), m.WaitApproval("h1")):
        c = store.claim_next(conn, cfg, "w/1", MAXA)
        assert c.job_id == job_id
        assert store.complete_step(conn, cfg, c, result(nxt)) == "committed"
    job = store.get_job(conn, job_id)
    assert job["status"] == m.WAITING_EVENT
    return job["waiting_approval_id"]


def audit_ok(conn):
    """Every recorded transition is allowed and no terminal state has an outgoing edge."""
    rows = conn.execute("SELECT job_id, from_status, to_status FROM transitions ORDER BY id").fetchall()
    for r in rows:
        assert r["to_status"] in m.ALLOWED[r["from_status"]], dict(r)
    return len(rows)


# ---------------------------------------------------------------- idempotency

def test_same_idempotency_key_returns_same_job(conn, cfg):
    j1, c1 = mk(conn, cfg, "k")
    j2, c2 = mk(conn, cfg, "k")
    assert c1 and not c2 and j1["job_id"] == j2["job_id"]
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_same_key_different_request_conflicts(conn, cfg):
    mk(conn, cfg, "k")
    with pytest.raises(m.IdempotencyConflict):
        mk(conn, cfg, "k", topic="other")


def test_concurrent_creates_with_same_key_create_one_job(cfg):
    ids, errors = [], []

    def go():
        c = db.connect(cfg.db_path)
        try:
            ids.append(mk(c, cfg, "race")[0]["job_id"])
        except Exception as e:  # pragma: no cover
            errors.append(e)
        finally:
            c.close()

    ts = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors and len(set(ids)) == 1


def test_admission_limit_rejects_observably(conn, cfg):
    cfg.max_queued_per_tenant = 3
    for i in range(3):
        mk(conn, cfg, f"k{i}")
    with pytest.raises(m.AdmissionRejected):
        mk(conn, cfg, "k3")
    rej = conn.execute("SELECT COUNT(*) FROM admissions WHERE outcome='rejected'").fetchone()[0]
    assert rej == 1
    mk(conn, cfg, "b0", tenant="bob")  # other tenants are still admitted


@pytest.mark.parametrize("limit", ["global", "tenant"])
def test_waiting_jobs_count_towards_admission_limit(conn, cfg, limit):
    cfg.max_active_steps = 1
    cfg.max_queued_jobs = 2 if limit == "global" else 50
    cfg.max_queued_per_tenant = 2 if limit == "tenant" else 0

    waiting = []
    for key in ("first", "second"):
        job, _ = mk(conn, cfg, key, require_approval=True)
        aid = drive_to_waiting(conn, cfg, job["job_id"])
        waiting.append((job["job_id"], aid))

    # Waiting frees execution capacity, not admission capacity.
    assert store.stats(conn)["active_steps"] == 0
    assert store.stats(conn)["waiting_event"] == 2
    with pytest.raises(m.AdmissionRejected, match=f"{limit} .*limit reached"):
        mk(conn, cfg, "overflow")

    # Idempotent replays remain valid even when admission is full.
    same, created = mk(conn, cfg, "first", require_approval=True)
    assert not created and same["job_id"] == waiting[0][0]

    # Approving both jobs consumes no additional admission capacity.
    for i, (job_id, approval_id) in enumerate(waiting):
        reply = store.submit_event(conn, cfg, {
            "event_id": f"approve-{i}", "job_id": job_id,
            "type": m.EV_APPROVAL_GRANTED, "payload": {"approval_id": approval_id},
        })
        assert reply["outcome"] == "applied"
    assert store.stats(conn)["jobs_by_status"] == {m.RUNNING: 2}
    with pytest.raises(m.AdmissionRejected):
        mk(conn, cfg, "overflow-again")

    # Only a terminal transition releases admission capacity.
    claim = store.claim_next(conn, cfg, "w/1", MAXA)
    assert claim.step_name == "publish"
    assert store.claim_next(conn, cfg, "w/1", MAXA) is None
    assert store.complete_step(conn, cfg, claim, result(m.Succeed())) == "committed"
    _, created = mk(conn, cfg, "replacement")
    assert created


# ---------------------------------------------------------------- events

@pytest.mark.parametrize("max_steps,token_budget,reason", [
    (4, 100, "step budget exhausted"),
    (12, 10, "token budget exhausted"),
])
def test_approval_request_cannot_bypass_job_budget(conn, cfg, max_steps, token_budget, reason):
    job, _ = mk(conn, cfg, "budget", require_approval=True,
                max_steps=max_steps, token_budget=token_budget)
    for nxt, tokens in [(m.Goto("extract"), 0), (m.Goto("draft"), 3),
                        (m.Goto("decide"), 4), (m.WaitApproval("h1"), 4)]:
        claim = store.claim_next(conn, cfg, "w/1", MAXA)
        assert claim is not None
        assert store.complete_step(conn, cfg, claim, m.StepResult({}, nxt, tokens=tokens)) == "committed"
    done = store.get_job(conn, job["job_id"])
    assert done["status"] == m.FAILED
    assert reason in done["terminal_reason"]
    assert not done["approvals"]
    assert store.claim_next(conn, cfg, "w/1", MAXA) is None


@pytest.mark.parametrize("event_type", [m.EV_APPROVAL_GRANTED, m.EV_APPROVAL_REJECTED])
def test_exact_token_budget_allows_publish_but_not_revision(conn, cfg, event_type):
    job, _ = mk(conn, cfg, "exact", require_approval=True, max_steps=5, token_budget=10)
    for nxt, tokens in [(m.Goto("extract"), 0), (m.Goto("draft"), 3),
                        (m.Goto("decide"), 4), (m.WaitApproval("h1"), 3)]:
        claim = store.claim_next(conn, cfg, "w/1", MAXA)
        assert store.complete_step(conn, cfg, claim, m.StepResult({}, nxt, tokens=tokens)) == "committed"
    waiting = store.get_job(conn, job["job_id"])
    assert waiting["status"] == m.WAITING_EVENT and waiting["tokens_used"] == 10
    reply = store.submit_event(conn, cfg, {"event_id": "review", "job_id": job["job_id"],
                                         "type": event_type, "payload": {"approval_id": waiting["waiting_approval_id"]}})
    assert reply["outcome"] == "applied"
    if event_type == m.EV_APPROVAL_GRANTED:
        claim = store.claim_next(conn, cfg, "w/1", MAXA)
        assert claim.step_name == "publish"
        store.complete_step(conn, cfg, claim, result(m.Succeed()))
        done = store.get_job(conn, job["job_id"])
        assert (done["status"], done["step_seq"], done["tokens_used"]) == (m.SUCCEEDED, 5, 10)
    else:
        done = store.get_job(conn, job["job_id"])
        assert done["status"] == m.FAILED
        assert "token budget exhausted" in done["terminal_reason"]
        assert store.claim_next(conn, cfg, "w/1", MAXA) is None


def record_llm_response(conn, claim, tin, tout):
    with db.tx(conn):
        cid = conn.execute(
            "INSERT INTO calls (job_id, step_key, attempt, kind, name, provider, worker_id, started_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (claim.job_id, claim.step_key, claim.attempt, "llm", claim.step_name, "sim", claim.worker_id, db.now())
        ).lastrowid
    store.record_call_end(conn, cid, "ok", tin, tout)
    return cid


def test_confirmed_usage_survives_retry_and_is_not_double_counted(conn, cfg):
    job, _ = mk(conn, cfg, "retry", token_budget=20)
    store.complete_step(conn, cfg, store.claim_next(conn, cfg, "w/1", MAXA), result(m.Goto("extract")))
    claim = store.claim_next(conn, cfg, "w/1", MAXA)
    cid = record_llm_response(conn, claim, 4, 3)
    store.record_call_end(conn, cid, "ok", 4, 3)  # repeated accounting is idempotent
    assert store.fail_step(conn, cfg, claim, "malformed model output", True, 3, 0).startswith("retry")
    retry = store.claim_next(conn, cfg, "w/1", MAXA)
    assert retry.attempt == 2
    record_llm_response(conn, retry, 5, 3)
    store.complete_step(conn, cfg, retry, result(m.Goto("draft")))
    current = store.get_job(conn, job["job_id"])
    assert current["tokens_used"] == 15 and current["llm_calls"] == 2


@pytest.mark.parametrize("recover", [False, True])
def test_exhausted_call_budget_blocks_retry_and_recovery(conn, cfg, recover):
    job, _ = mk(conn, cfg, "exhausted", token_budget=10)
    store.complete_step(conn, cfg, store.claim_next(conn, cfg, "w/1", MAXA), result(m.Goto("extract")))
    claim = store.claim_next(conn, cfg, "w/1", MAXA)
    record_llm_response(conn, claim, 8, 2)
    if recover:
        # A worker dies after the provider response was durably recorded.
        assert store.register_worker(conn, "w/2", "w", 2) == 1
    else:
        # The response was received but validation failed, so it was not committed.
        assert store.fail_step(conn, cfg, claim, "malformed output", True, 3, 0) == "failed"
    assert store.claim_next(conn, cfg, "w/2", MAXA) is None
    done = store.get_job(conn, job["job_id"])
    assert done["status"] == m.FAILED and done["tokens_used"] == 10
    assert "token budget exhausted" in done["terminal_reason"]
    assert len(done["attempts"]) == 2


def test_approval_dedup_and_correlation(conn, cfg):
    job, _ = mk(conn, cfg, "k", require_approval=True)
    aid = drive_to_waiting(conn, cfg, job["job_id"])
    ev = {"event_id": "e1", "job_id": job["job_id"], "type": m.EV_APPROVAL_GRANTED, "payload": {"approval_id": aid}}
    assert store.submit_event(conn, cfg, ev)["outcome"] == "applied"
    again = store.submit_event(conn, cfg, ev)
    assert again["duplicate"] and again["outcome"] == "applied"
    # a different event for the same approval is stale; a wrong approval id is uncorrelated
    r = store.submit_event(conn, cfg, {**ev, "event_id": "e2", "type": m.EV_APPROVAL_REJECTED})
    assert r["outcome"] == "stale"
    r = store.submit_event(conn, cfg, {**ev, "event_id": "e3", "payload": {"approval_id": "nope"}})
    assert r["outcome"] == "unknown_correlation"
    trans = conn.execute("SELECT COUNT(*) FROM transitions WHERE to_status='RUNNING' AND from_status='WAITING_EVENT'").fetchone()[0]
    assert trans == 1
    assert store.get_job(conn, job["job_id"])["next_step"] == "publish"


def test_approval_while_running_is_invalid_state(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    r = store.submit_event(conn, cfg, {"event_id": "e", "job_id": job["job_id"], "type": m.EV_APPROVAL_GRANTED,
                                       "payload": {"approval_id": "apr_x"}})
    assert r["outcome"] == "unknown_correlation"


def test_rejection_leads_to_revision_with_new_approval_id(conn, cfg):
    job, _ = mk(conn, cfg, "k", require_approval=True)
    aid = drive_to_waiting(conn, cfg, job["job_id"])
    store.submit_event(conn, cfg, {"event_id": "r1", "job_id": job["job_id"], "type": m.EV_APPROVAL_REJECTED,
                                   "payload": {"approval_id": aid, "comment": "shorter"}})
    j = store.get_job(conn, job["job_id"])
    assert j["next_step"] == "revise" and j["context"]["feedback"] == "shorter"
    for nxt in (m.Goto("decide"), m.WaitApproval("h2")):
        c = store.claim_next(conn, cfg, "w/1", MAXA)
        store.complete_step(conn, cfg, c, result(nxt))
    j = store.get_job(conn, job["job_id"])
    assert j["waiting_approval_id"] != aid
    # the response to the old request is stale
    r = store.submit_event(conn, cfg, {"event_id": "g-old", "job_id": job["job_id"], "type": m.EV_APPROVAL_GRANTED,
                                       "payload": {"approval_id": aid}})
    assert r["outcome"] == "stale"


# ---------------------------------------------------------------- cancellation / terminal states

def test_cancel_queued_waiting_running(conn, cfg):
    q, _ = mk(conn, cfg, "q")
    assert store.submit_event(conn, cfg, {"event_id": "c1", "job_id": q["job_id"], "type": m.EV_CANCEL})["outcome"] == "applied"
    w, _ = mk(conn, cfg, "w", require_approval=True)
    aid = drive_to_waiting(conn, cfg, w["job_id"])
    assert store.submit_event(conn, cfg, {"event_id": "c2", "job_id": w["job_id"], "type": m.EV_CANCEL})["outcome"] == "applied"
    # late approval after cancellation does not change the terminal state
    r = store.submit_event(conn, cfg, {"event_id": "g", "job_id": w["job_id"], "type": m.EV_APPROVAL_GRANTED,
                                       "payload": {"approval_id": aid}})
    assert r["outcome"] == "late" and r["job_status"] == m.CANCELLED
    r_, _ = mk(conn, cfg, "r")
    c = store.claim_next(conn, cfg, "w/1", MAXA)
    assert c.job_id == r_["job_id"]
    store.submit_event(conn, cfg, {"event_id": "c3", "job_id": r_["job_id"], "type": m.EV_CANCEL})
    assert not store.renew_lease(conn, cfg, c)                       # worker learns on heartbeat
    assert store.complete_step(conn, cfg, c, result(m.Goto("extract"))).startswith("discarded")
    assert store.get_job(conn, r_["job_id"])["status"] == m.CANCELLED
    assert conn.execute("SELECT COUNT(*) FROM step_results WHERE job_id=?", (r_["job_id"],)).fetchone()[0] == 0
    audit_ok(conn)


def test_cancel_rejected_during_publish_commit_phase(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    for nxt in (m.Goto("extract"), m.Goto("draft"), m.Goto("decide"), m.Goto("publish")):
        store.complete_step(conn, cfg, store.claim_next(conn, cfg, "w/1", MAXA), result(nxt))
    c = store.claim_next(conn, cfg, "w/1", MAXA)
    assert c.step_name == "publish"
    r = store.submit_event(conn, cfg, {"event_id": "c", "job_id": job["job_id"], "type": m.EV_CANCEL})
    assert r["outcome"] == "rejected"
    assert store.complete_step(conn, cfg, c, result(m.Succeed())) == "committed"
    assert store.get_job(conn, job["job_id"])["status"] == m.SUCCEEDED


def test_terminal_state_is_final(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    store.submit_event(conn, cfg, {"event_id": "c", "job_id": job["job_id"], "type": m.EV_CANCEL})
    for i in range(3):
        r = store.submit_event(conn, cfg, {"event_id": f"x{i}", "job_id": job["job_id"], "type": m.EV_CANCEL})
        assert r["outcome"] == "late"
    assert store.sweep_deadlines(conn) == 0
    n = conn.execute("SELECT COUNT(*) FROM transitions WHERE job_id=? AND from_status='CANCELLED'",
                     (job["job_id"],)).fetchone()[0]
    assert n == 0 and audit_ok(conn) == 2


# ---------------------------------------------------------------- deadlines

def test_deadline_in_queue_and_while_waiting(conn, cfg):
    w, _ = mk(conn, cfg, "w", deadline_s=0.6, require_approval=True)
    aid = drive_to_waiting(conn, cfg, w["job_id"])
    q, _ = mk(conn, cfg, "q", deadline_s=0.2)
    time.sleep(0.7)
    assert store.claim_next(conn, cfg, "w/1", MAXA) is None           # expired jobs are never claimed
    # approval arriving after the deadline but before any sweep: the deadline wins
    r = store.submit_event(conn, cfg, {"event_id": "g", "job_id": w["job_id"], "type": m.EV_APPROVAL_GRANTED,
                                       "payload": {"approval_id": aid}})
    assert r["outcome"] == "late" and r["job_status"] == m.TIMED_OUT
    store.sweep_deadlines(conn)
    assert store.get_job(conn, q["job_id"])["status"] == m.TIMED_OUT
    assert store.get_job(conn, w["job_id"])["approvals"][0]["status"] == "expired"


def test_step_completing_after_deadline_is_discarded(conn, cfg):
    job, _ = mk(conn, cfg, "k", deadline_s=0.3)
    c = store.claim_next(conn, cfg, "w/1", MAXA)
    time.sleep(0.4)
    assert store.complete_step(conn, cfg, c, result(m.Goto("extract"))).startswith("discarded")
    assert store.get_job(conn, job["job_id"])["status"] == m.TIMED_OUT


# ---------------------------------------------------------------- leases, recovery, retries

def test_expired_lease_is_reclaimed_and_old_holder_fenced(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    old = store.claim_next(conn, cfg, "dead/1", MAXA)
    time.sleep(cfg.lease_ttl_s + 0.1)
    new = store.claim_next(conn, cfg, "w/2", MAXA)
    assert new.job_id == job["job_id"] and new.attempt == 2 and new.epoch == old.epoch + 1
    assert store.complete_step(conn, cfg, old, result(m.Goto("extract"))).startswith("discarded")
    assert store.complete_step(conn, cfg, new, result(m.Goto("extract"))) == "committed"
    outcomes = [a["outcome"] for a in store.get_job(conn, job["job_id"])["attempts"]]
    assert outcomes == ["discarded", "ok"]  # the lost attempt was later discarded when its result arrived


def test_crash_loop_is_bounded(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    for _ in range(3):
        assert store.claim_next(conn, cfg, "w/1", MAXA) is not None
        time.sleep(cfg.lease_ttl_s + 0.05)
    assert store.claim_next(conn, cfg, "w/1", MAXA) is None
    j = store.get_job(conn, job["job_id"])
    assert j["status"] == m.FAILED and "exhausted 3 attempts" in j["terminal_reason"]


def test_transient_retries_then_terminal_failure(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    for i in range(1, 4):
        c = None
        end = time.time() + 2
        while c is None and time.time() < end:   # wait out the back-off timer
            c = store.claim_next(conn, cfg, "w/1", MAXA)
            time.sleep(0.01)
        assert c.attempt == i
        store.fail_step(conn, cfg, c, "HTTP 503", True, 3, 0.05 * i)
    j = store.get_job(conn, job["job_id"])
    assert j["status"] == m.FAILED and "retries exhausted" in j["terminal_reason"] and "HTTP 503" in j["terminal_reason"]


def test_permanent_error_fails_immediately(conn, cfg):
    job, _ = mk(conn, cfg, "k")
    c = store.claim_next(conn, cfg, "w/1", MAXA)
    store.fail_step(conn, cfg, c, "HTTP 400", False, 3, 0.1)
    assert store.get_job(conn, job["job_id"])["status"] == m.FAILED


def test_worker_restart_expires_own_old_leases(conn, cfg):
    cfg.lease_ttl_s = 60
    mk(conn, cfg, "k")
    store.register_worker(conn, "w1/aaaa", "w1", 1)
    store.claim_next(conn, cfg, "w1/aaaa", MAXA)
    assert store.claim_next(conn, cfg, "w1/bbbb", MAXA) is None       # lease still valid
    assert store.register_worker(conn, "w1/bbbb", "w1", 2) == 1        # new incarnation of w1
    c = store.claim_next(conn, cfg, "w1/bbbb", MAXA)
    assert c is not None and c.attempt == 2


# ---------------------------------------------------------------- workload control

def test_global_and_per_tenant_concurrency_limits(conn, cfg):
    for t in ("a", "b", "c"):
        for i in range(5):
            mk(conn, cfg, f"{t}{i}", tenant=t)
    claims = []
    while (c := store.claim_next(conn, cfg, "w/1", MAXA)) is not None:
        claims.append(c)
    assert len(claims) == cfg.max_active_steps
    per = {}
    for c in claims:
        per[c.tenant_id] = per.get(c.tenant_id, 0) + 1
    assert max(per.values()) <= cfg.max_active_per_tenant
    assert len(per) == 3  # fair policy spreads the slots


def test_waiting_jobs_hold_no_slot(conn, cfg):
    cfg.max_active_steps = 1
    w, _ = mk(conn, cfg, "w", require_approval=True)
    drive_to_waiting(conn, cfg, w["job_id"])
    mk(conn, cfg, "other", tenant="bob")
    assert store.claim_next(conn, cfg, "w/1", MAXA).tenant_id == "bob"


def test_fair_policy_serves_light_tenant_before_heavy_backlog(conn, cfg):
    cfg.max_active_per_tenant = 0
    for i in range(20):
        mk(conn, cfg, f"h{i}", tenant="heavy")
    mk(conn, cfg, "l0", tenant="light")
    order = []
    for _ in range(4):
        c = store.claim_next(conn, cfg, "w/1", MAXA)
        order.append(c.tenant_id)
        store.complete_step(conn, cfg, c, result(m.Goto("extract")))
    assert "light" in order[:2]


def test_fifo_policy_serves_in_arrival_order(conn, cfg):
    cfg.policy, cfg.max_active_per_tenant = "fifo", 0
    for i in range(6):
        mk(conn, cfg, f"h{i}", tenant="heavy")
    mk(conn, cfg, "l0", tenant="light")
    tenants = [store.claim_next(conn, cfg, "w/1", MAXA).tenant_id for _ in range(4)]
    assert tenants == ["heavy"] * 4


def test_aging_lets_low_priority_job_overtake(conn, cfg):
    cfg.aging_s = 0.1
    old, _ = mk(conn, cfg, "old", priority=0)
    time.sleep(0.35)
    mk(conn, cfg, "new", priority=2)
    assert store.claim_next(conn, cfg, "w/1", MAXA).job_id == old["job_id"]


def test_fifo_with_cap_skips_saturated_tenant(conn, cfg):
    cfg.policy, cfg.max_active_per_tenant = "fifo", 3
    for i in range(6):
        mk(conn, cfg, f"h{i}", tenant="heavy")
    mk(conn, cfg, "l0", tenant="light")
    tenants = [store.claim_next(conn, cfg, "w/1", MAXA).tenant_id for _ in range(4)]
    assert tenants == ["heavy", "heavy", "heavy", "light"]
    assert store.claim_next(conn, cfg, "w/1", MAXA) is None
