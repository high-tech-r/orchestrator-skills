"""Operator-controlled mobile release ledger and Codemagic v3 test dispatch.

No worker credentials, Git push/tag creation, production API or automatic retry.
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
from factory_common import launcher_lock
from factory_worktree import FactoryError

ACTIVE = {"initializing", "queued", "waiting", "preparing", "fetching", "testing", "building", "publishing", "finishing"}
FAILED = {"failed", "canceled", "timeout", "skipped"}
BUSY = {"starting", "running", "cancel_requested", "start_uncertain", "build_finished", "test_verified", "production_approved", "store_submitted", "approved"}
STATES = BUSY | {"draft", "build_failed", "released", "withdrawn"}
FIELDS = {"id", "repository", "platform", "app_id", "workflow_id", "tag", "commit", "workflow_sha256", "version", "build_number", "release_notes"}
LIMIT = 1024 * 1024


def now():
    return datetime.now(timezone.utc)


def match(value, pattern, label):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise FactoryError(f"Invalid {label}.")
    return value


def ident(value):
    return match(value, r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", "identifier")


def plan(value):
    if not isinstance(value, dict) or set(value) != FIELDS:
        raise FactoryError("Invalid release plan fields.")
    ident(value["id"])
    match(value["repository"], r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", "GitHub repository")
    if value["platform"] not in ("ios", "android"):
        raise FactoryError("Unknown mobile platform.")
    ident(value["app_id"])
    # Separate test-only workflow names; human reviews actual workflow contents.
    if value["workflow_id"] != ("factory-ios-testflight" if value["platform"] == "ios" else "factory-android-internal"):
        raise FactoryError("Only dedicated internal-test workflow IDs are allowed.")
    match(value["tag"], r"factory-release/[A-Za-z0-9][A-Za-z0-9._-]{0,100}", "release tag")
    wt.commit_id(value["commit"])
    match(value["workflow_sha256"], r"[a-f0-9]{64}", "workflow digest")
    match(value["version"], r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})", "version")
    if type(value["build_number"]) is not int or not 1 <= value["build_number"] <= 2100000000:
        raise FactoryError("Build number must be a positive integer within Android limit.")
    notes = value["release_notes"]
    if not isinstance(notes, str) or not notes.strip() or len(notes.encode()) > 4000 or any(ord(c) < 32 and c not in "\n\t" for c in notes):
        raise FactoryError("Invalid release notes.")
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def key(value):
    return [value[k] for k in ("repository", "platform", "app_id")]


def add(state, value):
    value = plan(value)
    if state["identity"] != key(value):
        raise FactoryError("Use one ledger per repository/platform/Codemagic app.")
    if len(state["releases"]) >= 500:
        raise FactoryError("Ledger full; controlled migration required, never reset version history.")
    for prior in state["releases"].values():
        old = prior["plan"]
        if value["id"] == old["id"] or value["tag"] == old["tag"] or value["build_number"] <= old["build_number"]:
            raise FactoryError("Duplicate ID/tag or non-increasing build number.")
    state["releases"][value["id"]] = {"plan": value, "fingerprint": fingerprint(value), "state": "draft",
        "approved_until": None, "build_id": None, "provider_status": None, "events": []}


def initialize(root, value):
    wt.canonical_dir(root, require_exists=False)
    state = {"version": 1, "identity": key(plan(value)), "releases": {}}
    add(state, value)
    root.mkdir(mode=0o700)  # never overwrite
    common.write_state(root, state)


@contextmanager
def ledger(root):
    with launcher_lock(root):
        state = common.read_json(root / "state.json")
        if not isinstance(state, dict) or set(state) != {"version", "identity", "releases"} or state["version"] != 1 or not isinstance(state["releases"], dict):
            raise FactoryError("Invalid release ledger.")
        for rid, record in state["releases"].items():
            value = plan(record["plan"])
            if rid != value["id"] or key(value) != state["identity"] or fingerprint(value) != record["fingerprint"] or record["state"] not in STATES:
                raise FactoryError("Release ledger drift.")
        yield state


def require(record, *allowed):
    if record["state"] not in allowed:
        raise FactoryError("Release not in required state; no automatic retry.")


def event(record, action, evidence=None):
    if evidence is not None:
        common.nonempty(evidence)
    record["events"].append({"at": now().isoformat(), "action": action, "evidence": evidence})


def approve(state, record, evidence):
    require(record, "draft")
    if any(r is not record and r["state"] in BUSY for r in state["releases"].values()):
        raise FactoryError("Another release is unresolved; reconcile it first.")
    if any(r["plan"]["build_number"] > record["plan"]["build_number"] for r in state["releases"].values()):
        raise FactoryError("Only latest reserved build number may be approved.")
    event(record, "operator_test_approval", evidence)
    record["state"] = "approved"
    record["approved_until"] = (now() + timedelta(hours=24)).isoformat()


def verify_source(repo, root, value):
    wt.verify_repo(repo, root)
    if not wt.clean(repo):
        raise FactoryError("Release checkout must be clean.")
    origin = wt.git_text(repo, "remote", "get-url", "origin")
    name = value["repository"]
    if origin not in (f"git@github.com:{name}.git", f"https://github.com/{name}.git", f"https://github.com/{name}", f"ssh://git@github.com/{name}.git"):
        raise FactoryError("Origin does not match approved repository.")
    ref = "refs/tags/" + value["tag"]
    if wt.git_text(repo, "rev-parse", "--verify", ref + "^{commit}") != value["commit"]:
        raise FactoryError("Local release tag moved or missing.")
    raw = wt.git(repo, "show", value["commit"] + ":codemagic.yaml")
    if hashlib.sha256(raw).hexdigest() != value["workflow_sha256"]:
        raise FactoryError("Approved workflow digest mismatch.")
    # Remote tag already pushed by the operator; API trigger does not honor branch filters.
    lines = wt.git_text(repo, "ls-remote", "--tags", "origin", ref, ref + "^{}", agent=True).splitlines()
    entries = dict((r, sha) for sha, r in (line.split("\t") for line in lines))
    if ref not in entries or entries.get(ref + "^{}", entries[ref]) != value["commit"]:
        raise FactoryError("Remote tag missing or moved.")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Codemagic:
    def __init__(self, token):
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise FactoryError("Set operator-only CODEMAGIC_API_TOKEN; no token in plan or command args.")
        self.token = token
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, method, path, expected, payload=None):
        body = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request("https://api.codemagic.io/api/v3/" + path, data=body, method=method,
            headers={"x-auth-token": self.token, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=30) as response:
                if response.status != expected:
                    raise FactoryError("Unexpected Codemagic response status.")
                raw = response.read(LIMIT + 1)
        except urllib.error.HTTPError as exc:
            raise FactoryError(f"Codemagic request failed (HTTP {exc.code}); inspect provider, do not retry dispatch.") from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise FactoryError("Codemagic request uncertain; inspect provider before reconciliation.") from None
        if len(raw) > LIMIT:
            raise FactoryError("Codemagic response exceeds limit.")
        if expected == 204:
            return None
        try:
            data = json.loads(raw)["data"]
            if not isinstance(data, dict):
                raise ValueError()
            return data
        except (ValueError, KeyError, TypeError):
            raise FactoryError("Unexpected Codemagic response schema.") from None

    def start(self, value):
        data = self.request("POST", "apps/" + ident(value["app_id"]) + "/builds", 202, {
            "workflow_id": value["workflow_id"], "tag": value["tag"],
            "environment": {"variables": {"FACTORY_COMMIT": value["commit"], "FACTORY_RELEASE_ID": value["id"],
                "FACTORY_VERSION": value["version"], "FACTORY_BUILD_NUMBER": str(value["build_number"])}}})
        return ident(data.get("id"))

    def status(self, build_id):
        data = self.request("GET", "builds/" + ident(build_id), 200)
        if data.get("id") != build_id or data.get("status") not in ACTIVE | FAILED | {"finished"}:
            raise FactoryError("Unrecognized build identity/status; do not treat as success.")
        return data["status"]

    def cancel(self, build_id):
        self.request("POST", "builds/" + ident(build_id) + "/cancel", 204)


def start(root, state, record, repo, api):
    require(record, "approved")
    if now() >= datetime.fromisoformat(record["approved_until"]):
        raise FactoryError("Approval expired; withdraw and prepare a new release.")
    verify_source(repo, root, record["plan"])
    record["state"] = "starting"
    event(record, "dispatch_intent")
    common.write_state(root, state)  # durable BEFORE network side effect
    try:
        record["build_id"] = ident(api.start(record["plan"]))
    except Exception:
        record["state"] = "start_uncertain"
        event(record, "dispatch_uncertain")
        common.write_state(root, state)
        raise
    record["state"] = "running"
    event(record, "build_id_received")
    common.write_state(root, state)


def poll(record, api):
    require(record, "running", "cancel_requested")
    status = api.status(record["build_id"])
    if status not in ACTIVE | FAILED | {"finished"}:
        raise FactoryError("Unknown build status.")
    if status != record["provider_status"]:
        event(record, "provider_" + status)
        record["provider_status"] = status
    if status == "finished":
        record["state"] = "build_finished"  # NOT distributed, NOT production
    elif status in FAILED:
        record["state"] = "build_failed"


def cancel(root, state, record, api):
    require(record, "running")
    record["state"] = "cancel_requested"
    event(record, "cancel_intent")
    common.write_state(root, state)
    api.cancel(record["build_id"])
    event(record, "cancel_request_acknowledged")  # still requires polling


def confirm_test(record, evidence):
    require(record, "build_finished")
    event(record, "operator_verified_test_distribution_and_device_qa", evidence)
    record["state"] = "test_verified"


def approve_production(record, evidence):
    require(record, "test_verified")
    event(record, "operator_approved_manual_promotion_of_exact_build", evidence)
    record["state"] = "production_approved"


def record_store(record, status, evidence):
    require(record, "production_approved", "store_submitted")
    if status not in ("store_submitted", "released"):
        raise FactoryError("Unsupported store status.")
    event(record, "operator_observed_" + status, evidence)
    record["state"] = status


def reconcile(record, build_id, evidence):
    # Also from running: a mistyped or deleted build ID can never be polled to an end.
    require(record, "starting", "start_uncertain", "running", "cancel_requested")
    ident(build_id)
    event(record, "operator_reconciled_exact_provider_build", evidence)
    record["events"][-1].update(previous_build_id=record["build_id"], build_id=build_id)
    record["build_id"] = build_id
    record["provider_status"] = None
    record["state"] = "running"


def reconcile_no_build(record, evidence):
    require(record, "starting", "start_uncertain")
    event(record, "operator_confirmed_no_provider_build_or_store_effect", evidence)
    record["state"] = "withdrawn"


def withdraw(record, evidence):
    require(record, "draft", "approved", "running", "cancel_requested", "build_finished", "test_verified", "build_failed", "production_approved", "store_submitted")
    unresolved = record["state"] in ("running", "cancel_requested")
    event(record, "operator_withdrew_confirmed_no_active_build" if unresolved else "operator_withdrew_no_store_rollback", evidence)
    record["state"] = "withdrawn"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("init", "prepare"):
        sub.add_parser(command).add_argument("--plan", type=Path, required=True)
    sub.add_parser("report")
    for command in ("approve-test", "start", "poll", "cancel", "confirm-test", "approve-production", "record-store", "reconcile", "reconcile-no-build", "withdraw"):
        p = sub.add_parser(command)
        p.add_argument("--id", required=True)
        if command in ("approve-test", "confirm-test", "approve-production", "record-store", "reconcile", "reconcile-no-build", "withdraw"):
            p.add_argument("--evidence", required=True)
            p.add_argument("--human-confirmation", action="store_true", required=True)
        if command == "start":
            p.add_argument("--repo", type=Path, required=True)
        if command == "record-store":
            p.add_argument("--status", choices=("store_submitted", "released"), required=True)
        if command == "reconcile":
            p.add_argument("--build-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            initialize(args.root, common.read_json(args.plan))
            return 0
        with ledger(args.root) as state:
            if args.command == "report":
                print(json.dumps(state, ensure_ascii=False, indent=2))
                return 0
            if args.command == "prepare":
                add(state, common.read_json(args.plan))
            else:
                record = state["releases"].get(ident(args.id))
                if record is None:
                    raise FactoryError("Unknown release ID.")
                c = args.command
                if c == "approve-test": approve(state, record, args.evidence)
                elif c == "start": start(args.root, state, record, args.repo, Codemagic(os.environ.get("CODEMAGIC_API_TOKEN")))
                elif c == "poll": poll(record, Codemagic(os.environ.get("CODEMAGIC_API_TOKEN")))
                elif c == "cancel": cancel(args.root, state, record, Codemagic(os.environ.get("CODEMAGIC_API_TOKEN")))
                elif c == "confirm-test": confirm_test(record, args.evidence)
                elif c == "approve-production": approve_production(record, args.evidence)
                elif c == "record-store": record_store(record, args.status, args.evidence)
                elif c == "reconcile":
                    if any(r is not record and r["build_id"] == args.build_id for r in state["releases"].values()):
                        raise FactoryError("Build ID already recorded for another release.")
                    reconcile(record, args.build_id, args.evidence)
                elif c == "reconcile-no-build": reconcile_no_build(record, args.evidence)
                elif c == "withdraw": withdraw(record, args.evidence)
            common.write_state(args.root, state)
        return 0
    except (FactoryError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Release refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
