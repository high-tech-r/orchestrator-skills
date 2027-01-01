"""Phase 8: operator-owned deployment records and GitHub Actions staging adapter.

Production remains an exact-artifact, separately approved human handoff.
No push/tag creation, infrastructure changes, automatic retry or live deployment
as a consequence of installing this module.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

import factory_common as common
import factory_worktree as wt
from factory_worktree import FactoryError

WORKFLOW = "factory-deploy-staging.yml"
WORKFLOW_PATH = ".github/workflows/" + WORKFLOW
API_VERSION = "2026-03-10"
ACTIVE = {"queued", "in_progress", "waiting", "pending", "requested"}
TERMINAL_FAILURE = {"failure", "cancelled", "timed_out", "action_required", "neutral", "skipped", "stale", "startup_failure"}
STATES = {"draft", "approved", "dispatching", "dispatch_uncertain", "running", "cancel_requested", "workflow_succeeded", "workflow_failed", "staging_verified", "production_approved", "production_verified", "withdrawn"}
PLAN_FIELDS = {"id", "repository", "target", "tag", "commit", "workflow_sha256", "image"}


def now():
    return datetime.now(timezone.utc)


def match(value, regex, label):
    if not isinstance(value, str) or not re.fullmatch(regex, value):
        raise FactoryError("Invalid " + label + ".")
    return value


def identifier(value):
    return match(value, r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", "deployment ID")


def immutable_image(value):
    return match(value, r"ghcr\.io/[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)+@sha256:[a-f0-9]{64}", "immutable GHCR image")


def plan(value):
    if not isinstance(value, dict) or set(value) != PLAN_FIELDS:
        raise FactoryError("Invalid deployment plan fields.")
    identifier(value["id"])
    match(value["repository"], r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", "GitHub repository")
    if value["target"] not in ("on-premise", "cloud"):
        raise FactoryError("Unknown deployment target.")
    match(value["tag"], r"factory-deploy/[A-Za-z0-9][A-Za-z0-9._-]{0,100}", "protected release tag")
    match(value["commit"], r"[a-f0-9]{40}", "GitHub commit SHA")
    match(value["workflow_sha256"], r"[a-f0-9]{64}", "workflow SHA256")
    immutable_image(value["image"])
    if not value["image"].startswith("ghcr.io/" + value["repository"].split("/")[0].lower() + "/"):
        raise FactoryError("Artifact must be owned by the approved repository owner.")
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def run_id(value):
    if type(value) is not int or not 1 <= value < 2**63:
        raise FactoryError("Invalid GitHub workflow run ID.")
    return value


def event(record, action, evidence=None):
    if evidence is not None:
        common.nonempty(evidence)
    record["events"].append({"at": now().isoformat(), "action": action, "evidence": evidence})


def init(root, value):
    wt.canonical_dir(root, require_exists=False)
    value = plan(value)
    record = {"schema": 1, "plan": value, "fingerprint": fingerprint(value), "state": "draft", "approved_until": None,
              "run_id": None, "provider_status": None, "provider_conclusion": None, "receipts": {}, "events": []}
    root.mkdir(mode=0o700)
    common.write_state(root, record)


@contextmanager
def locked(root):
    with common.launcher_lock(root):
        record = common.read_json(root / "state.json")
        if not isinstance(record, dict) or record.get("schema") != 1 or record.get("state") not in STATES or fingerprint(plan(record["plan"])) != record.get("fingerprint"):
            raise FactoryError("Deployment ledger drift.")
        yield record


def require(record, *allowed):
    if record["state"] not in allowed:
        raise FactoryError("State does not allow this operation; no automatic retry.")


def approve(record, evidence):
    require(record, "draft")
    event(record, "operator_approved_staging", evidence)
    record["approved_until"] = (now() + timedelta(hours=24)).isoformat()
    record["state"] = "approved"


def verify_source(repo, root, value):
    wt.verify_repo(repo, root)
    if not wt.clean(repo):
        raise FactoryError("Release checkout must be clean.")
    name = value["repository"]
    if wt.git_text(repo, "remote", "get-url", "origin") not in (f"git@github.com:{name}.git", f"https://github.com/{name}.git", f"https://github.com/{name}", f"ssh://git@github.com/{name}.git"):
        raise FactoryError("Origin mismatch.")
    ref = "refs/tags/" + value["tag"]
    if wt.git_text(repo, "rev-parse", "--verify", ref + "^{commit}") != value["commit"]:
        raise FactoryError("Local tag moved or missing.")
    raw = wt.git(repo, "show", value["commit"] + ":" + WORKFLOW_PATH)
    if hashlib.sha256(raw).hexdigest() != value["workflow_sha256"]:
        raise FactoryError("Workflow digest mismatch.")
    lines = wt.git_text(repo, "ls-remote", "--tags", "origin", ref, ref + "^{}", agent=True).splitlines()
    entries = dict((r, sha) for sha, r in (line.split("\t") for line in lines))
    if ref not in entries or entries.get(ref + "^{}", entries[ref]) != value["commit"]:
        raise FactoryError("Remote tag moved or missing.")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    def __init__(self, token):
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise FactoryError("Set operator-only FACTORY_DEPLOY_GITHUB_TOKEN.")
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, method, path, expected, payload=None):
        req = urllib.request.Request("https://api.github.com/" + path, method=method,
            data=None if payload is None else json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + self.token, "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": API_VERSION, "Content-Type": "application/json", "User-Agent": "orchestrator-factory-deployment"})
        try:
            with self.opener.open(req, timeout=30) as reply:
                if reply.status != expected:
                    raise FactoryError("Unexpected GitHub API response; reconcile, never repeat POST.")
                raw = reply.read(1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            raise FactoryError(f"GitHub API HTTP {exc.code}; inspect provider before reconciliation.") from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise FactoryError("GitHub API request uncertain; inspect provider before reconciliation.") from None
        if len(raw) > 1024 * 1024:
            raise FactoryError("Response too large.")
        if expected == 202:
            return None
        try:
            result = json.loads(raw)
            if not isinstance(result, dict): raise ValueError()
            return result
        except (TypeError, ValueError):
            raise FactoryError("Invalid GitHub response.") from None

    def start(self, value):
        result = self.request("POST", f"repos/{value['repository']}/actions/workflows/{WORKFLOW}/dispatches", 200,
            {"ref": value["tag"], "inputs": {"deployment_id": value["id"], "expected_commit": value["commit"], "image": value["image"]}})
        return run_id(result.get("workflow_run_id"))

    def status(self, value, rid):
        result = self.request("GET", f"repos/{value['repository']}/actions/runs/{run_id(rid)}", 200)
        # Exact run, no "latest" search, reject reruns (different attempt).
        if (result.get("id") != rid or result.get("head_sha") != value["commit"] or result.get("event") != "workflow_dispatch"
                or result.get("run_attempt") != 1 or result.get("path") not in (WORKFLOW_PATH, WORKFLOW_PATH + "@refs/tags/" + value["tag"])
                or result.get("display_title") != "factory-deploy:" + value["id"]):
            raise FactoryError("Run identity/commit/attempt/workflow mismatch.")
        status, conclusion = result.get("status"), result.get("conclusion")
        if not ((status in ACTIVE and conclusion is None) or (status == "completed" and conclusion in TERMINAL_FAILURE | {"success"})):
            raise FactoryError("Unknown workflow status/conclusion.")
        return status, conclusion

    def cancel(self, value, rid):
        self.request("POST", f"repos/{value['repository']}/actions/runs/{run_id(rid)}/cancel", 202)


def dispatch(root, record, repo, api):
    require(record, "approved")
    if now() >= datetime.fromisoformat(record["approved_until"]):
        raise FactoryError("Approval expired.")
    verify_source(repo, root, record["plan"])
    record["state"] = "dispatching"
    event(record, "dispatch_intent")
    common.write_state(root, record)
    try:
        record["run_id"] = run_id(api.start(record["plan"]))
    except Exception:
        record["state"] = "dispatch_uncertain"
        event(record, "dispatch_uncertain")
        common.write_state(root, record)
        raise
    record["state"] = "running"
    event(record, "run_id_received")
    common.write_state(root, record)


def poll(record, api):
    require(record, "running", "cancel_requested")
    status, conclusion = api.status(record["plan"], record["run_id"])
    if not ((status in ACTIVE and conclusion is None) or (status == "completed" and conclusion in TERMINAL_FAILURE | {"success"})):
        raise FactoryError("Unknown workflow status/conclusion.")
    if [status, conclusion] != [record["provider_status"], record["provider_conclusion"]]:
        event(record, "provider_" + (conclusion or status))
        record["provider_status"], record["provider_conclusion"] = status, conclusion
    if status == "completed":
        record["state"] = "workflow_succeeded" if conclusion == "success" else "workflow_failed"


def cancel(root, record, api):
    require(record, "running")
    # Verify exact run before mutating it; a finished run must be polled instead.
    status, _ = api.status(record["plan"], record["run_id"])
    if status not in ACTIVE:
        raise FactoryError("Run no longer active; poll first.")
    record["state"] = "cancel_requested"
    event(record, "cancel_intent")
    common.write_state(root, record)
    api.cancel(record["plan"], record["run_id"])
    event(record, "cancel_request_acknowledged_not_rollback")


def reconcile(record, rid, evidence):
    # Also from running: a mistyped or deleted run ID can never be polled to an end.
    require(record, "dispatching", "dispatch_uncertain", "running", "cancel_requested")
    previous, record["run_id"] = record["run_id"], run_id(rid)
    record["provider_status"] = record["provider_conclusion"] = None
    event(record, "operator_matched_exact_run", evidence)
    record["events"][-1].update(previous_run_id=previous, run_id=rid)
    record["state"] = "running"


def receipt(record, environment, result, evidence):
    require(record, "workflow_succeeded" if environment == "staging" else "production_approved")
    expected = {"deployment_id": record["plan"]["id"], "environment": environment, "commit": record["plan"]["commit"],
                "image": record["plan"]["image"], "status": "healthy"}
    if not isinstance(result, dict) or set(result) != set(expected) | {"run_id", "previous_image"} or any(result[k] != v for k, v in expected.items()):
        raise FactoryError("Receipt must match exact candidate, environment and healthy observation.")
    rid = run_id(result["run_id"])
    immutable_image(result["previous_image"])
    if (environment == "staging" and rid != record["run_id"]) or (environment == "production" and rid == record["run_id"]):
        raise FactoryError("Receipt run ID does not match environment.")
    event(record, "operator_verified_" + environment, evidence)
    record["receipts"][environment] = {"fingerprint": fingerprint(result), "receipt": result}
    record["state"] = "staging_verified" if environment == "staging" else "production_verified"


def approve_production(record, evidence):
    require(record, "staging_verified")
    event(record, "operator_approved_same_artifact_manual_production_handoff", evidence)
    record["state"] = "production_approved"


def withdraw(record, evidence):
    # In uncertain cases operator must positively reconcile no running job or
    # unaccounted deployment/rollback effects; preserve original receipt.
    require(record, "draft", "approved", "dispatching", "dispatch_uncertain", "running", "cancel_requested", "workflow_failed", "workflow_succeeded", "staging_verified", "production_approved")
    event(record, "operator_withdrew_reconciled_no_unaccounted_side_effects", evidence)
    record["state"] = "withdrawn"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init").add_argument("--plan", type=Path, required=True)
    sub.add_parser("report")
    sub.add_parser("dispatch").add_argument("--repo", type=Path, required=True)
    sub.add_parser("poll"); sub.add_parser("cancel")
    for name in ("approve-staging", "reconcile", "confirm-staging", "approve-production", "confirm-production", "withdraw"):
        a = sub.add_parser(name)
        a.add_argument("--human-confirmation", action="store_true", required=True)
        a.add_argument("--evidence", required=True)
        if name == "reconcile": a.add_argument("--run-id", type=int, required=True)
        if name.startswith("confirm-"): a.add_argument("--receipt", type=Path, required=True)
    args = p.parse_args(argv)
    try:
        if args.command == "init":
            init(args.root, common.read_json(args.plan, 16384)); return 0
        with locked(args.root) as record:
            c = args.command
            if c == "report": print(json.dumps(record, ensure_ascii=False, indent=2)); return 0
            if c == "approve-staging": approve(record, args.evidence)
            elif c in ("dispatch", "poll", "cancel"):
                api = GitHub(os.environ.get("FACTORY_DEPLOY_GITHUB_TOKEN"))
                if c == "dispatch": dispatch(args.root, record, args.repo, api)
                elif c == "poll": poll(record, api)
                else: cancel(args.root, record, api)
            elif c == "reconcile": reconcile(record, args.run_id, args.evidence)
            elif c in ("confirm-staging", "confirm-production"): receipt(record, c.split("-")[1], common.read_json(args.receipt, 16384), args.evidence)
            elif c == "approve-production": approve_production(record, args.evidence)
            else: withdraw(record, args.evidence)
            common.write_state(args.root, record)
            print(json.dumps({"state": record["state"], "run_id": record["run_id"]}))
        return 0
    except (FactoryError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Deployment refused: {exc}", file=sys.stderr); return 2


if __name__ == "__main__":
    sys.exit(main())
