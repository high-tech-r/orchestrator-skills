"""Docker command/snapshot/lifecycle tests; no daemon/account/network required."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_docker as docker
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
import test_factory_scheduler as fixtures

IMAGE = "sha256:" + "a" * 64
CID = "b" * 64
SETTINGS = {"image": IMAGE, "network": "factory-net", "namespace": "test"}


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.running = False
        self.fail = False
        self.options = None
        self.busy = False
    def inspect(self, kind, name):
        if kind == "image":
            return {"Id": IMAGE, "Config": {"Volumes": None}}
        if kind == "network":
            return {"Name": "factory-net", "Driver": "bridge"}
        if kind == "volume":
            return {"Name": name, "Driver": "local", "Options": self.options,
                    "Labels": {"factory.namespace": "test", "factory.provider": name.rsplit("-", 1)[-1]}}
        return {"Id": CID, "Name": "/factory-test-run-f-001",
                "Config": {"Labels": {"factory.container": "factory-test-run-f-001"}},
                "State": {"Running": self.running, "Status": "running" if self.running else "exited", "ExitCode": 0}}
    def call(self, *args, **kwargs):
        self.calls.append(args)
        if self.fail:
            raise wt.FactoryError("daemon lost")
        if args[0] == "ps":
            return CID if self.busy else ""
        if args[0] == "stop":
            self.running = False
        if args[0] == "create":
            return CID
        return ""


class DockerTests(unittest.TestCase):
    setUp = fixtures.FactoryTests.setUp
    git = fixtures.FactoryTests.git
    task = fixtures.FactoryTests.task
    initialize = fixtures.FactoryTests.initialize
    claim = fixtures.FactoryTests.claim
    report = fixtures.FactoryTests.report

    def backend(self):
        return docker.DockerBackend(SETTINGS, FakeDocker())

    def snapshot(self):
        folder = self.home / "scratch"
        before = docker.export_snapshot(self.repo, folder)
        return folder, before

    def test_snapshot_only_tracked_no_git_or_ignored_secret(self):
        (self.repo / ".git/info/exclude").write_text(".env\n")
        (self.repo / ".env").write_text("secret")
        folder, before = self.snapshot()
        self.assertEqual(set(before), {"src/a.txt", "src/b.txt"})
        self.assertFalse((folder / ".git").exists())
        self.assertFalse((folder / ".env").exists())

    def test_tracked_secret_and_symlink_refused(self):
        (self.repo / ".env").write_text("secret")
        self.git(self.repo, "add", ".env")
        self.git(self.repo, "commit", "-m", "secret")
        with self.assertRaises(wt.FactoryError):
            docker.export_snapshot(self.repo, self.home / "secret-snap")
        self.git(self.repo, "rm", ".env")
        (self.repo / "src/link").symlink_to("/tmp")
        self.git(self.repo, "add", "src/link")
        self.git(self.repo, "commit", "-m", "link")
        with self.assertRaises(wt.FactoryError):
            docker.export_snapshot(self.repo, self.home / "link-snap")

    def test_scoped_import_add_edit_delete(self):
        folder, before = self.snapshot()
        (folder / "src/a.txt").write_text("changed")
        (folder / "src/b.txt").unlink()
        (folder / "src/new.txt").write_text("new")
        paths = docker.apply_snapshot(folder, self.repo, before, ["src"])
        self.assertEqual(paths, ["src/a.txt", "src/b.txt", "src/new.txt"])
        self.assertEqual((self.repo / "src/a.txt").read_text(), "changed")
        self.assertFalse((self.repo / "src/b.txt").exists())
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)

    def test_outside_scope_rejected_before_host_writes(self):
        folder, before = self.snapshot()
        (folder / "src/a.txt").write_text("changed")
        (folder / "src/b.txt").write_text("outside")
        with self.assertRaises(wt.FactoryError):
            docker.apply_snapshot(folder, self.repo, before, ["src/a.txt"])
        self.assertEqual((self.repo / "src/a.txt").read_text(), "base\n")
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")

    def test_ignored_file_not_imported(self):
        (self.repo / ".git/info/exclude").write_text("src/cache\n")
        folder, before = self.snapshot()
        (folder / "src/cache").write_text("generated")
        with self.assertRaisesRegex(wt.FactoryError, "ignored"):
            docker.apply_snapshot(folder, self.repo, before, ["src"])
        self.assertFalse((self.repo / "src/cache").exists())

    def test_symlink_hardlink_fifo_rejected(self):
        folder, before = self.snapshot()
        link = folder / "src/link"
        for kind in ("symlink", "hardlink", "fifo"):
            if kind == "symlink":
                link.symlink_to(self.repo / "src/a.txt")
            elif kind == "hardlink":
                os.link(folder / "src/a.txt", link)
            else:
                os.mkfifo(link)
            with self.assertRaises(wt.FactoryError):
                docker.apply_snapshot(folder, self.repo, before, ["src"])
            link.unlink()

    def test_readonly_policy_mount_and_no_host_workspace(self):
        d = self.home / "run"
        d.mkdir()
        (d / "workspace").mkdir()
        (d / "exchange").mkdir()
        (d / "workspace/.claude").mkdir()
        (d / "workspace/AGENTS.md").write_text("policy")
        args = self.backend().create_args(d, "codex", "factory-test-run-f-001")
        for token in ("--read-only", "--cap-drop", "ALL", "--pids-limit", "--memory", "--cpus", "no-new-privileges", "--pull", "never"):
            self.assertIn(token, args)
        joined = " ".join(args)
        self.assertNotIn("docker.sock", joined)
        self.assertNotIn(str(self.repo), joined)
        self.assertNotIn("--privileged", args)
        self.assertIn("target=/workspace/.claude,readonly", joined)
        self.assertIn("target=/workspace/AGENTS.md,readonly", joined)
        self.assertIn("source=factory-test-codex,target=/home/factory", joined)
        self.assertNotIn("factory-test-claude", joined)

    def test_volume_and_network_refused(self):
        for bad in ("host", "bridge", "none"):
            with self.assertRaises(wt.FactoryError):
                docker.config({**SETTINGS, "network": bad})
        with self.assertRaises(wt.FactoryError):
            docker.config({**SETTINGS, "image": "latest"})
        backend = self.backend()
        backend.cli.options = {"device": "/host/home"}
        with self.assertRaises(wt.FactoryError):
            backend.check_volume("codex")
        backend.cli.options = None
        backend.cli.busy = True
        with self.assertRaises(wt.FactoryError):
            backend.check_volume("codex")

    def test_create_failure_retains_uncertain_lease(self):
        self.initialize(self.task("F-001"))
        claim = self.claim()
        with scheduler.locked(self.root) as state:
            task, _ = scheduler.get_task(state, "F-001")
        backend = self.backend()
        backend.cli.fail = True
        folder = self.home / "run"
        folder.mkdir()
        with self.assertRaises(launcher.RecoveryRequired):
            backend.start(claim, task, {"instruction": "test", "resume_evidence": None},
                          backend.adapter("codex"), folder, time.monotonic() + 10)
        self.assertEqual(self.report()["F-001"]["status"], "running")
        self.assertIsNone(json.loads((folder / "F-001/container.json").read_text())["id"])

    def test_container_stop_verified_before_removal(self):
        backend = self.backend()
        backend.cli.running = True
        folder = self.home / "run"
        folder.mkdir()
        launcher.atomic_json(folder / "container.json", {"name": "factory-test-run-f-001", "id": CID})
        proc = Mock(returncode=0)
        w = docker.DockerWorker({"provider": "codex"}, None, folder, proc, 0, backend, CID, {})
        w.terminate()
        self.assertTrue(w.removed)
        self.assertIsNone(w.exit_code)  # stopped, not a successful completion
        self.assertEqual([a[0] for a in backend.cli.calls], ["stop", "rm"])

    def test_daemon_failure_does_not_release_worker(self):
        backend = self.backend()
        backend.cli.running = True
        backend.cli.fail = True
        folder = self.home / "run"
        folder.mkdir()
        launcher.atomic_json(folder / "container.json", {"name": "factory-test-run-f-001", "id": CID})
        w = docker.DockerWorker({"provider": "codex"}, None, folder, Mock(returncode=0), 0, backend, CID, {})
        with self.assertRaises(launcher.RecoveryRequired):
            w.terminate()
        self.assertFalse(w.removed)

    def test_cancel_after_create_removes_known_unstarted_container(self):
        self.initialize(self.task("F-001"))
        claim = self.claim()
        with scheduler.locked(self.root) as state:
            task, _ = scheduler.get_task(state, "F-001")
        backend = self.backend()
        folder = self.home / "run"
        folder.mkdir()
        with patch.object(backend, "inspect_owned", return_value={"State": {"Running": False, "Status": "created"}}):
            result = backend.start(claim, task, {"instruction": "test", "resume_evidence": None},
                backend.adapter("codex"), folder, time.monotonic() + 10,
                should_stop=Mock(side_effect=[False, True]))
        self.assertIsNone(result)
        self.assertEqual([c[0] for c in backend.cli.calls], ["create", "rm"])
        self.assertEqual(json.loads((folder / "F-001/container.json").read_text())["status"],
                         "cancelled_before_start")

    def test_backend_collect_real_feature_checkpoint(self):
        self.initialize(self.task("F-001"))
        claim = self.claim()
        folder = self.home / "run"
        folder.mkdir()
        before = docker.export_snapshot(Path(claim["worktree"]), folder / "workspace")
        (folder / "workspace/src/a.txt").write_text("from isolated snapshot")
        worker = Mock(directory=folder, baseline=before, claim=claim, removed=True, exit_code=0)
        backend = self.backend()
        with scheduler.locked(self.root) as state:
            backend.collect(worker, self.root, state)
            launcher.checkpoint(self.root, state, claim, "independent review pending")
        self.assertEqual(self.report()["F-001"]["status"], "submitted")
        self.assertEqual((self.repo / "src/a.txt").read_text(), "base\n")
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)


if __name__ == "__main__":
    unittest.main()
