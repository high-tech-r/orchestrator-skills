"""Real temporary Git repositories test worktrees, conflicts, approvals and receipts."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_scheduler as scheduler
import factory_worktree as wt


class FactoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        self.repo = self.home / "source"
        self.repo.mkdir()
        self.root = self.home / "factory"
        self.git(self.repo, "init", "-b", "main")
        self.git(self.repo, "config", "user.name", "Factory Test")
        self.git(self.repo, "config", "user.email", "test@example.invalid")
        self.git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "src").mkdir()
        (self.repo / "src/a.txt").write_text("base\n")
        (self.repo / "src/b.txt").write_text("base\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-m", "base")
        self.base = self.git(self.repo, "rev-parse", "HEAD")

    def git(self, repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                              text=True).stdout.strip()

    def task(self, task_id, paths=("src/a.txt",), deps=(), resources=(), tier="B", provider="codex"):
        return {"id": task_id, "base": self.base, "tier": tier, "provider": provider,
                "depends_on": list(deps), "paths": list(paths), "resources": list(resources),
                "gate1_evidence": "existing Gate 1 evidence"}

    def initialize(self, *tasks, parallel=2):
        scheduler.init(self.repo, self.root, {"max_parallel": parallel, "tasks": list(tasks)})

    def claim(self, task_id=None):
        with scheduler.locked(self.root) as state:
            return scheduler.claim(self.root, state, task_id)

    def report(self):
        with scheduler.locked(self.root) as state:
            return {r["id"]: r for r in scheduler.report(state, self.root)["tasks"]}

    def commit(self, claim, file="src/a.txt", msg="change"):
        path = Path(claim["worktree"])
        target = path / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(msg + "\n")
        self.git(path, "add", "--", file)
        self.git(path, "commit", "-m", msg)
        return self.git(path, "rev-parse", "HEAD")

    def submit(self, c, head):
        with scheduler.locked(self.root) as state:
            scheduler.submit(self.root, state, c["id"], c["lease"], head, "test report")

    def accept(self, c, human=False):
        with scheduler.locked(self.root) as state:
            scheduler.accept(self.root, state, c["id"], "Gate 2 reviewed at submitted SHA", human)

    def test_two_independent_worktrees_without_main_mutation(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",), provider="claude"))
        a = self.claim()
        b = self.claim()
        self.assertEqual((a["id"], b["id"]), ("F-001", "F-002"))
        self.assertEqual(b["provider"], "claude")
        self.assertNotEqual(a["worktree"], b["worktree"])
        self.assertEqual(self.git(Path(a["worktree"]), "branch", "--show-current"), "factory/F-001")
        head = self.commit(a)
        self.assertEqual((Path(b["worktree"]) / "src/a.txt").read_text(), "base\n")
        self.submit(a, head)
        self.accept(a)
        self.assertEqual(self.report()["F-001"]["status"], "accepted")
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "")
        self.assertNotIn("lease", self.report()["F-002"])

    def test_approval_wait_does_not_block_independent_task(self):
        self.initialize(self.task("F-001", tier="S"), self.task("F-002", ("src/b.txt",)),
                        self.task("F-003", ("src/c.txt",), deps=("F-001",)))
        statuses = self.report()
        self.assertEqual(statuses["F-001"]["readiness"], "design_approval_required")
        self.assertEqual(statuses["F-003"]["readiness"], "dependency_pending:F-001")
        self.assertEqual(self.claim()["id"], "F-002")
        with scheduler.locked(self.root) as state:
            scheduler.approve_design(self.root, state, "F-001", "human design confirmation")
        self.assertEqual(self.claim()["id"], "F-001")

    def test_tier_a_requires_human_confirmation(self):
        self.initialize(self.task("F-001", tier="A"))
        c = self.claim()
        head = self.commit(c)
        self.submit(c, head)
        with self.assertRaises(wt.FactoryError):
            self.accept(c)
        self.assertEqual(self.report()["F-001"]["status"], "submitted")
        self.accept(c, True)
        self.assertTrue(self.report()["F-001"]["human_confirmation"])

    def test_checkpoint_hash_changed_after_submission(self):
        self.initialize(self.task("F-001"))
        c = self.claim()
        self.submit(c, self.commit(c))
        self.commit(c, msg="second")
        with self.assertRaises(wt.FactoryError):
            self.accept(c)
        self.assertEqual(self.report()["F-001"]["status"], "submitted")

    def test_dependency_requires_base_inclusion_and_explicit_repin(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",), deps=("F-001",)))
        c = self.claim()
        head = self.commit(c)
        self.submit(c, head)
        self.accept(c)
        self.assertEqual(self.report()["F-002"]["readiness"], "base_missing_dependency:F-001")
        with scheduler.locked(self.root) as state:
            scheduler.repin(self.root, state, "F-002", head, "updated Gate 1 against new base")
        self.assertEqual(self.claim()["base"], head)

    def test_resource_lock_overlap_and_parallel_cap(self):
        self.initialize(self.task("F-001", ("src/a.txt",), resources=("android",)),
                        self.task("F-002", ("src/b.txt",), resources=("Android",)),
                        self.task("F-003", ("src",)),
                        self.task("F-004", ("docs/spec.md",)), parallel=1)
        self.claim()
        s = self.report()
        self.assertEqual(s["F-002"]["readiness"], "resource_locked:F-001")
        self.assertEqual(s["F-003"]["readiness"], "resource_locked:F-001")
        self.assertEqual(s["F-004"]["readiness"], "parallel_limit")

    def test_block_resume_stale_lease_and_independent_progress(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)), parallel=1)
        a = self.claim()
        with scheduler.locked(self.root) as state:
            scheduler.block(self.root, state, a["id"], a["lease"], "provider limit")
        b = self.claim()
        self.assertEqual(b["id"], "F-002")
        with scheduler.locked(self.root) as state:
            scheduler.block(self.root, state, b["id"], b["lease"], "worker stopped")
            new = scheduler.resume(self.root, state, a["id"], "verified previous worker stopped")
        self.assertNotEqual(new["lease"], a["lease"])
        with self.assertRaises(wt.FactoryError):
            self.submit(a, self.base)

    def test_out_of_scope_and_protected_files_fail(self):
        self.initialize(self.task("F-001", ("src", "docs")))
        c = self.claim()
        self.commit(c, "src/a.txt")
        head = self.commit(c, "docs/backlog.html")
        with self.assertRaisesRegex(wt.FactoryError, "outside approved scope"):
            self.submit(c, head)
        self.assertEqual(self.report()["F-001"]["status"], "running")

    def test_symlink_change_fails(self):
        self.initialize(self.task("F-001", ("src",)))
        c = self.claim()
        path = Path(c["worktree"])
        (path / "src/link").symlink_to("/tmp")
        self.git(path, "add", "src/link")
        self.git(path, "commit", "-m", "link")
        with self.assertRaisesRegex(wt.FactoryError, "Symlink"):
            self.submit(c, self.git(path, "rev-parse", "HEAD"))

    def test_dirty_checkpoint_fails(self):
        self.initialize(self.task("F-001"))
        c = self.claim()
        head = self.commit(c)
        (Path(c["worktree"]) / "src/b.txt").write_text("dirty")
        with self.assertRaisesRegex(wt.FactoryError, "uncommitted"):
            self.submit(c, head)

    def test_existing_branch_not_adopted(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)))
        self.git(self.repo, "branch", "factory/F-001", self.base)
        with self.assertRaises(wt.FactoryError):
            self.claim("F-001")
        self.assertEqual(self.report()["F-001"]["status"], "provision_failed")
        self.assertEqual(self.claim()["id"], "F-002")

    def test_durable_provision_intent_on_crash(self):
        self.initialize(self.task("F-001"))
        with patch.object(wt, "provision", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.claim()
        self.assertEqual(self.report()["F-001"]["status"], "provisioning")
        with self.assertRaises(wt.FactoryError):
            self.claim()

    def test_invalid_manifest_and_nested_root(self):
        task = self.task("F-001", ("../outside",))
        with self.assertRaises(wt.FactoryError):
            self.initialize(task)
        self.assertFalse(self.root.exists())
        with self.assertRaises(wt.FactoryError):
            scheduler.init(self.repo, self.repo / "factory", {"max_parallel": 1,
                            "tasks": [self.task("F-001")]})
        self.assertFalse((self.repo / "factory").exists())

    def test_simultaneous_claims_respect_global_cap(self):
        self.initialize(self.task("F-001"), self.task("F-002", ("src/b.txt",)), parallel=1)
        command = [sys.executable, str(Path(scheduler.__file__)), "--root", str(self.root), "claim"]
        processes = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for _ in range(2)]
        outputs = [json.loads(proc.communicate(timeout=15)[0]) for proc in processes]
        self.assertEqual(sorted(proc.returncode for proc in processes), [0, 1])
        self.assertEqual(sum("lease" in out for out in outputs), 1)
        self.assertEqual(sum(v["status"] == "running" for v in self.report().values()), 1)

    def test_rename_checks_source_and_destination(self):
        self.initialize(self.task("F-001", ("src/b.txt", "src/c.txt")))
        c = self.claim()
        path = Path(c["worktree"])
        self.git(path, "mv", "src/a.txt", "src/c.txt")
        self.git(path, "commit", "-m", "rename")
        with self.assertRaisesRegex(wt.FactoryError, "outside approved scope"):
            self.submit(c, self.git(path, "rev-parse", "HEAD"))

    def test_no_state_overwrite(self):
        self.initialize(self.task("F-001"))
        previous = (self.root / "state.json").read_bytes()
        with self.assertRaises(wt.FactoryError):
            self.initialize(self.task("F-002"))
        self.assertEqual((self.root / "state.json").read_bytes(), previous)

    def test_dirty_checkout_does_not_use_up_the_task(self):
        self.initialize(self.task("F-001"))
        (self.repo / "note.txt").write_text("stray")
        with self.assertRaisesRegex(wt.FactoryError, "dirty"):
            self.claim()
        self.assertEqual(self.report()["F-001"]["status"], "pending")
        (self.repo / "note.txt").unlink()
        self.assertEqual(self.claim()["id"], "F-001")

    def test_operator_resets_provisioning_only_without_leftovers(self):
        self.initialize(self.task("F-001"))
        self.git(self.repo, "branch", "factory/F-001")
        with self.assertRaises(wt.FactoryError):
            self.claim()
        self.assertEqual(self.report()["F-001"]["status"], "provision_failed")
        def reset(evidence="operator inspected"):
            with scheduler.locked(self.root) as state:
                scheduler.reset_provision(self.root, state, "F-001", evidence)
        with self.assertRaisesRegex(wt.FactoryError, "branch factory/F-001"):
            reset()
        self.git(self.repo, "branch", "-D", "factory/F-001")
        with self.assertRaises(wt.FactoryError):
            reset("")
        reset()
        self.claim()
        with self.assertRaises(wt.FactoryError):  # a live task is never reset
            reset()

    def test_bracket_file_names_work_but_scopes_stay_strict(self):
        name = "src/[id]/[[...slug]]/page.tsx"
        self.initialize(self.task("F-001", ("src",)))
        claim = self.claim()
        self.submit(claim, self.commit(claim, name))
        self.assertEqual(self.report()["F-001"]["changes"], [name])
        for bad in ("../a", "a/../b", "/a", "a//b", "a\nb", "-x/[id]", "[id]/*"):
            with self.subTest(bad=bad), self.assertRaises(wt.FactoryError):
                wt.tracked_path(bad)
        with self.assertRaises(wt.FactoryError):
            wt.path_scope(name)

    def test_ssh_agent_only_where_requested(self):
        with patch.dict(wt.os.environ, {"SSH_AUTH_SOCK": "/agent"}), patch.object(wt.subprocess, "run") as run:
            run.return_value.returncode = 0
            wt.git(self.repo, "ls-remote", agent=True)
            wt.git(self.repo, "commit")
        self.assertEqual(["SSH_AUTH_SOCK" in c.kwargs["env"] for c in run.call_args_list], [True, False])


if __name__ == "__main__":
    unittest.main()
