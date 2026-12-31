"""Exercise the embedded container probe without a Docker daemon."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from factory_docker_smoke import PROBE


class SmokeTests(unittest.TestCase):
    def test_writable_mount_fails_before_permission_checks(self):
        for writable in ("/", "/workspace/AGENTS.md"):
            with self.subTest(path=writable), patch("os.statvfs") as statvfs:
                def flags(path):
                    return SimpleNamespace(f_flag=0 if path == writable else os.ST_RDONLY)
                statvfs.side_effect = flags
                with self.assertRaisesRegex(RuntimeError, "Expected read-only mount: " + writable):
                    exec(PROBE, {})
