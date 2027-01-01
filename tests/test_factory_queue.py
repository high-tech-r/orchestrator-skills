"""Independent queue tests for approvals, dependency deferral, and snapshot integrity."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_queue as queue
import agent_bridge as bridge

PASS = bridge.result("reviewed", "advisory", {"verdict": "pass", "summary": "ok", "findings": []})
FAIL = bridge.result("failed", "provider failed")


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.file = Path(self.temp.name) / "snapshot.txt"
        self.file.write_text("approved synthetic data", encoding="utf-8")

    def review(self, job_id, deps=()):
        return {"id": job_id, "kind": "review", "depends_on": list(deps),
                "input": str(self.file), "sha256": hashlib.sha256(self.file.read_bytes()).hexdigest()}

    def test_checkpoint_does_not_stop_independent_job(self):
        manifest = {"jobs": [
            {"id": "approval", "kind": "human_checkpoint", "depends_on": [], "reason": "Tier A"},
            self.review("dependent", ["approval"]),
            self.review("independent"),
        ]}
        with patch.object(bridge, "review_snapshot", return_value=PASS) as provider:
            output = queue.run_manifest(manifest)
        self.assertEqual([j["status"] for j in output],
                         ["deferred_approval", "deferred_dependency", "reviewed"])
        provider.assert_called_once_with("approved synthetic data", 180)

    def test_failure_does_not_stop_independent_job(self):
        with patch.object(bridge, "review_snapshot", side_effect=[FAIL, PASS]) as provider:
            output = queue.run_manifest({"jobs": [
                self.review("a"), self.review("b", ["a"]), self.review("c")]})
        self.assertEqual([j["status"] for j in output], ["failed", "deferred_dependency", "reviewed"])
        self.assertEqual(provider.call_count, 2)

    def test_changed_snapshot_never_sent(self):
        manifest = {"jobs": [self.review("a")]}
        self.file.write_text("changed", encoding="utf-8")
        with patch.object(bridge, "review_snapshot") as provider:
            self.assertEqual(queue.run_manifest(manifest)[0]["status"], "blocked")
        provider.assert_not_called()

    def test_unsupported_action_fails_before_any_call(self):
        with patch.object(bridge, "review_snapshot") as provider:
            with self.assertRaises(ValueError):
                queue.run_manifest({"jobs": [self.review("a"), {"id": "b", "kind": "deploy"}]})
        provider.assert_not_called()

    def test_future_dependency_rejected(self):
        with self.assertRaises(ValueError):
            queue.validate_manifest({"jobs": [self.review("a", ["b"]), self.review("b")]})

    def test_unverified_image_audio_and_implementation_deferred(self):
        jobs = [{"id": kind, "kind": kind, "depends_on": [], "reason": "not enabled"}
                for kind in ("image_generation", "audio_generation", "implementation")]
        with patch.object(bridge, "review_snapshot") as provider:
            self.assertEqual([j["status"] for j in queue.run_manifest({"jobs": jobs})],
                             ["deferred_approval", "deferred_approval", "deferred_approval"])
        provider.assert_not_called()

    def test_no_time_left_does_not_call(self):
        with patch.object(bridge, "review_snapshot") as provider:
            output = queue.run_manifest({"jobs": [self.review("a")]}, batch_seconds=1)
        self.assertEqual(output[0]["status"], "deferred_budget")
        provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
