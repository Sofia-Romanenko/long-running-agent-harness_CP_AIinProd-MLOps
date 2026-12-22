"""Command-line client for the HTTP API.

    python -m harness.cli create --tenant alice --key k1 --approval
    python -m harness.cli status JOB_ID
    python -m harness.cli approve JOB_ID [--event-id E] [--reject --comment "..."]
    python -m harness.cli event JOB_ID --event-id E --type approval.granted --payload '{"approval_id": "..."}'
    python -m harness.cli cancel JOB_ID
    python -m harness.cli metrics
"""
from __future__ import annotations

import argparse
import json
import os
import uuid

import httpx


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("HARNESS_API", "http://127.0.0.1:8080"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--tenant", required=True)
    c.add_argument("--key", default=None, help="idempotency key (default: random)")
    c.add_argument("--topic", default="Q3 reliability review")
    c.add_argument("--class", dest="job_class", default="standard", choices=["standard", "short", "long"])
    c.add_argument("--priority", type=int, default=0)
    c.add_argument("--deadline", type=float, default=None, help="seconds from now")
    c.add_argument("--approval", action="store_true", help="require human approval")
    c.add_argument("--faults", default=None, help="JSON fault plan (tests only)")
    s = sub.add_parser("status")
    s.add_argument("job_id")
    s.add_argument("--full", action="store_true")
    a = sub.add_parser("approve")
    a.add_argument("job_id")
    a.add_argument("--event-id", default=None)
    a.add_argument("--reject", action="store_true")
    a.add_argument("--comment", default=None)
    e = sub.add_parser("event")
    e.add_argument("job_id")
    e.add_argument("--event-id", required=True)
    e.add_argument("--type", required=True)
    e.add_argument("--payload", default="{}")
    x = sub.add_parser("cancel")
    x.add_argument("job_id")
    x.add_argument("--event-id", default=None)
    sub.add_parser("metrics")
    args = ap.parse_args()
    api = httpx.Client(base_url=args.api, timeout=30)

    if args.cmd == "create":
        body = {"tenant_id": args.tenant, "topic": args.topic, "job_class": args.job_class,
                "priority": args.priority, "require_approval": args.approval}
        if args.deadline:
            body["deadline_s"] = args.deadline
        if args.faults:
            body["faults"] = json.loads(args.faults)
        r = api.post("/jobs", json=body, headers={"Idempotency-Key": args.key or uuid.uuid4().hex})
    elif args.cmd == "status":
        r = api.get(f"/jobs/{args.job_id}", params={"detail": args.full})
    elif args.cmd == "approve":
        job = api.get(f"/jobs/{args.job_id}", params={"detail": False}).json()
        payload = {"approval_id": job.get("waiting_approval_id")}
        if args.comment:
            payload["comment"] = args.comment
        r = api.post(f"/jobs/{args.job_id}/events", json={
            "event_id": args.event_id or uuid.uuid4().hex,
            "type": "approval.rejected" if args.reject else "approval.granted", "payload": payload})
    elif args.cmd == "event":
        r = api.post(f"/jobs/{args.job_id}/events", json={
            "event_id": args.event_id, "type": args.type, "payload": json.loads(args.payload)})
    elif args.cmd == "cancel":
        r = api.post(f"/jobs/{args.job_id}/cancel", json={"event_id": args.event_id} if args.event_id else {})
    else:
        r = api.get("/metrics")
    print(r.status_code)
    print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    main()
