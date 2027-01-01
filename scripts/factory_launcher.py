"""Bounded, opt-in worker supervisor for trusted, isolated WSL/Linux environments.

The launcher owns the scheduler lease, process group and checkpoint. CLI adapters
never approve design/Gate 2, merge, push, or fall back to another provider.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import importlib.util
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time

import agent_bridge as bridge
import factory_scheduler as scheduler
import factory_worktree as wt
from factory_worktree import FactoryError
# Compatibility exports for existing consumers.
from factory_common import atomic_json, launcher_lock, scoped_dirty, stop_signals

MAX_LOG = 4 * 1024 * 1024
MAX_RESULT = 64 * 1024
MAX_PENDING_REVIEWS = 3
POLL = 0.2


class RecoveryRequired(RuntimeError):
    """Container/process state uncertain: retain scheduler lease."""

SCHEMA = {"type": "object", "properties": {
    "status": {"type": "string", "enum": ["ready", "blocked", "provider_unavailable"]},
    "detail": {"type": "string"}},
    "required": ["status", "detail"], "additionalProperties": False}


def bounded_int(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise FactoryError(f"Expected integer in range {low}–{high}.")
    return value


def validate_plan(plan, state):
    if not isinstance(plan, dict) or set(plan) != {"batch_seconds", "worker_seconds", "max_starts", "max_pending_reviews", "tasks"}:
        raise FactoryError("Invalid launcher plan fields.")
    bounded_int(plan["batch_seconds"], 1, 12 * 3600)
    bounded_int(plan["worker_seconds"], 1, 3600)
    bounded_int(plan["max_starts"], 1, scheduler.MAX_TASKS)
    bounded_int(plan["max_pending_reviews"], 1, MAX_PENDING_REVIEWS)
    tasks = plan["tasks"]
    if not isinstance(tasks, dict) or not 1 <= len(tasks) <= scheduler.MAX_TASKS:
        raise FactoryError("Invalid launcher task list.")
    for task_id, item in tasks.items():
        task, _ = scheduler.get_task(state, task_id)
        if task.get("kind", "implementation") != "implementation":
            raise FactoryError("Asset features must use the dedicated asset publisher, not a coding worker.")
        if not isinstance(item, dict) or set(item) != {"base", "provider", "paths", "gate1_evidence", "instruction", "resume_evidence"}:
            raise FactoryError("Invalid approved task specification.")
        if any(item[key] != task[key] for key in ("base", "provider", "paths", "gate1_evidence")):
            raise FactoryError("Approved task changed; renew launcher plan.")
        instruction = item["instruction"]
        if not isinstance(instruction, str) or not instruction.strip() or len(instruction.encode("utf-8")) > 16384 or "\0" in instruction:
            raise FactoryError("Empty or oversized worker instruction.")
        if item["resume_evidence"] is not None:
            scheduler.nonempty(item["resume_evidence"])
    return plan


def handoff(root, prior, replacement, task_id, head, evidence, confirmed):
    """Operator-only reassignment. No worker, lease, approval or retry is created."""
    if confirmed is not True:
        raise FactoryError("Human authorization for this provider and snapshot is required.")
    scheduler.nonempty(evidence)
    wt.commit_id(head)
    with launcher_lock(root), scheduler.locked(root) as state:
        nightly = root / "nightly"
        if (nightly / "approval.json").exists() and not (nightly / "paused").is_file():
            raise FactoryError("Pause the armed nightly schedule before changing provider.")
        if any(r["status"] in ("running", "provisioning") for r in state["records"].values()):
            raise FactoryError("Reconcile outstanding leases before handoff.")
        task, record = scheduler.get_task(state, task_id)
        validate_plan(prior, state)
        if task_id not in prior["tasks"] or record["status"] not in ("pending", "blocked"):
            raise FactoryError("Only planned pending or blocked tasks can change provider.")
        source = task["provider"]
        target = "codex" if source == "claude" else "claude"
        blocked = record["status"] == "blocked"
        if blocked:
            repo = Path(state["repo"])
            actual = wt.verify_checkout(repo, root, task_id, task["base"])
            if actual != head or not wt.clean(wt.worktree_path(root, task_id)):
                raise FactoryError("Expected clean, approved checkpoint.")
            if head != task["base"]:
                wt.verify_changes(repo, root, task_id, task["base"], task["paths"])
        elif head != task["base"]:
            raise FactoryError("Pending task requires the approved base.")
        # Only the selected provider and explicit restart evidence may change.
        item = dict(prior["tasks"][task_id], provider=target)
        task["provider"] = target
        validate_plan(replacement, state)
        if task_id not in replacement["tasks"]:
            raise FactoryError("Replacement plan omits handoff task.")
        new_item = replacement["tasks"][task_id]
        if blocked:
            item["resume_evidence"] = scheduler.nonempty(new_item["resume_evidence"])
        elif new_item["resume_evidence"] is not None:
            raise FactoryError("Pending tasks cannot resume.")
        if replacement != dict(prior, tasks={**prior["tasks"], task_id: item}):
            raise FactoryError("Handoff cannot change instructions, limits or other tasks.")
        if blocked:
            record["head"] = head
        scheduler.event(state, task_id, "handoff", f"{source} -> {target} at {head}: {evidence}")
        scheduler.write_state(root, state)
        return {"id": task_id, "provider": target, "status": record["status"], "head": head}


def run_dir(root, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise FactoryError("Invalid run id.")
    path = wt.canonical_dir(root / "runs" / run_id)
    scheduler.private_root(path)
    return path


def request_stop(root, run_id, task_id=None):
    scheduler.private_root(root)
    folder = run_dir(root, run_id)
    receipt = scheduler.read_json(folder / "report.json")
    if receipt["status"] != "running":
        raise FactoryError("Run is not active.")
    if task_id is not None:
        wt.feature_id(task_id)
        if task_id not in receipt["tasks"]:
            raise FactoryError("Task not in this run.")
    marker = folder / ("stop-" + task_id if task_id else "stop")
    fd = os.open(marker, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    os.close(fd)


def stopped(folder, task_id=None):
    return (folder / "stop").exists() or (task_id is not None and (folder / ("stop-" + task_id)).exists())


def result_value(value):
    if not isinstance(value, dict) or set(value) != {"status", "detail"} or value["status"] not in SCHEMA["properties"]["status"]["enum"]:
        raise FactoryError("Invalid worker result.")
    detail = value["detail"]
    if isinstance(detail, str) and len(detail) > 1000:  # a long summary is no reason to lose the work
        detail = detail[:999] + "…"
    scheduler.nonempty(detail)
    return {**value, "detail": detail}


def turn_limited(worker):
    """Claude ended at its own turn limit: a large task, not a login or allowance problem."""
    if worker.claim.get("provider") != "claude":
        return False
    try:
        envelope = scheduler.read_json(worker.directory / "stdout.log", MAX_LOG)
    except (FactoryError, OSError, ValueError):
        return False  # no readable envelope: treated as the CLI failure it already is
    return isinstance(envelope, dict) and envelope.get("subtype") == "error_max_turns"


class Adapter:
    """Only provider-specific authentication/command/receipt handling lives here."""

    def __init__(self, provider):
        self.provider = provider
        self.env = bridge.subscription_env()
        self.executable = shutil.which(provider, path=self.env.get("PATH", os.defpath))

    def authenticate(self, cwd, timeout):
        if not self.executable:
            return False
        if self.provider == "codex":
            command = [self.executable, "-c", 'forced_login_method="chatgpt"', "login", "status"]
        else:
            command = [self.executable, "auth", "status"]
        try:
            code, out, err = bridge.run_process(command, cwd, self.env, timeout)
            if code:
                return False
            if self.provider == "codex":
                return (out + err).strip() == b"Logged in using ChatGPT"
            value = json.loads(out)
            return (isinstance(value, dict) and value.get("loggedIn") is True
                    and value.get("authMethod") == "claude.ai"
                    and value.get("apiProvider") == "firstParty"
                    and value.get("subscriptionType") in ("pro", "max", "team", "enterprise"))
        except (OSError, ValueError, subprocess.TimeoutExpired):
            return False

    def command(self, directory):
        if not self.executable:
            raise FactoryError("Worker executable missing.")
        if self.provider == "codex":
            # Codex 0.180.0 reported "approval: on-request" when given the global -a flag.
            return [self.executable, "exec", "-c", 'approval_policy="never"', "--sandbox", "workspace-write",
                    "--ephemeral", "--ignore-user-config", "-c", 'forced_login_method="chatgpt"',
                    "-c", 'model_provider="openai"', "-c", 'web_search="disabled"',
                    "-c", "sandbox_workspace_write.network_access=false",
                    "--output-schema", str(directory / "schema.json"),
                    "-o", str(directory / "result.json"), "-"]
        # Inherit effective permission mode, settings and hooks; no allow-all or
        # permission-mode override. Noninteractive denial is a stopping point.
        return [self.executable, "-p", "--output-format", "json", "--max-turns", "30",
                "--no-session-persistence", "--json-schema", json.dumps(SCHEMA)]

    def result(self, directory):
        if self.provider == "codex":
            return result_value(scheduler.read_json(directory / "result.json", MAX_RESULT))
        envelope = scheduler.read_json(directory / "stdout.log", MAX_LOG)
        if (not isinstance(envelope, dict) or envelope.get("type") != "result"
                or envelope.get("subtype") != "success" or envelope.get("is_error") is not False):
            raise FactoryError("Claude did not return a successful execution envelope.")
        # A missing denial receipt is not proof of no denials.
        denials = envelope.get("permission_denials")
        if denials != []:
            # Tool names only: denied input can contain code or paths.
            names = {d["tool_name"] for d in denials if isinstance(d, dict) and isinstance(d.get("tool_name"), str)
                     and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", d["tool_name"])} if isinstance(denials, list) else set()
            problem = FactoryError("Claude permission denial or missing denial receipt"
                                   + (" (" + ", ".join(sorted(names)[:5]) + ")" if names else "") + "; nothing imported.")
            problem.outcome = "permission_denied"
            raise problem
        return result_value(envelope.get("structured_output"))


def prompt(claim, task, item):
    return (
        "Implement only this operator-approved feature using the existing design, implement, "
        "test-design and consistency-check workflows as applicable. Existing CLAUDE.md, AGENTS.md, "
        "permission settings and quality gates remain authoritative. Do not change shared backlog/state, "
        "permission settings, hooks, credentials, dependencies outside scope, Git refs or index. "
        "Do not commit, push, merge, deploy, contact unapproved tools, incur paid usage or request "
        "privilege escalation. The coordinator will checkpoint validated file changes. If a required "
        "action is denied, ambiguous, exceeds scope, or tests fail, return blocked with a non-secret "
        "reason; never fake success. Return ready only after actual implementation and tests; review "
        "and Gate 2 are independently checked later. Return provider_unavailable if subscription "
        "access is unavailable. No secrets in output. The coordinator has already verified the checkpoint. "
        "An isolated workspace has no usable Git metadata by design; that alone is not a reason for blocked.\n"
        + ("Create and change files only with the Write and Edit tools, never with shell redirection or heredocs, "
           "and run one short command per Bash call. Never write outside the workspace, including /tmp, "
           "and create no scratch files: run extra checks as short `python3 -c` commands or as tests in an "
           "allowed path. Any denied call blocks the whole result, even if you "
           "recover from it.\n" if task["provider"] == "claude" else "")
        + json.dumps({"feature": claim["id"], "base": claim["base"], "checkpoint": claim.get("head", claim["base"]),
                      "paths": task["paths"], "gate1_evidence": task["gate1_evidence"],
                      "instruction": item["instruction"], "resume_evidence": item["resume_evidence"]},
                     ensure_ascii=False)
    )


def checkpoint(root, state, claim, detail, hooks=True):
    task, record = scheduler.running_record(state, claim["id"], claim["lease"])
    repo = Path(state["repo"])
    path = Path(claim["worktree"])
    if wt.verify_checkout(repo, root, claim["id"], task["base"]) != record["head"]:
        raise FactoryError("Worker changed HEAD; manual inspection required.")
    paths = scoped_dirty(path, task["paths"])
    if paths:
        # Exact validated paths only, no git add -A. Project hooks stay enabled for native
        # workers. After an isolated worker they would run its files here, on the host.
        wt.git(path, "--literal-pathspecs", "add", "--", *paths)
        commit = ["commit", "-m", "Factory checkpoint " + claim["id"]]
        wt.git(path, *commit, hooks=hooks, agent=not hooks)
    head = wt.verify_checkout(repo, root, claim["id"], task["base"])
    scheduler.submit(root, state, claim["id"], claim["lease"], head, detail)


@dataclass
class Worker:
    claim: dict
    adapter: Adapter
    directory: Path
    process: subprocess.Popen
    deadline: float

    def terminate(self):
        if self.process.returncode is not None:
            return
        # Only signal the process group created by this live supervisor, never
        # blindly kill a PID recovered from a persisted receipt.
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        # Do not reap the leader before signalling the group; keeping its
        # PID reserved prevents signalling a recycled process group.
        time.sleep(POLL)
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait(timeout=5)

    def poll(self, folder, batch_deadline):
        if stopped(folder, self.claim["id"]):
            return "stopped"
        if time.monotonic() >= min(self.deadline, batch_deadline):
            return "timed_out"
        if any((self.directory / name).stat().st_size > MAX_LOG for name in ("stdout.log", "stderr.log")):
            return "log_limit"
        info = os.waitid(os.P_PID, self.process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if info is None:
            return None
        return "exited" if info.si_code == os.CLD_EXITED and info.si_status == 0 else "cli_failed"


def start_worker(claim, task, item, adapter, folder, deadline):
    directory = folder / claim["id"]
    directory.mkdir(mode=0o700)
    (directory / "schema.json").write_text(json.dumps(SCHEMA), encoding="utf-8")
    # File stdin avoids pipe deadlock when a worker fails before consuming input.
    with tempfile.TemporaryFile() as input_file, (directory / "stdout.log").open("xb") as out, (directory / "stderr.log").open("xb") as err:
        input_file.write(prompt(claim, task, item).encode("utf-8"))
        input_file.seek(0)
        proc = subprocess.Popen(adapter.command(directory), cwd=claim["worktree"], env=adapter.env,
                                stdin=input_file, stdout=out, stderr=err, start_new_session=True)
    return Worker(claim, adapter, directory, proc, deadline)


def block(root, claim, reason):
    with scheduler.locked(root) as state:
        scheduler.block(root, state, claim["id"], claim["lease"], reason)


def supervise(root, plan, folder, backend=None, stop_requested=None):
    # Closing the terminal or a plain kill stops the workers like an operator stop.
    with stop_signals(signal.SIGTERM, signal.SIGHUP) as signals:
        return run_batch(root, plan, folder, backend, signals,
                         lambda: bool(signals) or (stop_requested is not None and stop_requested()))


def run_batch(root, plan, folder, backend, signals, stop_requested):
    deadline = time.monotonic() + plan["batch_seconds"]
    report = {"run_id": folder.name, "status": "running", "tasks": {k: "pending" for k in plan["tasks"]},
              "provider_holds": [], "started": 0}
    active = {}
    held = set()
    attempted = set()

    def halt(task_id=None):
        if stop_requested():
            fd = os.open(folder / "stop", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        return stopped(folder, task_id)

    def interruption(task_id):
        if halt(task_id):
            return "stopped"
        return "timed_out" if time.monotonic() >= deadline else None

    def save():
        report["provider_holds"] = sorted(held)
        atomic_json(folder / "report.json", report)

    def explain(task_id, problem):
        """Keep the cause in the private run folder and return it for the block reason."""
        text = (type(problem).__name__ + ": " + str(problem)) if isinstance(problem, Exception) else problem
        if not isinstance(text, str) or not text:
            return ""
        with (folder / (task_id + "-errors.txt")).open("a", encoding="utf-8") as out:
            out.write(text + "\n")
        return " Cause: " + text[:500]

    save()
    print(json.dumps({"run_id": folder.name, "report": str(folder / "report.json")}), flush=True)
    normal = False
    uncertain = False
    try:
        while True:
            halt()
            for task_id, worker in list(active.items()):
                outcome = worker.poll(folder, deadline)
                if outcome is None:
                    continue
                worker.terminate()
                cause = ""
                # If termination cannot be confirmed, leave the lease running.
                if outcome == "exited" and backend is not None:
                    try:
                        if worker.adapter.result(worker.directory)["status"] == "ready":
                            # Checked in the background: stops and other workers stay supervised.
                            backend.begin_check(worker, plan["tasks"][task_id]["paths"])
                            continue
                    except (FactoryError, OSError, ValueError) as exc:
                        outcome = getattr(exc, "outcome", "checkpoint_or_result_rejected")
                        cause = explain(task_id, exc)
                del active[task_id]
                if outcome in ("exited", "checked"):
                    try:
                        value = worker.adapter.result(worker.directory)
                        if value["status"] == "ready":
                            with scheduler.locked(root) as state:
                                note = (backend.collect(worker, root, state, lambda: interruption(task_id))
                                        if backend is not None else None)
                                checkpoint(root, state, worker.claim, "Worker reported ready; private run " + folder.name
                                           + "/" + task_id + "; independently verify tests and Gate 2." + (" " + note if note else "")
                                           + ("" if backend is None else " Project Git hooks were not run on this commit."),
                                           hooks=backend is None)
                            report["tasks"][task_id] = "submitted"
                            continue
                        if value["status"] == "provider_unavailable":
                            held.add(worker.claim["provider"])
                        outcome = value["status"]
                    except (FactoryError, OSError, ValueError) as exc:
                        outcome = getattr(exc, "outcome", "checkpoint_or_result_rejected")
                        cause = explain(task_id, exc)
                elif outcome == "cli_failed":
                    if turn_limited(worker):
                        outcome = "turn_limit"
                    else:
                        held.add(worker.claim["provider"])
                block(root, worker.claim, "Launcher: " + outcome + "; inspect private run " + folder.name + "/" + task_id + "." + cause)
                report["tasks"][task_id] = outcome
            save()
            if halt() or time.monotonic() >= deadline:
                if not active:
                    break
                time.sleep(POLL)
                continue
            launched = False
            if report["started"] < plan["max_starts"]:
                with scheduler.locked(root) as state:
                    validate_plan(plan, state)
                    # Conservative reservation: no more than three possible
                    # pending human reviews, including currently executing jobs.
                    reservations = sum(r["status"] in ("submitted", "running", "provisioning")
                                       for r in state["records"].values())
                    candidates = []
                    if reservations < plan["max_pending_reviews"]:
                        for task in state["manifest"]["tasks"]:
                            task_id = task["id"]
                            if task_id not in plan["tasks"] or task_id in attempted or halt(task_id):
                                continue
                            if backend is not None and not backend.available(task["provider"], active):
                                report["tasks"][task_id] = "provider_busy"
                                continue
                            if task["provider"] in held:
                                report["tasks"][task_id] = "provider_held"
                                continue
                            item = plan["tasks"][task_id]
                            reason = scheduler.readiness(state, task, resume=item["resume_evidence"] is not None)
                            report["tasks"][task_id] = reason
                            if reason == "ready":
                                candidates.append(task)
                    else:
                        for task_id in plan["tasks"]:
                            if task_id not in attempted:
                                report["tasks"][task_id] = "review_limit"
                if candidates:
                    task = candidates[0]
                    task_id = task["id"]
                    attempted.add(task_id)
                    adapter = Adapter(task["provider"]) if backend is None else backend.adapter(task["provider"])
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not adapter.authenticate(folder, min(15, remaining)):
                        held.add(task["provider"])
                        report["tasks"][task_id] = "subscription_auth_unconfirmed"
                        explain(task_id, getattr(adapter, "reason", ""))
                        launched = True
                    elif not halt(task_id) and time.monotonic() < deadline:
                        item = plan["tasks"][task_id]
                        claim = None
                        try:
                            with scheduler.locked(root) as state:
                                validate_plan(plan, state)
                                if halt(task_id) or time.monotonic() >= deadline:
                                    raise FactoryError("Launch window closed before claim.")
                                if sum(r["status"] in ("submitted", "running", "provisioning") for r in state["records"].values()) >= plan["max_pending_reviews"]:
                                    raise FactoryError("Review capacity exhausted.")
                                claim = (scheduler.claim(root, state, task_id) if item["resume_evidence"] is None
                                         else scheduler.resume(root, state, task_id, item["resume_evidence"]))
                            report["started"] += 1
                            if halt(task_id) or time.monotonic() >= deadline:
                                block(root, claim, "Launcher stopped before worker start.")
                                report["tasks"][task_id] = "stopped"
                            elif not adapter.authenticate(Path(claim["worktree"]), min(15, max(0.1, deadline - time.monotonic()))):
                                held.add(task["provider"])
                                block(root, claim, "Subscription authentication not confirmed in worker checkout."
                                      + explain(task_id, getattr(adapter, "reason", "")))
                                report["tasks"][task_id] = "subscription_auth_unconfirmed"
                            elif halt(task_id) or time.monotonic() >= deadline:
                                block(root, claim, "Launcher stopped before worker start.")
                                report["tasks"][task_id] = "stopped"
                            else:
                                worker_deadline = min(deadline, time.monotonic() + plan["worker_seconds"])
                                if backend is None:
                                    active[task_id] = start_worker(claim, task, item, adapter, folder, worker_deadline)
                                else:
                                    worker = backend.start(claim, task, item, adapter, folder, worker_deadline,
                                        should_stop=lambda: halt(task_id) or time.monotonic() >= worker_deadline)
                                    if worker is None:
                                        block(root, claim, "Container start cancelled; no worker started.")
                                        report["tasks"][task_id] = "stopped"
                                    else:
                                        active[task_id] = worker
                                if task_id in active:
                                    report["tasks"][task_id] = "running"
                        except (FactoryError, OSError) as exc:
                            cause = explain(task_id, exc)
                            if claim is not None:
                                block(root, claim, "Launcher could not start worker; inspect checkpoint." + cause)
                            report["tasks"][task_id] = "launch_rejected"
                        launched = True
            if not active and not launched:
                break
            save()
            if not launched:
                time.sleep(POLL)
        if halt() or time.monotonic() >= deadline:
            # Say plainly that these never began; the last waiting reason would mislead.
            for task_id, status in report["tasks"].items():
                if task_id not in attempted and status in ("pending", "ready", "provider_busy", "parallel_limit"):
                    report["tasks"][task_id] = "not_started"
        normal = True
    except RecoveryRequired:
        uncertain = True
        raise
    finally:
        # Attempt cleanup for every child, even when one termination fails.
        recovery = uncertain
        for task_id, worker in active.items():
            try:
                worker.terminate()
                block(root, worker.claim, "Launcher interrupted; stopped process group; inspect checkpoint.")
                report["tasks"][task_id] = "interrupted"
            except (FactoryError, RecoveryRequired, OSError, subprocess.TimeoutExpired):
                recovery = True
                report["tasks"][task_id] = "recovery_required"
        report["status"] = "recovery_required" if recovery else ("finished" if normal and not signals else "interrupted")
        save()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run")
    p.add_argument("--plan", required=True, type=Path)
    p.add_argument("--isolated-environment-confirmed", action="store_true")
    p.add_argument("--subscription-only-confirmed", action="store_true")
    p.add_argument("--docker-config", type=Path, help="Operator-approved Docker execution configuration.")
    p = commands.add_parser("handoff", help="Operator-only provider change without starting work.")
    p.add_argument("--prior-plan", type=Path, required=True)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--task", required=True)
    p.add_argument("--head", required=True)
    p.add_argument("--evidence", required=True)
    p.add_argument("--human-confirmation", action="store_true")
    p = commands.add_parser("status")
    p.add_argument("--run-id", required=True)
    p = commands.add_parser("stop")
    p.add_argument("--run-id", required=True)
    p.add_argument("--task")
    args = parser.parse_args()
    try:
        root = wt.canonical_dir(args.root)
        scheduler.private_root(root)
        if args.command == "handoff":
            result = handoff(root, scheduler.read_json(args.prior_plan, 1024 * 1024),
                             scheduler.read_json(args.plan, 1024 * 1024), args.task,
                             args.head, args.evidence, args.human_confirmation)
            print(json.dumps(result))
            return 0
        if args.command == "status":
            print(json.dumps(scheduler.read_json(run_dir(root, args.run_id) / "report.json"), ensure_ascii=False))
            return 0
        if args.command == "stop":
            request_stop(root, args.run_id, args.task)
            print(json.dumps({"status": "stop_requested"}))
            return 0
        if not args.isolated_environment_confirmed or not args.subscription_only_confirmed:
            raise FactoryError("Operator must confirm isolated trusted execution and disabled paid usage.")
        if args.docker_config is not None and importlib.util.find_spec("factory_docker") is None:
            raise FactoryError("Docker backend module is not installed.")
        with launcher_lock(root):
            with scheduler.locked(root) as state:
                plan = validate_plan(scheduler.read_json(args.plan, 1024 * 1024), state)
                if any(r["status"] in ("running", "provisioning") for r in state["records"].values()):
                    raise FactoryError("Existing running/provisioning lease: reconcile before starting another batch.")
            runs = root / "runs"
            runs.mkdir(mode=0o700, exist_ok=True)
            scheduler.private_root(runs)
            folder = runs / secrets.token_hex(16)
            folder.mkdir(mode=0o700)
            backend = None
            if args.docker_config is not None:
                from factory_docker import DockerBackend
                backend = DockerBackend(scheduler.read_json(args.docker_config, 16384))
            report = supervise(root, plan, folder, backend=backend)
        print(json.dumps(report, ensure_ascii=False))
        return 0 if all(v == "submitted" for v in report["tasks"].values()) else 2
    except (FactoryError, RecoveryRequired, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}, ensure_ascii=False))
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.modules.setdefault("factory_launcher", sys.modules[__name__])
    sys.exit(main())
