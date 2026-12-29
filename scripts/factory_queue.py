"""Execute bounded, operator-prepared review batches; defer approval checkpoints.

This is an opt-in POC, not a scheduler or an authorization server.
No new action types may be executed until they have their own enforced adapter.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

import agent_bridge as bridge

MAX_JOBS = 20
KINDS = {"review", "human_checkpoint", "image_generation", "audio_generation", "implementation"}


def read_bounded(path: Path, limit: int) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected regular file")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file too large")
    return data


def validate_manifest(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict) or set(data) != {"jobs"}:
        raise ValueError("invalid manifest fields")
    jobs = data["jobs"]
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_JOBS:
        raise ValueError("invalid job count")
    ids: set[str] = set()
    for job in jobs:
        if not isinstance(job, dict):
            raise ValueError("invalid job")
        kind = job.get("kind")
        if not isinstance(kind, str) or kind not in KINDS:
            raise ValueError("unsupported job kind")
        fields = {"id", "kind", "depends_on"}
        fields |= {"input", "sha256"} if kind == "review" else {"reason"}
        if set(job) != fields:
            raise ValueError("invalid job fields")
        job_id = job["id"]
        if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id) or job_id in ids:
            raise ValueError("invalid or duplicate job id")
        deps = job["depends_on"]
        if not isinstance(deps, list) or any(not isinstance(dep, str) or dep not in ids for dep in deps):
            raise ValueError("dependencies must reference earlier jobs")
        if kind == "review":
            if not isinstance(job["input"], str) or not Path(job["input"]).is_absolute():
                raise ValueError("snapshot path must be absolute")
            if not isinstance(job["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", job["sha256"]):
                raise ValueError("invalid snapshot hash")
        elif not isinstance(job["reason"], str) or not job["reason"].strip():
            raise ValueError("missing reason")
        ids.add(job_id)
    return jobs


def run_manifest(data: Any, timeout: int = 180, batch_seconds: int = 900) -> list[dict[str, Any]]:
    jobs = validate_manifest(data)
    if not 1 <= timeout <= 900 or not 1 <= batch_seconds <= 3600:
        raise ValueError("invalid time budget")
    results: list[dict[str, Any]] = []
    finished: dict[str, bool] = {}
    deadline = time.monotonic() + batch_seconds
    for job in jobs:
        entry = {"id": job["id"], "kind": job["kind"], "status": "", "detail": "", "review": None}
        if any(not finished[dep] for dep in job["depends_on"]):
            entry.update(status="deferred_dependency", detail="A prerequisite is unresolved.")
        elif job["kind"] != "review":
            entry.update(status="deferred_approval", detail=job["reason"])
        elif (remaining := int(deadline - time.monotonic()) - bridge.AUTH_TIMEOUT) < 1:
            entry.update(status="deferred_budget", detail="Batch time budget exhausted.")
        else:
            try:
                raw = read_bounded(Path(job["input"]), bridge.MAX_INPUT)
                if hashlib.sha256(raw).hexdigest() != job["sha256"]:
                    raise ValueError("snapshot changed")
                snapshot = raw.decode("utf-8")
            except (OSError, ValueError, UnicodeError):
                entry.update(status="blocked", detail="Snapshot unavailable, invalid, or changed since approval.")
            else:
                output = bridge.review_snapshot(snapshot, min(timeout, remaining))
                entry.update(status=output["status"], detail=output["detail"], review=output["review"])
        finished[job["id"]] = (
            entry["status"] == "reviewed" and entry["review"] is not None
            and entry["review"]["verdict"] == "pass"
        )
        results.append(entry)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--batch-seconds", type=int, default=900)
    args = parser.parse_args()
    try:
        data = json.loads(read_bounded(args.manifest, 64 * 1024))
        results = run_manifest(data, args.timeout, args.batch_seconds)
    except (OSError, ValueError, UnicodeError):
        print(json.dumps({"status": "blocked", "detail": "Invalid manifest or time budget.", "jobs": []}))
        return 1
    complete = all(job["status"] == "reviewed" and job["review"]["verdict"] == "pass" for job in results)
    print(json.dumps({"status": "reviewed" if complete else "needs_followup", "jobs": results},
                     ensure_ascii=False))
    return 0 if complete else 2


if __name__ == "__main__":
    sys.exit(main())
