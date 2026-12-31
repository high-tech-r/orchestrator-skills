"""Gate tests for the subscription-only review POC; no network or model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import agent_bridge as bridge

PASS = {"verdict": "pass", "summary": "No issues in supplied snapshot.", "findings": []}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.auth = b"Logged in using ChatGPT\n"
        self.returncode = 0
        self.output = PASS
        self.simulated_timeout = False

    def fake_run(self, args, cwd, env, timeout, data=None):
        self.commands.append((args, cwd, env, timeout, data))
        if "login" in args:
            return 0, b"", self.auth
        if self.simulated_timeout:
            raise subprocess.TimeoutExpired(args, timeout)
        if self.output is not None:
            Path(args[args.index("-o") + 1]).write_text(json.dumps(self.output), encoding="utf-8")
        return self.returncode, b"", b""

    def review(self, snapshot="diff --git a/a b/a\n+example", timeout=20):
        with patch.object(bridge.shutil, "which", return_value="/trusted/codex"), \
                patch.object(bridge, "run_process", side_effect=self.fake_run):
            return bridge.review_snapshot(snapshot, timeout)

    def test_success_and_account_constraints(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "test-value", "CODEX_API_KEY": "test-value",
                                    "OPENAI_BASE_URL": "https://example.invalid",
                                    "ANTHROPIC_API_KEY": "test-value"}, clear=False):
            output = self.review()
        self.assertEqual(output, bridge.result("reviewed",
            "Advisory result only; existing gates remain authoritative.", PASS))
        self.assertEqual(len(self.commands), 2)
        auth, run = self.commands
        self.assertEqual(auth[0][1:], ["-c", 'forced_login_method="chatgpt"', "login", "status"])
        self.assertIn("--ignore-user-config", run[0])
        self.assertIn("--ephemeral", run[0])
        self.assertIn("read-only", run[0])
        self.assertIn("never", run[0])
        self.assertIn('model_provider="openai"', run[0])
        self.assertIn('forced_login_method="chatgpt"', run[0])
        self.assertEqual(auth[1], run[1])
        self.assertFalse((run[1] / ".git").exists())
        for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "ANTHROPIC_API_KEY"):
            self.assertNotIn(key, run[2])
        self.assertIn("diff --git", run[4])

    def test_wrong_auth_blocks_before_exec(self):
        self.auth = b"Logged in using an API key"
        self.assertEqual(self.review()["status"], "blocked")
        self.assertEqual(len(self.commands), 1)

    def test_uncertain_auth_blocks(self):
        self.auth = b"unrecognized"
        self.assertEqual(self.review()["status"], "blocked")
        self.assertEqual(len(self.commands), 1)

    def test_cli_failure_no_retry(self):
        self.returncode = 1
        self.assertEqual(self.review()["status"], "failed")
        self.assertEqual(len(self.commands), 2)

    def test_timeout_no_retry(self):
        self.simulated_timeout = True
        self.assertEqual(self.review()["status"], "timed_out")
        self.assertEqual(len(self.commands), 2)

    def test_missing_output_is_failure(self):
        self.output = None
        self.assertEqual(self.review()["status"], "failed")

    def test_invalid_schema_is_failure(self):
        self.output = {"verdict": "pass"}
        self.assertEqual(self.review()["status"], "failed")

    def test_contradictory_review_is_failure(self):
        self.output = {**PASS, "verdict": "changes_requested"}
        self.assertEqual(self.review()["status"], "failed")

    def test_review_diagnostics_do_not_leak_payload(self):
        self.output = {**PASS, "summary": "private-content", "verdict": "changes_requested"}
        failure = self.review()
        self.assertIn("changes requested without findings", failure["detail"])
        self.assertNotIn("private-content", json.dumps(failure))
        self.assertEqual(len(self.commands), 2)

    def test_invalid_json_is_distinct_from_io_failure(self):
        with patch.object(Path, "read_text", return_value="private-content"):
            invalid = self.review()
        with patch.object(Path, "read_text", side_effect=OSError(5, "private-content")):
            io = self.review()
        self.assertIn("UTF-8 JSON", invalid["detail"])
        self.assertIn("errno 5", io["detail"])
        self.assertNotIn("private-content", json.dumps([invalid, io]))
        self.assertEqual(len(self.commands), 4)

    def test_inconclusive_is_not_gate_pass(self):
        self.output = {**PASS, "verdict": "inconclusive"}
        output = self.review()
        self.assertEqual(output["status"], "reviewed")
        self.assertEqual(output["review"]["verdict"], "inconclusive")

    def test_invalid_input_never_runs_provider(self):
        for snapshot, timeout in [("", 20), ("x" * (bridge.MAX_INPUT + 1), 20), ("x", 0)]:
            self.assertEqual(self.review(snapshot, timeout)["status"], "blocked")
        self.assertEqual(self.commands, [])

    def test_cli_missing_blocks(self):
        with patch.object(bridge.shutil, "which", return_value=None):
            self.assertEqual(bridge.review_snapshot("sample")["status"], "blocked")


if __name__ == "__main__":
    unittest.main()
