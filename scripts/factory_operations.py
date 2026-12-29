"""Read-only operations observations, incidents and unapproved repair candidates.

No monitor management, worker start, Git mutation, external issue creation,
production remediation, raw log upload or paid AI calls.
"""
from __future__ import annotations

import argparse
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

import factory_common as common
import factory_worktree as wt
from factory_worktree import FactoryError

ENDPOINT = "https://api.uptimerobot.com/v3/monitors?limit=50"
INTERVAL = 300
STALE = 900
MAX_RESPONSE = 2 * 1024 * 1024
MAX_HISTORY = 500
STATUSES = {"ok", "alert", "unknown"}
KINDS = {"availability", "application_log", "dependency", "security"}
API_STATES = {"UP": "ok", "DOWN": "alert", "LOOKS_DOWN": "unknown",
              "PAUSED": "unknown", "STARTED": "unknown"}
SAFE_REASONS = {"not_observed", "monitor_missing", "monitor_inconclusive", "observed",
                "api_error", "rate_limited", "invalid_response", "poll_interrupted"}


def now():
    return int(time.time())


def identifier(x):
    if not isinstance(x, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", x):
        raise FactoryError("Invalid check identifier.")
    return x


def config(value):
    if not isinstance(value, dict) or set(value) != {"schema", "checks"} or type(value["schema"]) is not int or value["schema"] != 1:
        raise FactoryError("Invalid operations config.")
    checks = value["checks"]
    if not isinstance(checks, list) or not 1 <= len(checks) <= 50:
        raise FactoryError("Require 1–50 checks.")
    ids, monitors = set(), set()
    for c in checks:
        if not isinstance(c, dict) or c.get("source") not in ("uptimerobot", "external"):
            raise FactoryError("Unsupported check source.")
        fields = {"id", "source", "kind", "repository"}
        if c["source"] == "uptimerobot":
            fields.add("monitor_id")
        if set(c) != fields or c["kind"] not in KINDS:
            raise FactoryError("Invalid check fields.")
        k = identifier(c["id"])
        if k in ids:
            raise FactoryError("Duplicate check.")
        ids.add(k)
        repo = c["repository"]
        if not isinstance(repo, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repo) or any(x in (".", "..") for x in repo.split("/")):
            raise FactoryError("Use an approved repository slug, not a URL.")
        if c["source"] == "uptimerobot":
            m = c["monitor_id"]
            if type(m) is not int or not 1 <= m <= 2**53-1 or m in monitors or c["kind"] != "availability":
                raise FactoryError("Invalid/duplicate UptimeRobot monitor ID.")
            monitors.add(m)
    return value


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def init(root, value):
    wt.canonical_dir(root, require_exists=False)
    value = config(value)
    root.mkdir(mode=0o700)
    state = {"schema": 1, "config": value, "config_sha256": fingerprint(value),
             "next_poll": 0, "poll_status": "not_observed", "sequence": 0,
             "checks": {c["id"]: {"status": "unknown", "reason": "not_observed", "observed_at": None,
                                      "streak": 0, "active": None} for c in value["checks"]},
             "incidents": []}
    common.write_state(root, state)


def load(root):
    state = common.read_json(root / "state.json")
    if not isinstance(state, dict) or state.get("schema") != 1 or fingerprint(config(state["config"])) != state.get("config_sha256"):
        raise FactoryError("Operations config drift.")
    if set(state["checks"]) != {c["id"] for c in state["config"]["checks"]}:
        raise FactoryError("Operations check drift.")
    return state


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        # Never forward the Bearer token across redirects.
        return None


class PollError(FactoryError):
    def __init__(self, reason, delay=INTERVAL):
        super().__init__(reason)
        self.reason = reason
        self.delay = delay


def retry_delay(value, at):
    if not value:
        return INTERVAL
    try:
        if re.fullmatch(r"[0-9]{1,12}", value):
            return max(INTERVAL, int(value))
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(INTERVAL, int(date.timestamp()) - at + 1)
    except (ValueError, TypeError, OverflowError):
        return INTERVAL


def fetch(token, at):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,4096}", token):
        raise FactoryError("Set a valid read-only UPTIMEROBOT_API_KEY on the trusted controller.")
    req = Request(ENDPOINT, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}, method="GET")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=15) as response:
            if response.status != 200:
                raise PollError("api_error")
            body = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        delay = retry_delay(exc.headers.get("Retry-After"), at) if exc.code == 429 else INTERVAL
        exc.close()
        raise PollError("rate_limited" if exc.code == 429 else "api_error", delay) from None
    except (URLError, OSError, TimeoutError, HTTPException):
        raise PollError("api_error") from None
    if len(body) > MAX_RESPONSE:
        raise PollError("invalid_response")
    try:
        return json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        raise PollError("invalid_response") from None


def normalize(payload, expected):
    # One page only; the free plan permits 50 monitors. Do not follow URLs from
    # API responses or silently interpret omitted/paginated monitors as DOWN.
    if not isinstance(payload, dict) or "nextLink" not in payload or payload["nextLink"] is not None or not isinstance(payload.get("data"), list) or len(payload["data"]) > 50:
        raise PollError("invalid_response")
    observed = {}
    for item in payload["data"]:
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or item["id"] in observed or not isinstance(item.get("status"), str):
            raise PollError("invalid_response")
        observed[item["id"]] = API_STATES.get(item["status"], "unknown")
    return {key: (observed[m], "observed" if observed[m] != "unknown" else "monitor_inconclusive")
            if m in observed else ("unknown", "monitor_missing") for key, m in expected.items()}


def observe(state, key, status, reason, at):
    if status not in STATUSES or reason not in SAFE_REASONS:
        raise FactoryError("Invalid observation.")
    c = state["checks"][key]
    previous = c["observed_at"]
    if previous is not None and at - previous < INTERVAL:
        raise FactoryError("Observation interval too short or clock moved backwards.")
    contiguous = previous is not None and at - previous <= STALE and c["status"] == status
    c["streak"] = min(2, c["streak"] + 1) if contiguous and status != "unknown" else (0 if status == "unknown" else 1)
    c.update(status=status, reason=reason, observed_at=at)
    if c["streak"] >= 2 and status == "alert" and c["active"] is None:
        if len(state["incidents"]) >= MAX_HISTORY:
            raise FactoryError("Incident ledger capacity reached; archive and rotate manually.")
        state["sequence"] += 1
        incident = {"id": "ops-" + str(state["sequence"]), "check": key,
                    "opened_at": at, "closed_at": None}
        state["incidents"].append(incident)
        c["active"] = incident["id"]
    if c["streak"] >= 2 and status == "ok" and c["active"] is not None:
        incident = next(x for x in state["incidents"] if x["id"] == c["active"])
        incident["closed_at"] = at
        c["active"] = None


def poll(root, state, token, at=None, reader=fetch):
    at = now() if at is None else at
    if at < state["next_poll"]:
        raise FactoryError("Poll cooldown active; no request sent.")
    expected = {c["id"]: c["monitor_id"] for c in state["config"]["checks"] if c["source"] == "uptimerobot"}
    if not expected:
        raise FactoryError("No UptimeRobot checks configured.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,4096}", token):
        raise FactoryError("Set a read-only UPTIMEROBOT_API_KEY.")
    # A prior interrupted poll breaks the consecutive observation chain.
    if state["poll_status"] == "poll_interrupted":
        for key in expected:
            state["checks"][key].update(status="unknown", reason="poll_interrupted", streak=0)
    # Persist intent/rate cap before network access, even if interrupted.
    state["next_poll"] = at + INTERVAL
    state["poll_status"] = "poll_interrupted"
    common.write_state(root, state)
    try:
        observations = normalize(reader(token, at), expected)
    except PollError as exc:
        observations = {k: ("unknown", exc.reason) for k in expected}
        state["next_poll"] = max(state["next_poll"], at + exc.delay)
        state["poll_status"] = exc.reason
    else:
        state["poll_status"] = "observed"
    for key, (status, reason) in observations.items():
        observe(state, key, status, reason, at)
    common.write_state(root, state)
    return state["poll_status"] == "observed" and all(x[0] != "unknown" for x in observations.values())


def ingest(root, state, value, at=None):
    # Trusted operator-supplied normalized signals only; not raw logs, CVE
    # scanner output, untrusted alert messages, or a network webhook.
    at = now() if at is None else at
    if not isinstance(value, dict) or set(value) != {"check", "observed_at", "status"}:
        raise FactoryError("Use exact normalized observation fields; no raw data.")
    key = identifier(value["check"])
    checks = {c["id"]: c for c in state["config"]["checks"]}
    if key not in checks or checks[key]["source"] != "external" or value["status"] not in STATUSES:
        raise FactoryError("Invalid external check/status.")
    ts = value["observed_at"]
    if type(ts) is not int or ts > at or at - ts > INTERVAL:
        raise FactoryError("External observation must be fresh and not future-dated.")
    observe(state, key, value["status"], "observed", ts)
    common.write_state(root, state)


def report(state, at=None):
    at = now() if at is None else at
    checks, drafts = [], []
    for c in state["config"]["checks"]:
        r = state["checks"][c["id"]]
        stale = (r["observed_at"] is None or not 0 <= at - r["observed_at"] <= STALE
                 or c["source"] == "uptimerobot" and state["poll_status"] == "poll_interrupted")
        status = "unknown" if stale else r["status"]
        row = {"check": c["id"], "kind": c["kind"], "source": c["source"], "repository": c["repository"],
               "status": status, "stale": stale, "reason": r["reason"], "observed_at": r["observed_at"], "active_incident": r["active"]}
        checks.append(row)
        if r["active"]:
            incident = next(x for x in state["incidents"] if x["id"] == r["active"])
            drafts.append({"id": incident["id"], "repository": c["repository"], "check": c["id"],
                           "kind": c["kind"], "opened_at": incident["opened_at"], "current_status": status,
                           "state": "unapproved", "requires": ["verify incident and scope", "review sanitized evidence",
                           "requirements and Gate 1", "operator-approved scheduler manifest"],
                           "suggested_action": "Investigate in isolated feature worktree after approval; no production access."})
    return {"poll_status": state["poll_status"], "next_poll": state["next_poll"], "checks": checks,
            "incidents": state["incidents"], "repair_candidates": drafts}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("init").add_argument("--config", type=Path, required=True)
    subs.add_parser("report")
    p = subs.add_parser("poll")
    p.add_argument("--read-only-key-confirmed", action="store_true", required=True)
    p = subs.add_parser("ingest")
    p.add_argument("--observation", type=Path, required=True)
    p.add_argument("--operator-confirmation", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            init(args.root, common.read_json(args.config, 65536))
            return 0
        with common.launcher_lock(args.root):
            state = load(args.root)
            success = True
            if args.command == "poll":
                success = poll(args.root, state, os.environ.get("UPTIMEROBOT_API_KEY"))
            elif args.command == "ingest":
                ingest(args.root, state, common.read_json(args.observation, 4096))
            print(json.dumps(report(state), ensure_ascii=False, indent=2))
            return 0 if success else 2
    except (FactoryError, OSError, ValueError, KeyError, TypeError, RecursionError):
        # Do not echo provider bodies, OS paths, environment or invalid input.
        print("Operations operation refused or incomplete; inspect private report.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
