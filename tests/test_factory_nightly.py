"""Nightly scheduling is tested against real temporary Git state, no models/Docker."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_nightly as nightly
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
import test_factory_scheduler as fixtures

SCHEDULE = {"timezone": "Asia/Tokyo", "first_night": "2026-12-29",
            "last_night": "2026-12-31", "start": "22:00", "end": "06:00"}
DOCKER = {"image": "sha256:" + "a" * 64, "network": "factory-net", "outbound": "factory-out", "egress_hosts": ["auth.example.com", "chat.example.com"],
          "namespace": "test"}
ARM_NOW = datetime(2026, 12, 29, 3, tzinfo=timezone.utc)
FIRST = datetime(2026, 12, 29, 13, 5, tzinfo=timezone.utc)
SECOND = datetime(2026, 12, 30, 13, 5, tzinfo=timezone.utc)


class NightlyTests(unittest.TestCase):
    setUp = fixtures.FactoryTests.setUp
    git = fixtures.FactoryTests.git
    task = fixtures.FactoryTests.task
    initialize = fixtures.FactoryTests.initialize
    claim = fixtures.FactoryTests.claim
    report = fixtures.FactoryTests.report

    def plan(self, **kwargs):
        with scheduler.locked(self.root) as state:
            tasks = {t["id"]: {**{k: t[k] for k in ("base", "provider", "paths", "gate1_evidence")},
                               "instruction": "Approved test feature", "resume_evidence": None}
                     for t in state["manifest"]["tasks"]}
        return {"batch_seconds": 36000, "worker_seconds": 600, "max_starts": 3,
                "max_pending_reviews": 3, "tasks": tasks, **kwargs}

    def arm(self, plan=None, schedule=None):
        return nightly.arm(self.root, schedule or SCHEDULE, plan or self.plan(), DOCKER,
                           "Operator reviewed live Docker acceptance test", True, True, ARM_NOW)

    def run_tick(self, at=FIRST, outcomes=None, holds=None, backend=None, supervisor=None):
        if supervisor is None:
            def supervisor(root, plan, run, backend, stop_requested):
                self.assertFalse(stop_requested())
                return {"status": "finished", "tasks": outcomes or {k: "ready" for k in plan["tasks"]},
                        "started": 0, "provider_holds": holds or []}
        return nightly.tick(self.root, now=lambda: at, backend_factory=backend or Mock(return_value=object()),
                            supervisor=supervisor)

    def test_jst_midnight_window_and_boundaries(self):
        s = nightly.validate_schedule(SCHEDULE)
        self.assertIsNone(nightly.active_window(s, datetime(2026, 12, 29, 12, 59, tzinfo=timezone.utc)))
        w = nightly.active_window(s, datetime(2026, 12, 29, 15, 30, tzinfo=timezone.utc))
        self.assertEqual(w.date, "2026-12-29")
        self.assertEqual((w.end - w.start).total_seconds(), 8 * 3600)
        self.assertIsNone(nightly.active_window(s, datetime(2026, 12, 29, 21, tzinfo=timezone.utc)))
        self.assertEqual(nightly.active_window(s, datetime(2026, 12, 31, 20, 59, tzinfo=timezone.utc)).date,
                         "2026-12-31")
        self.assertIsNone(nightly.active_window(s, datetime(2027, 1, 1, 13, tzinfo=timezone.utc)))

    def test_invalid_windows_and_dst(self):
        for override in ({"last_night": "2027-01-10"}, {"start": "08:00", "end": "23:00"},
                         {"start": "22:00", "end": "22:00"}, {"timezone": "Invalid/Zone"}):
            with self.assertRaises(wt.FactoryError):
                nightly.validate_schedule({**SCHEDULE, **override})
        s = {"timezone": "America/New_York", "first_night": "2026-11-01",
             "last_night": "2026-11-01", "start": "01:30", "end": "06:00"}
        with self.assertRaises(wt.FactoryError):
            nightly.window_for(s, nightly.iso_day(s["first_night"]))

    def test_unarmed_no_backend_and_outside_window(self):
        self.initialize(self.task("F-001"))
        backend = Mock()
        self.assertEqual(self.run_tick(backend=backend)["status"], "not_armed")
        self.arm()
        self.assertEqual(self.run_tick(ARM_NOW, backend=backend)["status"], "outside_window")
        backend.assert_not_called()

    def test_requires_explicit_confirmation_and_no_resume(self):
        self.initialize(self.task("F-001"))
        with self.assertRaises(wt.FactoryError):
            nightly.arm(self.root, SCHEDULE, self.plan(), DOCKER, "evidence", True, False, ARM_NOW)
        plan = self.plan()
        plan["tasks"]["F-001"]["resume_evidence"] = "manual only"
        with self.assertRaises(wt.FactoryError):
            self.arm(plan)

    def test_once_per_night_even_after_rearm(self):
        self.initialize(self.task("F-001"))
        self.arm()
        backend = Mock(return_value=object())
        self.assertEqual(self.run_tick(backend=backend)["status"], "finished")
        self.assertEqual(self.run_tick(backend=backend)["status"], "already_attempted")
        self.arm()
        self.assertEqual(self.run_tick(backend=backend)["status"], "already_attempted")
        self.assertEqual(backend.call_count, 1)

    def test_plan_frozen_and_window_budget_clamped(self):
        self.initialize(self.task("F-001"))
        plan = self.plan()
        self.arm(plan)
        plan["tasks"]["F-001"]["instruction"] = "Changed after approval"
        def supervisor(root, selected, run, backend, stop_requested):
            self.assertEqual(selected["tasks"]["F-001"]["instruction"], "Approved test feature")
            self.assertEqual(selected["batch_seconds"], 60)
            return {"status": "finished", "tasks": {"F-001": "pending"}, "started": 0, "provider_holds": []}
        at = datetime(2026, 12, 29, 20, 59, tzinfo=timezone.utc)
        self.assertEqual(self.run_tick(at, supervisor=supervisor)["status"], "finished")

    def test_manifest_drift_rejected_without_launch(self):
        self.initialize(self.task("F-001"))
        self.arm()
        with scheduler.locked(self.root) as state:
            state["manifest"]["max_parallel"] = 1
            scheduler.write_state(self.root, state)
        backend = Mock()
        result = self.run_tick(backend=backend)
        self.assertEqual(result["status"], "failed")
        backend.assert_not_called()
        self.assertEqual(self.run_tick(backend=backend)["status"], "already_attempted")

    def test_pause_stops_current_and_disables_future(self):
        self.initialize(self.task("F-001"))
        self.arm()
        def supervisor(root, plan, run, backend, stop_requested):
            self.assertFalse(stop_requested())
            nightly.pause(root)
            self.assertTrue(stop_requested())
            return {"status": "finished", "tasks": {"F-001": "stopped"}, "started": 0, "provider_holds": []}
        result = self.run_tick(supervisor=supervisor)
        self.assertEqual(result["status"], "finished")
        self.assertIn("一時停止", result["detail"])
        self.assertEqual(self.run_tick(SECOND)["status"], "paused")

    def test_absolute_window_cutoff_callback(self):
        self.initialize(self.task("F-001"))
        self.arm()
        current = [FIRST]
        def supervisor(root, plan, run, backend, stop_requested):
            self.assertFalse(stop_requested())
            current[0] = datetime(2026, 12, 29, 21, tzinfo=timezone.utc)
            self.assertTrue(stop_requested())
            return {"status": "finished", "tasks": {"F-001": "stopped"}, "started": 0, "provider_holds": []}
        result = nightly.tick(self.root, now=lambda: current[0], backend_factory=Mock(return_value=object()), supervisor=supervisor)
        self.assertEqual(result["status"], "finished")
        self.assertIn("終了時刻", result["detail"])

    def test_report_names_normal_end_and_work_that_never_began(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)))
        self.arm()
        result = self.run_tick(outcomes={"F-001": "stopped", "F-002": "not_started"})
        self.assertIn("実行を終えました", result["detail"])
        self.assertIn("未着手", result["tasks"][1]["next_action"])

    def test_provider_hold_continues_other_provider_next_night(self):
        self.initialize(self.task("F-001", provider="claude"), self.task("F-002", ("src/b.txt",)))
        self.arm()
        self.run_tick(outcomes={"F-001": "subscription_auth_unconfirmed", "F-002": "ready"}, holds=["claude"])
        def supervisor(root, plan, run, backend, stop_requested):
            self.assertEqual(set(plan["tasks"]), {"F-002"})
            return {"status": "finished", "tasks": {"F-002": "ready"}, "started": 0, "provider_holds": []}
        r = self.run_tick(SECOND, supervisor=supervisor)
        self.assertEqual(r["outcomes"]["F-001"], "prior_provider_hold")
        self.assertEqual(r["provider_holds"], ["claude"])

    def test_failed_attempt_never_retried_in_same_approval(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)))
        self.arm()
        self.run_tick(outcomes={"F-001": "launch_rejected", "F-002": "ready"})
        def supervisor(root, plan, run, backend, stop_requested):
            self.assertEqual(set(plan["tasks"]), {"F-002"})
            return {"status": "finished", "tasks": {"F-002": "ready"}, "started": 0, "provider_holds": []}
        self.assertEqual(self.run_tick(SECOND, supervisor=supervisor)["outcomes"]["F-001"],
                         "prior_attempt_failed")

    def test_crash_intent_refuses_other_night_without_rearm(self):
        self.initialize(self.task("F-001"))
        self.arm()
        def fail(*args, **kwargs):
            raise launcher.RecoveryRequired("uncertain container")
        r = self.run_tick(supervisor=fail)
        self.assertEqual(r["status"], "recovery_required")
        backend = Mock()
        r2 = self.run_tick(SECOND, backend=backend)
        self.assertEqual(r2["status"], "failed")
        backend.assert_not_called()

    def test_report_submitted_not_accepted_and_no_log(self):
        self.initialize(self.task("F-001"))
        self.arm()
        def supervisor(root, plan, run, backend, stop_requested):
            c = self.claim()
            worktree = Path(c["worktree"])
            (worktree / "src/a.txt").write_text("feature")
            with scheduler.locked(root) as state:
                launcher.checkpoint(root, state, c, "worker claims tests passed")
            return {"status": "finished", "tasks": {"F-001": "submitted"}, "started": 1, "provider_holds": []}
        result = self.run_tick(supervisor=supervisor)
        row = result["tasks"][0]
        self.assertEqual(row["status"], "submitted")
        self.assertFalse(row["gate2_recorded"])
        self.assertEqual(row["changes"], ["src/a.txt"])
        md = (self.root / "nightly/windows/2026-12-29.md").read_text()
        self.assertIn("レビュー待ち: 1", md)
        self.assertIn("Gate 2証跡未確認", md)
        self.assertNotIn("worker claims tests passed", md)
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)

    def test_asset_queue_summarized_without_prompt_in_report(self):
        import factory_assets as assets
        atask = self.task("F-001", ("art",), provider="chatgpt")
        atask["kind"] = "asset"
        self.initialize(atask, self.task("F-002", ("src/b.txt",), deps=("F-001",)))
        assets.init(self.root, {"assets": [{"id": "A-001", "feature": "F-001", "kind": "image",
            "target": "art/test.png", "prompt": "private creative instructions",
            "rights_notes": "original", "references": [], "spec": {"width": 2, "height": 1, "alpha": "required"}}]})
        assets.request(self.root, "A-001")
        plan = self.plan()
        del plan["tasks"]["F-001"]
        self.arm(plan)
        r = self.run_tick(outcomes={"F-002": "dependency_pending:F-001"})
        self.assertEqual(r["asset_report_status"], "available")
        self.assertEqual(r["asset_requests"][0]["status"], "awaiting_generation")
        self.assertNotIn("private creative instructions", json.dumps(r))
        self.assertIn("素材の進捗", nightly.markdown(r))

    def test_lock_excludes_interactive_runner(self):
        self.initialize(self.task("F-001"))
        self.arm()
        with launcher.launcher_lock(self.root):
            with self.assertRaises(wt.FactoryError):
                self.run_tick()


if __name__ == "__main__":
    unittest.main()
