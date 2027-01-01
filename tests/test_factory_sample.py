import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import factory_launcher
import factory_sample


class SampleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()

    def run_py(self, *args, cwd=ROOT):
        return subprocess.run([sys.executable, "-B", *map(str, args)], cwd=cwd, text=True, capture_output=True)

    def test_scheduler_accepts_the_sample_and_plan_matches(self):
        for provider in ("codex", "claude"):
            made = factory_sample.create(self.base / provider, provider)
            root = self.base / f"{provider}-factory"
            done = self.run_py("scripts/factory_scheduler.py", "--root", root, "init",
                               "--repo", made["repo"], "--manifest", made["manifest"])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            state = json.loads((root / "state.json").read_text())
            plan = json.loads(Path(made["plan"]).read_text())
            factory_launcher.validate_plan(plan, state)
            self.assertEqual(plan["tasks"]["F-001"]["provider"], provider)

    def test_practice_tests_fail_until_implemented(self):
        repo = Path(factory_sample.create(self.base / "s", "codex")["repo"])
        self.assertNotEqual(self.run_py("-m", "unittest", cwd=repo).returncode, 0)
        with (repo / "src/slots.py").open("a") as f:
            f.write("\n\ndef remaining(used):\n    if not 0 <= used <= CAPACITY:\n        raise ValueError(used)\n    return CAPACITY - used\n")
        done = self.run_py("-m", "unittest", cwd=repo)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Ran 4 tests", done.stderr)

    def test_existing_directory_is_refused_and_untouched(self):
        target = self.base / "s"
        target.mkdir()
        (target / "keep").write_text("x")
        done = self.run_py("scripts/factory_sample.py", target)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(json.loads(done.stdout)["status"], "failed")
        self.assertEqual([p.name for p in target.iterdir()], ["keep"])


if __name__ == "__main__":
    unittest.main()
