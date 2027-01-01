"""Real selective bundle installations and subprocess CLI smoke; no providers."""
import contextlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_modules as m


class ModuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def cfg(self, profile="minimal", extra=None, disabled=None):
        return m.configuration(profile, extra or [], disabled or [])

    def install(self, profile, name=None):
        dest = self.root / (name or profile)
        m.install(m.SOURCE, dest, self.cfg(profile))
        return dest

    def call(self, bundle, command, *args):
        return subprocess.run([sys.executable, "-B", str(m.SOURCE / "scripts/factory_modules.py"),
                               "run", "--bundle", str(bundle), command, "--", *args],
                              capture_output=True, text=True, timeout=20)

    def test_release_standalone(self):
        bundle = self.install("release")
        self.assertEqual(m.verify(bundle)["enabled"], ["core", "release_manager"])
        self.assertFalse((bundle / "scripts/factory_launcher.py").exists())
        self.assertFalse((bundle / "scripts/factory_scheduler.py").exists())
        self.assertFalse((bundle / "scripts/agent_bridge.py").exists())
        self.assertEqual(self.call(bundle, "release", "--help").returncode, 0)
        # Execute a real ledger init/report from the selected bundle; never dispatch.
        plan = dict(id="r1", repository="owner/game", platform="ios", app_id="app1", workflow_id="factory-ios-testflight",
                    tag="factory-release/r1", commit="a"*40, workflow_sha256="b"*64, version="1.0.0", build_number=1, release_notes="fixture")
        approved = self.root / "release.json"; approved.write_text(json.dumps(plan))
        state = self.root / "release-state"
        self.assertEqual(self.call(bundle, "release", "--root", str(state), "init", "--plan", str(approved)).returncode, 0)
        out = self.call(bundle, "release", "--root", str(state), "report")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout)["releases"]["r1"]["state"], "draft")
        self.assertEqual(self.call(bundle, "worker", "--help").returncode, 2)

    def test_multimedia_without_agent_or_launcher(self):
        bundle = self.install("multimedia")
        self.assertEqual(m.verify(bundle)["enabled"], ["core", "agent_bridge", "worktree_manager", "multimedia_manager"])
        self.assertFalse((bundle / "scripts/factory_launcher.py").exists())
        for command in ("assets", "worktrees", "image-check", "audio-check"):
            result = self.call(bundle, command, "--help")
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_nightly_without_assets_or_release(self):
        bundle = self.install("nightly")
        enabled = m.verify(bundle)["enabled"]
        self.assertEqual(enabled, list(m.CATALOG)[:6])
        self.assertFalse((bundle/"scripts/factory_assets.py").exists())
        self.assertEqual(self.call(bundle,"nightly","--help").returncode, 0)
        self.assertIn("scripts/factory_common.py", (bundle/"docker/factory/Dockerfile").read_text())
        self.assertIn("!scripts/factory_common.py", (bundle/"docker/factory/Dockerfile.dockerignore").read_text())

    def test_full_every_command_executes_help(self):
        bundle = self.install("full")
        result = m.verify(bundle)
        self.assertEqual(result["enabled"], list(m.CATALOG))
        for cmd in result["commands"]:
            out = self.call(bundle, cmd, "--help")
            self.assertEqual(out.returncode, 0, (cmd, out.stderr, out.stdout))
        m.verify(bundle)

    def test_no_docker_refuses_before_run_folder(self):
        dest = self.root/"native"; m.install(m.SOURCE,dest,self.cfg(extra=["worker_launcher"]))
        state = self.root/"state"; state.mkdir(mode=0o700)
        out = self.call(dest,"worker","--root",str(state),"run","--plan",str(self.root/"absent"),
                        "--docker-config",str(self.root/"absent"),"--isolated-environment-confirmed","--subscription-only-confirmed")
        self.assertEqual(out.returncode,1)
        self.assertIn("Docker backend module is not installed",out.stdout)
        self.assertFalse((state/"runs").exists())

    def test_dependency_disabled_refused(self):
        for name in ("core", "worker_launcher", "docker_backend"):
            with self.subTest(name=name), self.assertRaises(m.ModuleError):
                self.cfg("nightly", disabled=[name])
        self.assertNotIn("release_manager",m.resolve(self.cfg("full",disabled=["release_manager"]))["enabled"])

    def test_unknown_duplicate_schema_and_cycle(self):
        for value in ({"schema":True,"modules":[],"disabled":[]}, {"schema":1,"modules":["unknown"],"disabled":[]},
                      {"schema":1,"modules":["core","core"],"disabled":[]}, {"schema":1,"modules":[],"disabled":[],"command":"bad"}):
            with self.assertRaises(m.ModuleError): m.resolve(value)
        with patch.dict(m.CATALOG["core"],{"requires":["agent_bridge"]}), self.assertRaises(m.ModuleError):
            m.resolve(self.cfg())

    def test_config_no_overwrite_and_duplicate_json_keys(self):
        path=self.root/"factory.yaml"
        m.new_file(path,m.encode(self.cfg())); body=path.read_bytes()
        with self.assertRaises(FileExistsError): m.new_file(path,b"overwrite")
        self.assertEqual(path.read_bytes(),body)
        path.write_text('{"schema":1,"schema":1,"modules":[],"disabled":[]}')
        with self.assertRaises(m.ModuleError): m.read(path)

    def test_install_no_overwrite_or_inside_source(self):
        dest=self.install("minimal")
        with self.assertRaises(FileExistsError): m.install(m.SOURCE,dest,self.cfg("full"))
        self.assertEqual(m.verify(dest)["enabled"],["core"])
        with self.assertRaises(m.ModuleError): m.install(m.SOURCE,m.SOURCE/"never-create-test",self.cfg())

    def test_integrity_and_extra_files(self):
        bundle=self.install("review")
        f=bundle/"scripts/agent_bridge.py"; f.write_bytes(f.read_bytes()+b"\n")
        with self.assertRaises(m.ModuleError): m.verify(bundle)
        self.assertEqual(self.call(bundle,"review","--help").returncode,2)
        bundle=self.install("minimal","extra"); (bundle/"extra.txt").write_text("x")
        with self.assertRaises(m.ModuleError): m.verify(bundle)

    def test_config_drift_and_symlink(self):
        bundle=self.install("minimal"); (bundle/"factory.yaml").write_bytes(m.encode(self.cfg("release")))
        with self.assertRaises(m.ModuleError): m.verify(bundle)
        bundle=self.install("minimal","linked"); f=bundle/"scripts/factory_common.py"; f.unlink(); f.symlink_to(m.SOURCE/"scripts/factory_common.py")
        with self.assertRaises(m.ModuleError): m.verify(bundle)

    def test_incomplete_source_does_not_create_bundle(self):
        source=self.root/"empty"; source.mkdir(); dest=self.root/"never"
        with self.assertRaises(OSError): m.install(source,dest,self.cfg())
        self.assertFalse(dest.exists())

    def test_actual_dispatch_exit_and_refuse_unknown(self):
        bundle=self.install("release")
        self.assertEqual(self.call(bundle,"release","--invalid").returncode,2)
        with patch.object(m.subprocess,"run") as runner, self.assertRaises(m.ModuleError): m.run(bundle,"arbitrary",[])
        runner.assert_not_called()

    def test_interrupt_waits_for_the_childs_own_cleanup(self):
        bundle = self.root / "slow"; (bundle / "scripts").mkdir(parents=True)
        (bundle / "scripts/w.py").write_text(
            "import pathlib, signal, sys, time\nbase = pathlib.Path(sys.argv[1])\n"
            "def stop(*_): raise KeyboardInterrupt\n"
            "for s in (signal.SIGTERM, signal.SIGHUP): signal.signal(s, stop)\n"
            "try:\n    (base / 'started').touch(); time.sleep(20)\n"
            "except KeyboardInterrupt:\n    time.sleep(1); (base / 'cleaned').touch(); sys.exit(7)\n")
        program = ("import sys; from pathlib import Path; import factory_modules as m\n"
                   "m.verify = lambda b: {'commands': {'w': {'path': 'scripts/w.py'}}}\n"
                   "sys.exit(m.run(Path(sys.argv[1]), 'w', [sys.argv[2]]))")
        running = []
        for number, group in ((signal.SIGINT, True), (signal.SIGINT, False), (signal.SIGTERM, False), (signal.SIGHUP, True)):
            out = self.root / (number.name + str(group)); out.mkdir()
            running.append((number, group, out, subprocess.Popen([sys.executable, "-B", "-c", program, str(bundle), str(out)],
                            cwd=m.SOURCE / "scripts", start_new_session=True)))
        for number, group, out, process in running:
            limit = time.monotonic() + 10
            while not (out / "started").exists() and time.monotonic() < limit: time.sleep(0.02)
            # A terminal sends Ctrl-C to the whole group; a plain kill reaches only the parent.
            os.killpg(process.pid, number) if group else process.send_signal(number)
        for number, group, out, process in running:
            with self.subTest(number=number, group=group):
                self.assertEqual(process.wait(timeout=15), 7)
                self.assertTrue((out / "cleaned").exists())


if __name__ == "__main__": unittest.main()
