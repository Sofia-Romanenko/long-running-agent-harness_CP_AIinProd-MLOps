"""The report agent: step bodies, the decision step and the step context
(provider calls, call accounting and fault injection).

Step graph (each arrow is a committed step boundary):

    retrieve -> extract -> draft -> decide --call_tool--------> retrieve
                                      |----request_approval--> [WAITING_EVENT]
                                      |                          |-granted--> publish -> SUCCEEDED
                                      |                          '-rejected-> revise -> decide
                                      '----complete-----------> publish -> SUCCEEDED
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re

import httpx

from . import log
from .config import Config, RetryPolicy
from .db import now, tx
from .llm import parse_json_object, sim_latency
from .models import (Claim, Fail, Goto, PermanentError, StepResult, Succeed,
                     TransientError, WaitApproval)

L = log.get("agent")
MAX_RETRIEVALS = 2
MAX_REVISIONS = 3


def retry_policy(cfg: Config, step: str) -> RetryPolicy:
    p = copy.copy(cfg.retry)
    if step == "publish":
        p.timeout_s = cfg.publish_timeout_s * 3   # covers the HTTP timeout of one attempt
        p.max_attempts = max(p.max_attempts, 5)   # idempotent: safe to retry more
    elif step == "retrieve":
        p.timeout_s = min(p.timeout_s, 20.0)
    return p


# --------------------------------------------------------------------------
# step context
# --------------------------------------------------------------------------

class StepContext:
    def __init__(self, worker, claim: Claim):
        self.w = worker
        self.cfg: Config = worker.cfg
        self.conn = worker.conn
        self.claim = claim
        self.req = claim.request
        self.ctx = claim.context
        self.faults = (self.req.get("faults") or {}) if self.cfg.allow_faults else {}
        self.sim = self.req.get("sim") or {}
        self.tokens = 0
        self._injected = False

    # ---- fault injection (tests / experiments only) ----
    def crash_if(self, point: str) -> None:
        for c in self.faults.get("crash", []):
            if (c.get("step") == self.claim.step_name and c.get("point") == point
                    and int(c.get("attempt", 1)) == self.claim.attempt
                    and c.get("step_key", self.claim.step_key) == self.claim.step_key):
                log.warn(L, "FAULT: worker crash injected", point=point)
                logging_flush()
                os._exit(137)

    async def _inject_errors(self) -> None:
        if self._injected:
            return
        self._injected = True
        step, a = self.claim.step_name, self.claim.attempt
        n = int((self.faults.get("transient") or {}).get(step, 0))
        if a <= n:
            raise TransientError(f"injected transient error (attempt {a}, first {n} attempts fail)")
        n = int((self.faults.get("permanent") or {}).get(step, 0))
        if a <= n:
            raise PermanentError(f"injected permanent error (attempt {a})")
        n = int((self.faults.get("hang") or {}).get(step, 0))
        if a <= n:
            await asyncio.sleep(3600)  # exceeds the step timeout

    # ---- call accounting ----
    def _call_start(self, kind: str, name: str, provider: str) -> int:
        with tx(self.conn):
            return self.conn.execute(
                "INSERT INTO calls (job_id, step_key, attempt, kind, name, provider, worker_id, started_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (self.claim.job_id, self.claim.step_key, self.claim.attempt, kind, name, provider,
                 self.claim.worker_id, now())).lastrowid

    def _call_end(self, cid: int, outcome: str, tin: int = 0, tout: int = 0, cost: float = 0.0) -> None:
        with tx(self.conn):
            self.conn.execute("UPDATE calls SET ended_at=?, outcome=?, input_tokens=?, output_tokens=?, cost_usd=? "
                              "WHERE id=?", (now(), outcome, tin, tout, cost, cid))
            if outcome == "ok":
                col = "llm_calls" if self.conn.execute("SELECT kind FROM calls WHERE id=?", (cid,)).fetchone()[0] == "llm" else "tool_calls"
                self.conn.execute(f"UPDATE jobs SET {col}={col}+1 WHERE job_id=?", (self.claim.job_id,))

    def _latency(self, kind: str) -> float:
        override = (self.sim.get("latency") or {}).get(self.claim.step_name)
        seed = self.sim.get("seed", self.claim.job_id)   # stable seed -> identical work across runs
        return sim_latency(self.claim.job_class, kind, self.cfg.time_scale, seed,
                           self.claim.step_key, self.claim.attempt, override=override)

    async def llm(self, name: str, system: str, prompt: str, sim_output: str, max_tokens: int = 2000):
        llm = self.w.llm
        cid = self._call_start("llm", name, llm.provider)
        log.info(L, "llm call started", call=name, provider=llm.provider)
        try:
            await self._inject_errors()
            resp = await llm.complete(system=system, prompt=prompt, max_tokens=max_tokens, step=name,
                                      sim_output=sim_output, latency_s=self._latency("llm"),
                                      mid_call=lambda: self.crash_if("during"))
        except BaseException as e:
            self._call_end(cid, "error" if isinstance(e, Exception) else "aborted")
            raise
        self._call_end(cid, "ok", resp.input_tokens, resp.output_tokens, resp.cost_usd)
        self.tokens += resp.input_tokens + resp.output_tokens
        return resp

    async def tool(self, name: str, fn, *args):
        cid = self._call_start("tool", name, "local")
        try:
            await self._inject_errors()
            lat = self._latency("tool")
            await asyncio.sleep(lat / 2)
            self.crash_if("during")
            await asyncio.sleep(lat / 2)
            out = fn(*args)
        except BaseException as e:
            self._call_end(cid, "error" if isinstance(e, Exception) else "aborted")
            raise
        self._call_end(cid, "ok")
        return out

    async def register_publication(self, body: dict) -> dict:
        cid = self._call_start("publish", "register_publication", "pubsvc")
        headers = {"Idempotency-Key": f"pub-{self.claim.job_id}"}
        if self.claim.attempt in (self.faults.get("drop_ack") or []):
            headers["X-Fault"] = "drop_ack"
        try:
            await self._inject_errors()
            r = await self.w.http.post(f"{self.cfg.pubsvc_url}/publications", json=body, headers=headers,
                                       timeout=self.cfg.publish_timeout_s)
        except httpx.TimeoutException as e:
            self._call_end(cid, "error")
            raise TransientError("publication acknowledgment not received (timeout); outcome uncertain, "
                                 "will retry with the same idempotency key") from e
        except httpx.TransportError as e:
            self._call_end(cid, "error")
            raise TransientError(f"publication service unreachable: {e!r}") from e
        except BaseException:
            self._call_end(cid, "error")
            raise
        if r.status_code >= 500 or r.status_code == 429:
            self._call_end(cid, "error")
            raise TransientError(f"publication service HTTP {r.status_code}")
        if r.status_code >= 400:
            self._call_end(cid, "error")
            raise PermanentError(f"publication rejected HTTP {r.status_code}: {r.text[:200]}")
        self._call_end(cid, "ok")
        return r.json()


def logging_flush():
    import logging
    for h in logging.getLogger().handlers:
        try:
            h.flush()
        except Exception:
            pass


# --------------------------------------------------------------------------
# document tool
# --------------------------------------------------------------------------

def search_documents(docs_dir: str, query: str, k: int, exclude: list[str]) -> list[dict]:
    terms = {t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2}
    scored = []
    for fn in sorted(os.listdir(docs_dir)):
        if not fn.endswith(".md") or fn in exclude:
            continue
        text = open(os.path.join(docs_dir, fn), encoding="utf-8").read()
        words = re.findall(r"[a-z0-9]+", text.lower())
        score = sum(words.count(t) for t in terms)
        scored.append((score, fn, text))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [{"doc_id": fn, "text": text, "score": s} for s, fn, text in scored[:k]]


# --------------------------------------------------------------------------
# steps
# --------------------------------------------------------------------------

async def step_retrieve(c: StepContext) -> StepResult:
    query = c.ctx.get("next_query") or c.req.get("topic", "")
    have = [d["doc_id"] for d in c.ctx.get("docs", [])]
    k = int(c.req.get("docs_per_retrieval", 4))
    found = await c.tool("search_documents", search_documents, c.cfg.docs_dir, query, k, have)
    docs = c.ctx.get("docs", []) + found
    return StepResult(
        output={"query": query, "doc_ids": [d["doc_id"] for d in found]},
        next=Goto("extract"),
        context_patch={"docs": docs, "retrievals": c.ctx.get("retrievals", 0) + 1, "next_query": None})


EXTRACT_SYSTEM = ("You extract facts for an operations report. Return a concise bullet list of concrete facts "
                  "(numbers, dates, causes, actions). Do not invent facts.")


async def step_extract(c: StepContext) -> StepResult:
    done = set(c.ctx.get("extracted_ids", []))
    new = [d for d in c.ctx.get("docs", []) if d["doc_id"] not in done]
    corpus = "\n\n".join(f"<doc id='{d['doc_id']}'>\n{d['text']}\n</doc>" for d in new)
    sim = "\n".join(f"- [{d['doc_id']}] {d['text'].splitlines()[1] if len(d['text'].splitlines()) > 1 else d['text']}"
                    for d in new)
    resp = await c.llm("extract", EXTRACT_SYSTEM, f"Topic: {c.req.get('topic')}\n\n{corpus}", sim, max_tokens=2000)
    facts = (c.ctx.get("facts", "") + "\n" + resp.text).strip()
    return StepResult(output={"facts_chars": len(resp.text), "docs": [d["doc_id"] for d in new]},
                      next=Goto("draft"), tokens=c.tokens,
                      context_patch={"facts": facts, "extracted_ids": sorted(done | {d["doc_id"] for d in new})})


DRAFT_SYSTEM = ("You write short, factual internal reports in Markdown: a title, a 2-3 sentence summary, "
                "key findings, and recommended actions. Use only the provided facts. At most 350 words.")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


async def step_draft(c: StepContext) -> StepResult:
    topic = c.req.get("topic", "")
    prompt = f"Topic: {topic}\n\nFacts:\n{c.ctx.get('facts', '')}"
    sim = f"# Report: {topic}\n\n## Key findings\n{c.ctx.get('facts', '')}\n\n## Actions\n- Follow up on open items."
    resp = await c.llm("draft", DRAFT_SYSTEM, prompt, sim, max_tokens=3000)
    return StepResult(output={"draft_hash": _hash(resp.text), "chars": len(resp.text)}, next=Goto("decide"),
                      tokens=c.tokens, context_patch={"draft": resp.text, "draft_hash": _hash(resp.text)})


DECIDE_SYSTEM = """You control a report-writing agent. Choose its next action.
Actions:
- "call_tool": retrieve more documents with a new search query (only if important information is missing).
- "request_approval": ask a human to approve the draft before publication.
- "complete": publish the draft now.
Reply with only a JSON object: {"action": "...", "query": "<search query if call_tool>", "reason": "<one sentence>"}"""


async def step_decide(c: StepContext) -> StepResult:
    retrievals = c.ctx.get("retrievals", 0)
    need_approval = bool(c.req.get("require_approval", False))
    prompt = (f"Topic: {c.req.get('topic')}\nRetrieval rounds used: {retrievals}/{MAX_RETRIEVALS}\n"
              f"Human approval required by policy: {need_approval}\n"
              f"Revisions so far: {c.ctx.get('revisions', 0)}\n\nCurrent draft:\n{c.ctx.get('draft', '')}")
    if c.sim.get("extra_research") and retrievals < MAX_RETRIEVALS:
        sim = json.dumps({"action": "call_tool", "query": c.req.get("topic", "") + " postmortem action items",
                          "reason": "need root causes"})
    elif need_approval:
        sim = json.dumps({"action": "request_approval", "reason": "policy requires approval"})
    else:
        sim = json.dumps({"action": "complete", "reason": "draft is complete"})
    resp = await c.llm("decide", DECIDE_SYSTEM, prompt, sim, max_tokens=400)
    choice = parse_json_object(resp.text)
    action = choice.get("action")
    if action not in ("call_tool", "request_approval", "complete"):
        raise TransientError(f"invalid action from model: {action!r}")
    chosen, override = action, None
    # harness guardrails bound the agent regardless of what the model chose
    if action == "call_tool" and retrievals >= MAX_RETRIEVALS:
        action, override = ("request_approval" if need_approval else "complete"), "retrieval budget exhausted"
    if action == "complete" and need_approval:
        action, override = "request_approval", "approval required by policy"
    out = {"model_choice": chosen, "action": action, "override": override, "reason": choice.get("reason")}
    if override:
        log.info(L, "decision overridden by guardrail", model_choice=chosen, action=action, why=override)
    if action == "call_tool":
        q = choice.get("query") or c.req.get("topic", "")
        return StepResult(out, Goto("retrieve"), {"next_query": q}, tokens=c.tokens)
    if action == "request_approval":
        return StepResult(out, WaitApproval(c.ctx.get("draft_hash", "")), tokens=c.tokens)
    return StepResult(out, Goto("publish"), tokens=c.tokens)


REVISE_SYSTEM = "You revise internal reports according to reviewer feedback. Return the full revised report in Markdown."


async def step_revise(c: StepContext) -> StepResult:
    revisions = c.ctx.get("revisions", 0)
    if revisions >= MAX_REVISIONS:
        return StepResult({"revisions": revisions}, Fail(f"draft rejected {revisions} times; revision limit reached"))
    fb = c.ctx.get("feedback", "")
    prompt = f"Reviewer feedback:\n{fb}\n\nFacts:\n{c.ctx.get('facts', '')}\n\nDraft:\n{c.ctx.get('draft', '')}"
    sim = c.ctx.get("draft", "") + f"\n\n> Revised after review: {fb}"
    resp = await c.llm("revise", REVISE_SYSTEM, prompt, sim, max_tokens=3000)
    return StepResult({"draft_hash": _hash(resp.text), "feedback": fb}, Goto("decide"),
                      {"draft": resp.text, "draft_hash": _hash(resp.text), "revisions": revisions + 1,
                       "feedback": None}, tokens=c.tokens)


async def step_publish(c: StepContext) -> StepResult:
    draft = c.ctx.get("draft", "")
    dh = c.ctx.get("draft_hash", _hash(draft))
    # 1) save the final report: an upsert keyed by job_id, so repeating it is harmless
    with tx(c.conn):
        c.conn.execute("INSERT INTO reports (job_id, draft_hash, content, saved_at) VALUES (?,?,?,?) "
                       "ON CONFLICT(job_id) DO UPDATE SET draft_hash=excluded.draft_hash, content=excluded.content",
                       (c.claim.job_id, dh, draft, now()))
    # 2) register the publication with the external service (idempotency key = job id)
    title = (draft.splitlines() or ["report"])[0].lstrip("# ").strip()[:120]
    pub = await c.register_publication({"job_id": c.claim.job_id, "tenant_id": c.claim.tenant_id,
                                        "title": title, "content_hash": dh,
                                        "report_uri": f"harness://reports/{c.claim.job_id}"})
    c.crash_if("after_call")
    return StepResult({"publication_id": pub["publication_id"], "duplicate": pub.get("duplicate", False)},
                      Succeed(), {"publication_id": pub["publication_id"]})


STEPS = {
    "retrieve": step_retrieve,
    "extract": step_extract,
    "draft": step_draft,
    "decide": step_decide,
    "revise": step_revise,
    "publish": step_publish,
}
