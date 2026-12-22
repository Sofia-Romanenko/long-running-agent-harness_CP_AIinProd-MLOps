"""Process launcher used by the experiment scripts and integration tests:
starts the publication service, the API and workers as separate OS processes
on free ports with an isolated run directory, and can hard-kill a worker."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Stack:
    def __init__(self, run_dir: str, env: dict | None = None):
        self.run_dir = os.path.abspath(run_dir)
        os.makedirs(os.path.join(self.run_dir, "logs"), exist_ok=True)
        self.api_port, self.pub_port = free_port(), free_port()
        self.env = {
            **os.environ,
            "HARNESS_DB_PATH": os.path.join(self.run_dir, "harness.db"),
            "PUBSVC_DB": os.path.join(self.run_dir, "pubsvc.db"),
            "HARNESS_PUBSVC_URL": f"http://127.0.0.1:{self.pub_port}",
            "HARNESS_LOG_DIR": os.path.join(self.run_dir, "logs"),
            "HARNESS_DOCS_DIR": os.path.join(ROOT, "data", "docs"),
            "PYTHONUNBUFFERED": "1",
            **{k: str(v) for k, v in (env or {}).items()},
        }
        self.procs: dict[str, subprocess.Popen] = {}
        self.api = httpx.Client(base_url=f"http://127.0.0.1:{self.api_port}", timeout=30)
        self.pub = httpx.Client(base_url=f"http://127.0.0.1:{self.pub_port}", timeout=30)

    @property
    def db_path(self) -> str:
        return self.env["HARNESS_DB_PATH"]

    def _spawn(self, name: str, args: list[str]) -> subprocess.Popen:
        out = open(os.path.join(self.run_dir, "logs", f"{name}.out"), "ab")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        p = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=self.env, stdout=out, stderr=out,
                             creationflags=flags)
        self.procs[name] = p
        return p

    def _wait(self, client: httpx.Client, path="/health", timeout=20.0) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if client.get(path).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        raise RuntimeError(f"service {client.base_url} did not become healthy")

    def start(self, workers: int | list[str] = 1) -> "Stack":
        self._spawn("pubsvc", ["-m", "uvicorn", "harness.pubsvc:app", "--port", str(self.pub_port),
                               "--log-level", "warning"])
        self._spawn("api", ["-m", "uvicorn", "harness.api:app", "--port", str(self.api_port),
                            "--log-level", "warning"])
        self._wait(self.pub)
        self._wait(self.api)
        names = workers if isinstance(workers, list) else [f"w{i + 1}" for i in range(workers)]
        for n in names:
            self.start_worker(n)
        return self

    def start_worker(self, name: str = "w1") -> float:
        """Start a worker; returns the wall-clock time the process was launched."""
        t = time.time()
        self._spawn(name, ["-m", "harness.worker", "--name", name])
        return t

    def kill(self, name: str) -> float:
        """Hard-kill (TerminateProcess / SIGKILL): no cleanup code runs."""
        p = self.procs[name]
        p.kill()
        p.wait()
        return time.time()

    def wait_exit(self, name: str, timeout: float = 30) -> int:
        return self.procs[name].wait(timeout)

    def stop(self) -> None:
        for p in self.procs.values():
            if p.poll() is None:
                p.kill()
                p.wait()
        self.api.close()
        self.pub.close()

    # ---- convenience ----
    def create(self, key: str, **req) -> dict:
        r = self.api.post("/jobs", json=req, headers={"Idempotency-Key": key})
        r.raise_for_status()
        return r.json()

    def job(self, job_id: str) -> dict:
        return self.api.get(f"/jobs/{job_id}").json()

    def wait_status(self, job_id: str, statuses, timeout: float = 60, poll: float = 0.05) -> dict:
        statuses = {statuses} if isinstance(statuses, str) else set(statuses)
        end = time.time() + timeout
        while time.time() < end:
            j = self.api.get(f"/jobs/{job_id}", params={"detail": False}).json()
            if j["status"] in statuses:
                return self.job(job_id)
            time.sleep(poll)
        raise TimeoutError(f"{job_id} not in {statuses}; last {j['status']}")

    def event(self, job_id: str, event_id: str, type: str, **payload) -> dict:
        r = self.api.post(f"/jobs/{job_id}/events", json={"event_id": event_id, "type": type, "payload": payload})
        return {"http": r.status_code, **r.json()}

    def cancel(self, job_id: str, event_id: str | None = None) -> dict:
        r = self.api.post(f"/jobs/{job_id}/cancel", json={"event_id": event_id} if event_id else {})
        return {"http": r.status_code, **r.json()}
