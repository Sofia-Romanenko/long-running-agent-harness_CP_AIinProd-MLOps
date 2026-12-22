"""Worker process: claims steps from the store, executes them under leases,
renews leases, notices cancellation/timeout, enforces deadlines and relays the
transactional outbox.

    python -m harness.worker --name w1
"""
from __future__ import annotations

import argparse
import asyncio
import os
import uuid

import httpx

from . import agent, db, log, store
from .config import Config
from .llm import make_llm
from .models import Claim, PermanentError, TransientError

L = log.get("worker")


class Worker:
    def __init__(self, cfg: Config, name: str = "w1", llm=None):
        self.cfg = cfg
        self.name = name
        self.worker_id = f"{name}/{uuid.uuid4().hex[:8]}"
        self.conn = None
        self.llm = llm or make_llm(cfg)
        self.http: httpx.AsyncClient | None = None
        self.active: dict[int, tuple[Claim, asyncio.Task]] = {}
        self.lost: dict[int, float] = {}       # attempt_row -> time the lease loss was observed
        self._stop = asyncio.Event()
        self.local_slots = cfg.max_active_steps

    # ------------------------------------------------------------------
    async def run(self, ready_cb=None) -> None:
        db.init(self.cfg.db_path)
        self.conn = db.connect(self.cfg.db_path)
        self.http = httpx.AsyncClient()
        recovered = store.register_worker(self.conn, self.worker_id, self.name, os.getpid())
        with log.bind(worker_id=self.worker_id):
            log.info(L, "worker started", recovered_leases=recovered, policy=self.cfg.policy,
                     max_active_steps=self.cfg.max_active_steps, llm=self.cfg.llm)
            store.worker_ready(self.conn, self.worker_id)
            if ready_cb:
                ready_cb(self)
            loops = [asyncio.create_task(c) for c in
                     (self._claim_loop(), self._heartbeat_loop(), self._sweep_loop(), self._outbox_loop())]
            await self._stop.wait()
            for t in loops:
                t.cancel()
            await self._drain()
            store.worker_heartbeat(self.conn, self.worker_id, stopped=True)
            await self.http.aclose()
            log.info(L, "worker stopped")
            self.conn.close()

    def stop(self) -> None:
        self._stop.set()

    async def _drain(self) -> None:
        """Graceful shutdown: give in-flight steps back without consuming an attempt."""
        for row, (claim, task) in list(self.active.items()):
            task.cancel()
        for row, (claim, task) in list(self.active.items()):
            try:
                await task
            except BaseException:
                pass
            store.abort_step(self.conn, claim, "released", "worker shutdown")

    # ------------------------------------------------------------------
    async def _claim_loop(self) -> None:
        while True:
            try:
                while len(self.active) < self.local_slots:
                    claim = store.claim_next(self.conn, self.cfg, self.worker_id,
                                             lambda s: agent.retry_policy(self.cfg, s).max_attempts)
                    if claim is None:
                        break
                    task = asyncio.create_task(self._execute(claim))
                    self.active[claim.attempt_row] = (claim, task)
            except Exception:
                L.exception("claim loop error")
            await asyncio.sleep(self.cfg.poll_s)

    async def _execute(self, claim: Claim) -> None:
        policy = agent.retry_policy(self.cfg, claim.step_name)
        with log.bind(job_id=claim.job_id, tenant_id=claim.tenant_id, step=claim.step_key,
                      attempt=claim.attempt, worker_id=self.worker_id):
            log.info(L, "step started", max_attempts=policy.max_attempts, timeout_s=policy.timeout_s)
            ctx = agent.StepContext(self, claim)
            try:
                ctx.crash_if("before")
                result = await asyncio.wait_for(agent.STEPS[claim.step_name](ctx), timeout=policy.timeout_s)
                ctx.crash_if("before_commit")
                outcome = store.complete_step(self.conn, self.cfg, claim, result)
                log.info(L, "step finished", outcome=outcome, next=type(result.next).__name__,
                         duration_s=round(db.now() - claim.claimed_at, 4))
                ctx.crash_if("after_commit")
            except asyncio.CancelledError:
                # lease lost (job cancelled / timed out / fenced) or shutdown
                if claim.attempt_row in self.lost:
                    stopped = db.now()
                    store.abort_step(self.conn, claim, "aborted",
                                     f"lease lost; step aborted {stopped - self.lost.pop(claim.attempt_row):.3f}s after detection")
                    log.info(L, "step aborted after lease loss")
                else:
                    raise
            except asyncio.TimeoutError:
                self._fail(claim, policy, f"step timed out after {policy.timeout_s}s", True)
            except TransientError as e:
                self._fail(claim, policy, str(e), True)
            except PermanentError as e:
                self._fail(claim, policy, str(e), False)
            except Exception as e:  # unknown errors are treated as transient (bounded by max_attempts)
                L.exception("unexpected step error")
                self._fail(claim, policy, f"{type(e).__name__}: {e}", True)
            finally:
                self.active.pop(claim.attempt_row, None)

    def _fail(self, claim: Claim, policy, error: str, transient: bool) -> None:
        backoff = policy.backoff(claim.attempt)
        outcome = store.fail_step(self.conn, self.cfg, claim, error, transient, policy.max_attempts, backoff)
        log.warn(L, "step failed", error=error, transient=transient, outcome=outcome)

    # ------------------------------------------------------------------
    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.heartbeat_s)
            try:
                store.worker_heartbeat(self.conn, self.worker_id)
                for row, (claim, task) in list(self.active.items()):
                    if not store.renew_lease(self.conn, self.cfg, claim):
                        if row not in self.lost:
                            self.lost[row] = db.now()
                            with log.bind(job_id=claim.job_id, step=claim.step_key, attempt=claim.attempt):
                                log.info(L, "lease lost (job cancelled, timed out or fenced); aborting step")
                            task.cancel()
            except Exception:
                L.exception("heartbeat error")

    async def _sweep_loop(self) -> None:
        while True:
            await asyncio.sleep(self.cfg.sweep_s)
            try:
                store.sweep_deadlines(self.conn)
            except Exception:
                L.exception("sweep error")
            # a cancelled/timed-out job whose step runs here: react without waiting for the heartbeat
            try:
                for row, (claim, task) in list(self.active.items()):
                    st = self.conn.execute("SELECT status, lease_epoch FROM jobs WHERE job_id=?",
                                           (claim.job_id,)).fetchone()
                    if (st["status"] in ("CANCELLED", "TIMED_OUT", "FAILED") or st["lease_epoch"] != claim.epoch) \
                            and row not in self.lost:
                        self.lost[row] = db.now()
                        with log.bind(job_id=claim.job_id, step=claim.step_key, attempt=claim.attempt):
                            log.info(L, "job no longer runnable; aborting step", status=st["status"])
                        task.cancel()
            except Exception:
                L.exception("abort check error")

    async def _outbox_loop(self) -> None:
        """Relay outbox messages at least once; the receiver deduplicates by msg_id."""
        while True:
            await asyncio.sleep(max(self.cfg.poll_s * 4, 0.2))
            try:
                rows = self.conn.execute("SELECT * FROM outbox WHERE published_at IS NULL ORDER BY id LIMIT 50").fetchall()
                for r in rows:
                    try:
                        resp = await self.http.post(f"{self.cfg.pubsvc_url}/notifications", timeout=2.0, json={
                            "msg_id": r["msg_id"], "topic": r["topic"], "job_id": r["job_id"],
                            "payload": r["payload_json"]})
                        ok = resp.status_code < 300
                    except httpx.HTTPError:
                        ok = False
                    with db.tx(self.conn):
                        self.conn.execute("UPDATE outbox SET attempts=attempts+1, published_at=? WHERE id=?",
                                          (db.now() if ok else None, r["id"]))
                    if not ok:
                        break
            except Exception:
                L.exception("outbox relay error")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default=os.environ.get("HARNESS_WORKER_NAME", "w1"))
    ap.add_argument("--log-dir", default=os.environ.get("HARNESS_LOG_DIR", "var/logs"))
    args = ap.parse_args()
    cfg = Config.from_env()
    log.setup(f"worker-{args.name}", args.log_dir)
    w = Worker(cfg, args.name)
    try:
        asyncio.run(w.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
