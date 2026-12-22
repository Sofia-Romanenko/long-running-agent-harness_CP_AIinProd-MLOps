import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harness import db  # noqa: E402
from harness.config import Config  # noqa: E402


@pytest.fixture
def cfg(tmp_path):
    c = Config.from_env(db_path=str(tmp_path / "h.db"), max_active_steps=4, max_active_per_tenant=2,
                        max_queued_jobs=50, max_queued_per_tenant=30, lease_ttl_s=0.5, policy="fair")
    c.retry.max_attempts = 3
    db.init(c.db_path)
    return c


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.db_path)
    yield c
    c.close()
