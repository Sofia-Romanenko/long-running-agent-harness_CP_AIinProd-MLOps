"""State model, error taxonomy and step outcomes."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

QUEUED = "QUEUED"
RUNNING = "RUNNING"
WAITING_EVENT = "WAITING_EVENT"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
TIMED_OUT = "TIMED_OUT"

TERMINAL = frozenset({SUCCEEDED, FAILED, CANCELLED, TIMED_OUT})
ACTIVE = frozenset({QUEUED, RUNNING})          # need an execution slot eventually

# Allowed job-status transitions. RUNNING -> RUNNING (step to step) is not a
# status change and is not listed. Terminal states have no outgoing edges.
ALLOWED = {
    None: {QUEUED},
    QUEUED: {RUNNING, CANCELLED, TIMED_OUT, FAILED},
    RUNNING: {WAITING_EVENT, SUCCEEDED, FAILED, CANCELLED, TIMED_OUT},
    WAITING_EVENT: {RUNNING, CANCELLED, TIMED_OUT, FAILED},
    SUCCEEDED: set(),
    FAILED: set(),
    CANCELLED: set(),
    TIMED_OUT: set(),
}

# Event types accepted on POST /jobs/{id}/events
EV_APPROVAL_GRANTED = "approval.granted"
EV_APPROVAL_REJECTED = "approval.rejected"
EV_CANCEL = "job.cancel"
EVENT_TYPES = frozenset({EV_APPROVAL_GRANTED, EV_APPROVAL_REJECTED, EV_CANCEL})


class InvalidTransition(Exception):
    pass


class StepError(Exception):
    """Base class for errors raised by a step body."""


class TransientError(StepError):
    """Retryable: timeouts, 429/5xx, connection errors, lost acknowledgments,
    malformed model output that may differ on a retry."""


class PermanentError(StepError):
    """Not retryable: invalid input, 4xx other than 408/429, refusals,
    budget violations."""


class AdmissionRejected(Exception):
    def __init__(self, reason: str, retry_after_s: float):
        super().__init__(reason)
        self.reason = reason
        self.retry_after_s = retry_after_s


class IdempotencyConflict(Exception):
    pass


# ---- step outcomes -------------------------------------------------------

@dataclass
class Goto:
    step: str


@dataclass
class WaitApproval:
    draft_hash: str


@dataclass
class Succeed:
    pass


@dataclass
class Fail:
    reason: str


@dataclass
class StepResult:
    output: dict[str, Any]                       # persisted in step_results
    next: Goto | WaitApproval | Succeed | Fail
    context_patch: dict[str, Any] = field(default_factory=dict)  # merged into job context
    tokens: int = 0  # additional unlogged usage (normally zero; provider calls are recorded separately)


@dataclass
class Claim:
    job_id: str
    tenant_id: str
    job_class: str
    step_name: str
    step_key: str
    attempt: int
    epoch: int
    worker_id: str
    attempt_row: int
    claimed_at: float
    request: dict
    context: dict
    estimated_cost_s: float
