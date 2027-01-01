#!/usr/bin/env python3
"""Create a throwaway practice project plus an approved-plan example for it.

Writes only below a new directory. Never starts a worker, logs in or uses the
network. Running this is not an approval of anything: read plan.json first.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

TASK = "F-001"
EVIDENCE = f"docs/consistency_report/{TASK}_gate1.md"
FILES = {
    "src/__init__.py": "",
    "src/slots.py": '"""Practice module: opening slots."""\n\nCAPACITY = 5\n',
    "tests/__init__.py": "",
    "tests/test_slots.py": '''import unittest

from src import slots


class RemainingTest(unittest.TestCase):
    def test_free_slots(self):
        self.assertEqual(slots.remaining(2), 3)

    def test_full(self):
        self.assertEqual(slots.remaining(5), 0)

    def test_over_capacity_is_an_error(self):
        with self.assertRaises(ValueError):
            slots.remaining(6)

    def test_negative_is_an_error(self):
        with self.assertRaises(ValueError):
            slots.remaining(-1)


if __name__ == "__main__":
    unittest.main()
''',
    f"docs/design/{TASK}.md": """# F-001 remaining()

Add `remaining(used: int) -> int` to `src/slots.py`.

- Returns `CAPACITY - used`.
- Raises `ValueError` when `used` is negative or greater than `CAPACITY`.
- `tests/test_slots.py` already describes this behaviour. Do not change it.
""",
    EVIDENCE: """# F-001 Gate 1 (practice project)

Result: accepted for this throwaway practice project.

- Scope of this check: the design, the allowed path and `tests/test_slots.py` agree, and an
  implementation that follows the design passes those tests. The Factory's own test suite checks this.
- Nobody reviewed this generated copy separately, and this project does not require it.
  Do not reuse this file as evidence for real work.
""",
}
INSTRUCTION = (
    f"Read docs/design/{TASK}.md and implement exactly that in src/slots.py. "
    "Edit no other file. tests/test_slots.py already covers the behaviour; you may run "
    "`python3 -m unittest`. Missing tools are not a reason for blocked: finish the work, "
    "report ready, and say plainly which tests were not run."
)


def git(repo, *args):
    # Ignore the operator's own Git configuration (signing, hooks, templates).
    env = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["git", "-C", str(repo), *args], env=env, text=True, capture_output=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def create(target, provider):
    target = Path(target).expanduser()
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.parent.resolve(strict=True) / target.name
    target.mkdir(mode=0o700)  # refuses an existing directory
    repo = target / "repo"
    for name, text in FILES.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Factory Practice")
    git(repo, "config", "user.email", "practice@example.invalid")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Practice project")
    shared = {"base": git(repo, "rev-parse", "HEAD"), "provider": provider,
              "paths": ["src/slots.py"], "gate1_evidence": EVIDENCE}
    manifest = {"max_parallel": 1, "tasks": [
        {"id": TASK, "tier": "C", "depends_on": [], "resources": [], **shared}]}
    plan = {"batch_seconds": 900, "worker_seconds": 600, "max_starts": 1, "max_pending_reviews": 1,
            "tasks": {TASK: {**shared, "instruction": INSTRUCTION, "resume_evidence": None}}}
    for name, value in (("manifest.json", manifest), ("plan.json", plan)):
        (target / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"status": "created", "repo": str(repo), "manifest": str(target / "manifest.json"),
            "plan": str(target / "plan.json")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", help="new directory; its parent must exist")
    parser.add_argument("--provider", choices=("codex", "claude"), default="codex")
    args = parser.parse_args()
    try:
        print(json.dumps(create(args.directory, args.provider), ensure_ascii=False))
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
