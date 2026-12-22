"""Shared setup for isolated, reproducible simulator and real-model runs."""
from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import sqlite3
import subprocess
import tempfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from harness.config import Config

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RESULTS_DIR = ROOT / "report" / "results" / "reproduced"


def experiment_env(overrides: dict) -> dict:
    """Pin runtime settings rather than inheriting local harness overrides."""
    config = asdict(Config())
    retry = config.pop("retry")
    # Stack supplies these isolated paths and ports itself.
    for name in ("db_path", "pubsvc_url", "docs_dir"):
        config.pop(name)
    return {
        **{f"HARNESS_{k.upper()}": int(v) if isinstance(v, bool) else v for k, v in config.items()},
        **{f"HARNESS_RETRY_{k.upper()}": v for k, v in retry.items()},
        "HARNESS_LOG_LEVEL": "INFO",
        "PUBSVC_DROP_ACK_DELAY_S": 5,
        **overrides,
    }


def environment() -> dict:
    """Collect only non-secret, reproducibility-relevant metadata."""
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    return {
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "revision": revision,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "packages": {d.metadata["Name"]: d.version for d in importlib.metadata.distributions()
                     if d.metadata["Name"]},
    }


def output_path(directory: str | Path, filename: str) -> Path:
    path = Path(directory).resolve() / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise SystemExit(f"Results already exist at {path}; use a fresh --output-dir.")
    return path


def run_directory(name: str) -> str:
    root = ROOT / "var" / "reproduced"
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.mkdtemp(prefix=f"{name}-", dir=root)


def write_result(path: Path, data: dict) -> None:
    # Publish only a complete JSON document; never silently replace a run.
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     suffix=".tmp", delete=False) as f:
        temp = Path(f.name)
        json.dump(data, f, indent=1)
    try:
        # Atomic link refuses to overwrite a competing result.
        os.link(temp, path)
    finally:
        temp.unlink()
