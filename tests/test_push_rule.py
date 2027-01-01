"""Which pushes need a person: .claude/hooks/policy.py push_question()."""
import importlib.util
import os
from pathlib import Path
import sys
import unittest

HOOKS = Path(os.environ.get("FACTORY_HOOKS_DIR") or Path(__file__).resolve().parents[1] / ".claude/hooks")
spec = importlib.util.spec_from_file_location("push_policy", HOOKS / "policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class PushRuleTests(unittest.TestCase):
    def ask(self, command, here=None):
        return policy.push_question(command, None, lambda: here)

    def test_work_branches_are_not_asked(self):
        for command in ("git push origin feat/F-001", "git push -u origin feat/a 2>&1 | tail -2", "git push origin HEAD:feat/a",
                        "cd ~/x; git fetch -q origin; git push -u origin docs/readme", "A=1 git push origin feat/a && echo done",
                        "git -C /x push origin feat/a", "git push origin feat/a:refs/heads/feat/a > /dev/null",
                        "git push origin main-menu", "git push origin feat/main", "git push origin feat/a # not main"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_protected_branches_are_asked(self):
        for command in ("git push origin main", "git push origin feat/a:main", "git push origin HEAD:refs/heads/main",
                        "git push origin staging", "git push origin Production", "git push origin release/1.2",
                        "git push origin feat/a main", "cd x\ngit push origin main", "git status # it\ngit push origin main",
                        "true && (git push origin main)", "git -c a=b push origin main", "git push \\\n origin main"):
            with self.subTest(command=command):
                self.assertIn("守るブランチ", self.ask(command))

    def test_unclear_pushes_are_asked(self):
        for command in ("git push", "git push origin", "git push origin 2>&1", "git push origin HEAD", "git push --all origin",
                        "git push --mirror", "git push --tags", "git push origin :feat/a", "git push -d origin feat/a",
                        "git push origin +feat/a", "git push origin $B", "git push origin `cat b`", "git push origin refs/tags/v1",
                        "git push origin tag v1", "bash -c 'git push origin feat/a'", "timeout 9 git push origin feat/a",
                        'echo "$(git push origin main)"', "echo `git push origin main`", "git push origin 'feat", "git push origin feat/*"):
            with self.subTest(command=command):
                self.assertTrue(self.ask(command))

    def test_bare_push_uses_the_known_branch(self):
        self.assertIsNone(self.ask("git push", "feat/a"))
        self.assertIsNone(self.ask("git push origin HEAD", "feat/a"))
        self.assertTrue(self.ask("git push", "main"))
        for command in ("git switch main && git push", "cd /other && git push", "git -C /other push"):
            self.assertTrue(self.ask(command, "feat/a"))

    def test_mentions_are_not_pushes(self):
        for command in ("git commit -m 'Explain git push to main; ok'", "echo 'git push origin main'", "git stash push", "grep -rn 'git push' docs",
                        "git log", "cat > pr.md <<'E'\nDon't git push to main\nE\ngit push origin feat/a",
                        "git commit -qF - <<'E'\nIt's about git push\nE"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))
        # a body that a shell or an interpreter runs is not just text
        self.assertTrue(self.ask("bash <<'E'\ngit push origin main\nE"))

    def test_project_can_add_branches(self):
        self.assertTrue(policy.push_question("git push origin demo", policy.PROTECTED_BRANCHES + ["demo"]))


if __name__ == "__main__":
    unittest.main()
