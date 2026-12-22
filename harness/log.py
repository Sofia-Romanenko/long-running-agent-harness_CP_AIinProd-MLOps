"""Structured JSON-lines logging. Every record carries the correlation fields
job_id, step, attempt, event_id and worker_id when they are known, taken from
context variables bound by the worker / API around each unit of work."""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import sys
import time

_ctx: contextvars.ContextVar[dict] = contextvars.ContextVar("log_ctx", default={})
PROC = {"name": "proc"}


@contextlib.contextmanager
def bind(**fields):
    token = _ctx.set({**_ctx.get(), **{k: v for k, v in fields.items() if v is not None}})
    try:
        yield
    finally:
        _ctx.reset(token)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": round(record.created, 6),
            "time": time.strftime("%H:%M:%S", time.localtime(record.created)) + f".{int(record.msecs):03d}",
            "level": record.levelname,
            "proc": PROC["name"],
            "msg": record.getMessage(),
        }
        out.update(_ctx.get())
        extra = getattr(record, "fields", None)
        if extra:
            out.update(extra)
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def setup(proc_name: str, log_dir: str | None = None, level: str | None = None) -> None:
    PROC["name"] = proc_name
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level or os.environ.get("HARNESS_LOG_LEVEL", "INFO"))
    h = logging.StreamHandler(sys.stderr)
    h.setFormatter(JsonFormatter())
    root.addHandler(h)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
        fh = logging.FileHandler(os.path.join(log_dir, f"{proc_name}.jsonl"), encoding="utf-8")
        fh.setFormatter(JsonFormatter())
        root.addHandler(fh)
    for noisy in ("httpx", "httpcore", "uvicorn.access", "anthropic", "httpx2"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get(name: str = "harness") -> logging.Logger:
    return logging.getLogger(name)


def info(logger: logging.Logger, msg: str, **fields) -> None:
    logger.info(msg, extra={"fields": fields})


def warn(logger: logging.Logger, msg: str, **fields) -> None:
    logger.warning(msg, extra={"fields": fields})
