"""Runtime configuration. Every value has a documented default and can be
overridden with an environment variable of the same name prefixed HARNESS_.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field, fields

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env_file(path: str = os.path.join(ROOT, ".env")) -> None:
    """Set variables from a KEY=VALUE file. Variables that are already set win;
    empty values are skipped. Only the scripts for manual use call this, so
    tests and experiments never pick up a local .env (or its API key).
    """
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            key, value = key.strip(), value.strip().strip("\"'")
            if value and not key.startswith("#"):
                os.environ.setdefault(key, value)


def _env(name: str, default, cast=None):
    raw = os.environ.get(f"HARNESS_{name}")
    if raw is None:
        return default
    cast = cast or type(default)
    if cast is bool:
        return raw.lower() in ("1", "true", "yes", "on")
    return cast(raw)


@dataclass
class RetryPolicy:
    max_attempts: int = 4          # total attempts including the first one
    initial_backoff_s: float = 0.5
    multiplier: float = 2.0
    max_backoff_s: float = 8.0
    timeout_s: float = 30.0        # per-attempt timeout of the step body

    def backoff(self, attempt: int) -> float:
        """Delay before attempt `attempt + 1` (attempt is 1-based)."""
        return min(self.max_backoff_s, self.initial_backoff_s * self.multiplier ** (attempt - 1))


@dataclass
class Config:
    db_path: str = "var/harness.db"
    # --- leases / recovery ---
    lease_ttl_s: float = 6.0           # a step lease expires if not renewed
    heartbeat_s: float = 1.0           # lease renewal + cancellation check interval
    poll_s: float = 0.05               # idle poll interval for runnable work
    sweep_s: float = 0.25              # deadline / timer sweep interval
    # --- workload control ---
    max_active_steps: int = 4          # global concurrently executing steps (all workers)
    max_active_per_tenant: int = 3     # concurrently executing steps per tenant (0 = no cap)
    max_queued_jobs: int = 200         # admitted-but-unfinished jobs that need a slot (excl. WAITING_EVENT)
    max_queued_per_tenant: int = 100
    policy: str = "fair"               # "fair" (weighted fair + aging) or "fifo"
    aging_s: float = 10.0              # +1 effective priority per aging_s seconds of waiting
    # --- job defaults ---
    default_deadline_s: float = 600.0
    default_priority: int = 0
    default_max_steps: int = 12
    default_token_budget: int = 40000
    # --- agent / providers ---
    llm: str = "sim"                   # "sim" or "anthropic"
    llm_model: str = "claude-opus-5-5"
    time_scale: float = 1.0            # multiplies all simulated latencies
    pubsvc_url: str = "http://127.0.0.1:8081"
    publish_timeout_s: float = 2.0
    allow_faults: bool = True          # accept per-job fault plans (tests / experiments)
    docs_dir: str = "data/docs"
    tenant_weights: str = ""          # e.g. "alice=2,bob=1" (default weight 1)
    retry: RetryPolicy = field(default_factory=RetryPolicy)

    @classmethod
    def from_env(cls, **overrides) -> "Config":
        cfg = cls()
        for f in fields(cls):
            if f.name == "retry":
                continue
            setattr(cfg, f.name, _env(f.name.upper(), getattr(cfg, f.name)))
        r = cfg.retry
        r.max_attempts = _env("RETRY_MAX_ATTEMPTS", r.max_attempts)
        r.initial_backoff_s = _env("RETRY_INITIAL_BACKOFF_S", r.initial_backoff_s)
        r.multiplier = _env("RETRY_MULTIPLIER", r.multiplier)
        r.max_backoff_s = _env("RETRY_MAX_BACKOFF_S", r.max_backoff_s)
        r.timeout_s = _env("RETRY_TIMEOUT_S", r.timeout_s)
        for k, v in overrides.items():
            setattr(cfg, k, v)
        return cfg
