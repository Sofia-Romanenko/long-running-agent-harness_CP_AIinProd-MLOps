"""Start the whole stack for manual use (API :8080, publication service
:8081, N workers) in the foreground. Ctrl+C stops everything.

    python scripts/run_stack.py [--workers 2]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from harness.config import load_env_file  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--api-port", type=int, default=8080)
    ap.add_argument("--pub-port", type=int, default=8081)
    args = ap.parse_args()
    load_env_file()
    env = {**os.environ, "HARNESS_PUBSVC_URL": f"http://127.0.0.1:{args.pub_port}", "PYTHONUNBUFFERED": "1"}
    py = sys.executable
    procs = [
        subprocess.Popen([py, "-m", "uvicorn", "harness.pubsvc:app", "--port", str(args.pub_port)], cwd=ROOT, env=env),
        subprocess.Popen([py, "-m", "uvicorn", "harness.api:app", "--port", str(args.api_port)], cwd=ROOT, env=env),
    ]
    time.sleep(1.5)
    procs += [subprocess.Popen([py, "-m", "harness.worker", "--name", f"w{i + 1}"], cwd=ROOT, env=env)
              for i in range(args.workers)]
    print(f"API http://127.0.0.1:{args.api_port}/docs  publication service http://127.0.0.1:{args.pub_port}/stats")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.kill()


if __name__ == "__main__":
    main()
