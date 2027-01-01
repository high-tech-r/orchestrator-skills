"""Launcher tests use fake CLI adapters plus actual subprocesses and Git."""
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
import test_factory_scheduler as fixtures


class FakeAdapter:
    unavailable = set()
    behaviors = {}

    def __init__(self, provider):
        self.provider = provider
        self.env = {"PATH": os.environ["PATH"]}

    def authenticate(self, cwd, timeout):
        return self.provider not in self.unavailable

    def command(self, directory):
        behavior = self.behaviors.get(directory.name, "ready")
        file = "src/a.txt" if directory.name == "F-001" else "src/b.txt"
        program = """
import json, pathlib, sys, time
directory, behavior, file = sys.argv[1:]
if behavior == "timeout":
    time.sleep(60)
elif behavior == "fail":
    sys.exit(9)
elif behavior == "blocked":
    pathlib.Path(directory, "result.json").write_text(json.dumps({"status":"blocked", "detail":"approval required"}))
else:
    if behavior == "escape":
        file = "src/outside.txt"
    pathlib.Path(file).write_text("implemented")
    pathlib.Path(directory, "result.json").write_text(json.dumps({"status":"ready", "detail":"fake test receipt"}))
"""
        return [sys.executable, "-c", program, str(directory), behavior, file]

    def result(self, directory):
        return launcher.result_value(json.loads((directory / "result.json").read_text()))


class LauncherTests(unittest.TestCase):
    # Reuse fixture helpers without inheriting and rerunning scheduler tests.
    setUp = fixtures.FactoryTests.setUp
    git = fixtures.FactoryTests.git
    task = fixtures.FactoryTests.task
    initialize = fixtures.FactoryTests.initialize
    report = fixtures.FactoryTests.report
    claim = fixtures.FactoryTests.claim

    def plan(self, **kwargs):
        with scheduler.locked(self.root) as state:
            tasks = {t["id"]: {**{k: t[k] for k in ("base", "provider", "paths", "gate1_evidence")},
                               "instruction": "Change file and test", "resume_evidence": None}
                     for t in state["manifest"]["tasks"]}
        return {"batch_seconds": 10, "worker_seconds": 3, "max_starts": 10, "max_pending_reviews": 3, "tasks": tasks, **kwargs}

    def run_fake(self, plan, behaviors=None, unavailable=()):
        FakeAdapter.unavailable = set(unavailable)
        FakeAdapter.behaviors = behaviors or {}
        folder = self.root / ("run-" + str(time.monotonic_ns()))
        folder.mkdir(mode=0o700)
        with patch.object(launcher, "Adapter", FakeAdapter):
            return launcher.supervise(self.root, plan, folder)

    def test_handoff_blocked_to_codex_preserves_gates(self):
        self.initialize(self.task("F-001", provider="claude", tier="A"))
        old = self.plan()
        self.run_fake(old, {"F-001": "blocked"})
        new = self.plan()
        new["tasks"]["F-001"].update(provider="codex", resume_evidence="stopped and inspected")
        result = launcher.handoff(self.root, old, new, "F-001", self.base, "approved transfer", True)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(self.report()["F-001"]["provider"], "codex")
        with scheduler.locked(self.root) as state:
            with self.assertRaises(wt.FactoryError):
                launcher.validate_plan(old, state)
        self.assertEqual(self.run_fake(new)["tasks"]["F-001"], "submitted")
        self.assertIsNone(self.report()["F-001"]["gate2_evidence"])
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)

    def test_handoff_reverse_preserves_design_wait(self):
        self.initialize(self.task("F-001", tier="S"))
        old, new = self.plan(), self.plan()
        new["tasks"]["F-001"]["provider"] = "claude"
        launcher.handoff(self.root, old, new, "F-001", self.base, "approved transfer", True)
        self.assertEqual(self.report()["F-001"]["readiness"], "design_approval_required")
        self.assertEqual(self.report()["F-001"]["provider"], "claude")

    def test_handoff_refusals_leave_state_unchanged(self):
        self.initialize(self.task("F-001", provider="claude"))
        old, new = self.plan(), self.plan()
        new["tasks"]["F-001"]["provider"] = "codex"
        before = (self.root / "state.json").read_bytes()

        def refused(plan, head=self.base, confirmed=True):
            with self.assertRaises(wt.FactoryError):
                launcher.handoff(self.root, old, plan, "F-001", head, "approved transfer", confirmed)
            self.assertEqual((self.root / "state.json").read_bytes(), before)

        refused(new, confirmed=False)
        refused(new, head="a" * 40)
        refused(dict(new, max_starts=11))
        new["tasks"]["F-001"]["instruction"] = "different task"
        refused(new)
        new["tasks"]["F-001"]["instruction"] = old["tasks"]["F-001"]["instruction"]
        (self.root / "nightly").mkdir(mode=0o700)
        (self.root / "nightly/approval.json").write_text("{}")
        refused(new)
        (self.root / "nightly/paused").touch()
        self.claim()
        before = (self.root / "state.json").read_bytes()
        refused(new)

    def test_handoff_dirty_or_changed_checkpoint_refused(self):
        self.initialize(self.task("F-001", provider="claude"))
        old, new = self.plan(), self.plan()
        self.run_fake(old, {"F-001": "blocked"})
        new["tasks"]["F-001"].update(provider="codex", resume_evidence="stopped and inspected")
        path = Path(self.report()["F-001"]["worktree"])
        source = path / "src/a.txt"
        source.write_text("dirty")
        with self.assertRaises(wt.FactoryError):
            launcher.handoff(self.root, old, new, "F-001", self.base, "approval", True)
        source.write_text("base\n")
        launcher.handoff(self.root, old, new, "F-001", self.base, "approval", True)
        source.write_text("later edit")
        self.git(path, "commit", "-am", "later edit")
        with scheduler.locked(self.root) as state, self.assertRaisesRegex(wt.FactoryError, "checkpoint changed"):
            scheduler.resume(self.root, state, "F-001", "resume")

    def test_parallel_checkpoints_and_no_main_change(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",), provider="claude"))
        r = self.run_fake(self.plan())
        self.assertEqual(r["tasks"], {"F-001": "submitted", "F-002": "submitted"})
        for item in self.report().values():
            self.assertEqual(item["status"], "submitted")
            self.assertIsNone(item["gate2_evidence"])
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)
        self.assertEqual((self.repo / "src/a.txt").read_text(), "base\n")

    def test_auth_failure_skips_provider_and_other_provider_runs(self):
        self.initialize(self.task("F-001", provider="claude"), self.task("F-002", ("src/b.txt",)))
        r = self.run_fake(self.plan(), unavailable=["claude"])
        self.assertEqual(r["tasks"]["F-001"], "subscription_auth_unconfirmed")
        self.assertEqual(r["tasks"]["F-002"], "submitted")
        self.assertEqual(self.report()["F-001"]["status"], "pending")
        self.assertEqual(r["provider_holds"], ["claude"])

    def test_failure_holds_provider_but_not_other_provider(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",), provider="claude"),
                        self.task("F-003", ("src/c.txt",)), parallel=1)
        r = self.run_fake(self.plan(), {"F-001": "fail"})
        self.assertEqual(r["tasks"], {"F-001": "cli_failed", "F-002": "submitted", "F-003": "provider_held"})
        self.assertEqual(self.report()["F-001"]["status"], "blocked")

    def test_blocked_and_timeout_release_slots(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)), parallel=1)
        r = self.run_fake(self.plan(worker_seconds=1), {"F-001": "timeout"})
        self.assertEqual(r["tasks"]["F-001"], "timed_out")
        self.assertEqual(r["tasks"]["F-002"], "submitted")
        self.assertEqual(self.report()["F-001"]["status"], "blocked")

    def test_explicit_resume_with_new_lease(self):
        self.initialize(self.task("F-001"))
        self.run_fake(self.plan(), {"F-001": "blocked"})
        plan = self.plan()
        plan["tasks"]["F-001"]["resume_evidence"] = "Operator checked old process stopped and checkpoint clean"
        r = self.run_fake(plan)
        self.assertEqual(r["tasks"]["F-001"], "submitted")
        self.assertEqual(self.report()["F-001"]["status"], "submitted")

    def test_out_of_scope_not_committed(self):
        self.initialize(self.task("F-001"))
        r = self.run_fake(self.plan(), {"F-001": "escape"})
        self.assertEqual(r["tasks"]["F-001"], "checkpoint_or_result_rejected")
        c = self.report()["F-001"]
        self.assertEqual(c["status"], "blocked")
        path = Path(c["worktree"])
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.base)
        self.assertTrue((path / "src/outside.txt").exists())

    def test_tier_s_waits_independent_task_runs(self):
        self.initialize(self.task("F-001", tier="S"), self.task("F-002", ("src/b.txt",)))
        r = self.run_fake(self.plan())
        self.assertEqual(r["tasks"]["F-001"], "design_approval_required")
        self.assertEqual(r["tasks"]["F-002"], "submitted")

    def test_plan_drift_refused(self):
        self.initialize(self.task("F-001"))
        p = self.plan()
        p["tasks"]["F-001"]["paths"] = ["src"]
        with scheduler.locked(self.root) as state:
            with self.assertRaises(wt.FactoryError):
                launcher.validate_plan(p, state)

    def test_stop_marker_and_lock(self):
        self.initialize(self.task("F-001"))
        runs = self.root / "runs"
        runs.mkdir(mode=0o700)
        folder = runs / ("a" * 32)
        folder.mkdir(mode=0o700)
        launcher.atomic_json(folder / "report.json", {"status": "running", "tasks": {"F-001": "running"}})
        launcher.request_stop(self.root, folder.name, "F-001")
        self.assertTrue(launcher.stopped(folder, "F-001"))
        self.assertFalse(launcher.stopped(folder))
        with launcher.launcher_lock(self.root):
            with self.assertRaises(wt.FactoryError):
                with launcher.launcher_lock(self.root):
                    pass

    def test_review_limit_reserves_slots(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)),
                        self.task("F-003", ("src/c.txt",)), self.task("F-004", ("src/d.txt",)), parallel=8)
        # Simulate three existing submitted/running reservations to test admission.
        plan = self.plan()
        with scheduler.locked(self.root) as state:
            for task_id in ("F-001", "F-002", "F-003"):
                scheduler.claim(self.root, state, task_id)
        r = self.run_fake(plan)
        self.assertEqual(r["started"], 0)
        self.assertEqual(r["tasks"]["F-004"], "review_limit")

    def test_live_stop_releases_slot_and_preserves_other_worker(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)), parallel=1)
        FakeAdapter.behaviors = {"F-001": "timeout"}
        FakeAdapter.unavailable = set()
        folder = self.root / "runs" / ("b" * 32)
        folder.parent.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        def stopper():
            limit = time.monotonic() + 4
            while time.monotonic() < limit:
                if (folder / "F-001" / "stdout.log").exists():
                    launcher.request_stop(self.root, folder.name, "F-001")
                    return
                time.sleep(0.02)
        thread = threading.Thread(target=stopper)
        thread.start()
        try:
            with patch.object(launcher, "Adapter", FakeAdapter):
                r = launcher.supervise(self.root, self.plan(), folder)
        finally:
            thread.join(timeout=5)
        self.assertEqual(r["tasks"]["F-001"], "stopped")
        self.assertEqual(r["tasks"]["F-002"], "submitted")

    def test_external_cutoff_stops_worker_and_prevents_next_claim(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)), parallel=1)
        FakeAdapter.behaviors = {"F-001": "timeout"}
        FakeAdapter.unavailable = set()
        folder = self.root / "cutoff"
        folder.mkdir(mode=0o700)
        # Marker exists only after the actual fake worker was started.
        with patch.object(launcher, "Adapter", FakeAdapter):
            r = launcher.supervise(self.root, self.plan(), folder,
                stop_requested=lambda: (folder / "F-001/stdout.log").exists())
        self.assertEqual(r["tasks"], {"F-001": "stopped", "F-002": "not_started"})
        self.assertEqual(self.report()["F-002"]["status"], "pending")

    def test_adapter_auth_and_flags(self):
        with patch.object(launcher.shutil, "which", return_value="/trusted/claude"), patch.object(
                launcher.bridge, "run_process", return_value=(0, b'{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty","subscriptionType":"max"}', b"")):
            adapter = launcher.Adapter("claude")
            self.assertTrue(adapter.authenticate(self.root, 1))
            command = adapter.command(self.root)
            self.assertNotIn("--permission-mode", command)
            self.assertNotIn("--dangerously-skip-permissions", command)
        with patch.object(launcher.shutil, "which", return_value="/trusted/codex"), patch.object(
                launcher.bridge, "run_process", return_value=(0, b"Logged in using API key", b"")):
            adapter = launcher.Adapter("codex")
            self.assertFalse(adapter.authenticate(self.root, 1))
            command = adapter.command(self.root)
            self.assertIn("workspace-write", command)
            self.assertNotIn("danger-full-access", command)

    def test_claude_denial_not_submitted(self):
        folder = self.home
        (folder / "stdout.log").write_text(json.dumps({"type": "result", "subtype": "success",
            "is_error": False, "permission_denials": [{"tool_name": "Bash"}],
            "structured_output": {"status": "ready", "detail": "not really"}}))
        with self.assertRaises(launcher.FactoryError) as caught:
            launcher.Adapter("claude").result(folder)
        self.assertEqual(caught.exception.outcome, "permission_denied")
        self.assertIn("(Bash)", str(caught.exception))

    def test_claude_denial_receipt_must_be_an_empty_list(self):
        envelope = {"type": "result", "subtype": "success", "is_error": False,
                    "structured_output": {"status": "ready", "detail": "x"}}
        bad = [{}, {"permission_denials": None}, {"permission_denials": {}}, {"permission_denials": "x"},
               {"permission_denials": [1]}, {"permission_denials": [{"tool_name": ["a"]}]},
               {"permission_denials": [{"tool_name": "a\nsecret b", "tool_input": {"command": "secret"}}]}]
        for extra in bad:
            with self.subTest(extra=extra):
                (self.home / "stdout.log").write_text(json.dumps({**envelope, **extra}))
                with self.assertRaises(launcher.FactoryError) as caught:
                    launcher.Adapter("claude").result(self.home)
                self.assertEqual(caught.exception.outcome, "permission_denied")
                self.assertNotIn("secret", str(caught.exception))
        (self.home / "stdout.log").write_text(json.dumps({**envelope, "permission_denials": []}))
        self.assertEqual(launcher.Adapter("claude").result(self.home)["status"], "ready")

    def test_prompt_explains_isolated_workspace_and_claude_tools(self):
        item = {"instruction": "x", "resume_evidence": None}
        for provider in ("codex", "claude"):
            task = {"provider": provider, "paths": ["a.py"], "gate1_evidence": "g.md"}
            text = launcher.prompt({"id": "F-001", "base": "0" * 40}, task, item)
            self.assertIn("no usable Git metadata by design", text)
            self.assertEqual("Write and Edit tools" in text, provider == "claude")
            self.assertEqual("Never write outside the workspace" in text, provider == "claude")
            self.assertEqual(json.loads(text.splitlines()[-1])["feature"], "F-001")

    def test_closed_terminal_and_kill_stop_workers_normally(self):
        for number in (signal.SIGHUP, signal.SIGTERM):
            with self.subTest(number=number):
                self.setUp()
                self.initialize(self.task("F-001"))
                folder = self.root / "signalled"
                folder.mkdir(mode=0o700)
                before = signal.getsignal(number)
                def sender():
                    limit = time.monotonic() + 4
                    while time.monotonic() < limit and not (folder / "F-001/stdout.log").exists():
                        time.sleep(0.02)
                    os.kill(os.getpid(), number)
                    os.kill(os.getpid(), number)  # terminal and parent may both send it
                FakeAdapter.behaviors, FakeAdapter.unavailable = {"F-001": "timeout"}, set()
                thread = threading.Thread(target=sender)
                with patch.object(launcher, "Adapter", FakeAdapter):
                    with launcher.stop_signals(number):  # a missing handler must fail this test, not end the run
                        thread.start()
                        r = launcher.supervise(self.root, self.plan(worker_seconds=6), folder)
                thread.join()
                self.assertEqual((r["status"], r["tasks"]["F-001"]), ("interrupted", "stopped"))
                self.assertEqual(self.report()["F-001"]["status"], "blocked")
                self.assertEqual(signal.getsignal(number), before)

    def test_turn_limit_is_not_a_provider_failure(self):
        self.initialize(self.task("F-001", provider="claude"), self.task("F-002", ("src/b.txt",), provider="claude"), parallel=1)
        original = FakeAdapter.command
        def command(adapter, directory):
            if directory.name == "F-001":
                return [sys.executable, "-c", "print('{\"type\":\"result\",\"subtype\":\"error_max_turns\",\"is_error\":true}'); raise SystemExit(1)"]
            return original(adapter, directory)
        with patch.object(FakeAdapter, "command", command):
            r = self.run_fake(self.plan())
        self.assertEqual(r["tasks"], {"F-001": "turn_limit", "F-002": "submitted"})
        self.assertEqual(r["provider_holds"], [])

    def test_long_summary_is_shortened_not_rejected(self):
        value = launcher.result_value({"status": "ready", "detail": "x" * 1200})
        self.assertEqual(len(value["detail"]), 1000)
        for bad in ("", " ", None, 5):
            with self.assertRaises(launcher.FactoryError):
                launcher.result_value({"status": "ready", "detail": bad})

    def test_operator_learns_why_a_start_or_result_was_refused(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)))
        original = FakeAdapter.command
        def command(adapter, directory):
            if directory.name == "F-002":
                raise launcher.FactoryError("executable is missing")
            return original(adapter, directory)
        with patch.object(FakeAdapter, "command", command):
            r = self.run_fake(self.plan(), {"F-001": "escape"})
        self.assertEqual(r["tasks"], {"F-001": "checkpoint_or_result_rejected", "F-002": "launch_rejected"})
        rows = self.report()
        self.assertIn("outside the approved scope", rows["F-001"]["reason"])
        self.assertIn("executable is missing", rows["F-002"]["reason"])
        self.assertEqual(len(list(self.root.glob("run-*/F-00?-errors.txt"))), 2)

    def test_project_hooks_run_only_for_native_workers(self):
        for hooks in (True, False):
            with self.subTest(hooks=hooks):
                self.setUp()
                marker = self.home / "hook-ran"
                self.initialize(self.task("F-001"))
                claim = self.claim()
                for name in ("pre-commit", "post-index-change", "post-commit", "reference-transaction"):
                    hook = self.repo / ".git/hooks" / name
                    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
                    hook.chmod(0o755)
                (Path(claim["worktree"]) / "src/a.txt").write_text("written by the worker")
                with scheduler.locked(self.root) as state:
                    launcher.checkpoint(self.root, state, claim, "test", hooks=hooks)
                self.assertEqual(marker.exists(), hooks)
                self.assertEqual(self.report()["F-001"]["status"], "submitted")


if __name__ == "__main__":
    unittest.main()
