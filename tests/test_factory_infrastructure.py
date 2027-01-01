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
import factory_infrastructure as i
import factory_modules as modules


def raw(*actions, **extra):
    return dict(format_version="1.2", resource_changes=[
        {"address": "secret-resource", "change": {"actions": x, "after": {"secret": "hidden"}}}
        for x in actions], **extra)


class Fake:
    def __init__(self, value, work, root):
        self.root = root

    def terraform_plan(self, path):
        path.write_bytes(b"fixture-secret-plan")
        path.chmod(0o600)
        return 2, raw(["create"])

    def terraform_apply(self, path):
        assert path.read_bytes() == b"fixture-secret-plan"
        assert i.common.read_json(self.root/"state.json")["state"] == "applying"

    def ansible_check(self):
        pass


class Failing(Fake):
    def terraform_apply(self, path):
        raise i.FactoryError("fixture failure")


class InfrastructureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.repo = self.base/"repo"
        self.repo.mkdir()
        self.work = self.repo/"infra"
        self.work.mkdir()
        (self.work/"main.tf").write_text("# fixture\n")
        (self.work/".terraform.lock.hcl").write_text("# fixture\n")
        (self.work/"inventory.ini").write_text("[staging]\nlocalhost\n")
        (self.work/"check.yml").write_text("---\n")
        (self.repo/".gitignore").write_text("ignored.tfvars\n")
        self.git("init","-q")
        self.git("add",".")
        self.git("-c","user.name=test","-c","user.email=test@example.invalid","commit","-qm","fixture")
        self.exe = self.base/"engine"
        self.exe.write_text("#!/bin/sh\nexit 0\n")
        self.exe.chmod(0o700)
        data = self.base/"data"; data.mkdir(mode=0o700)
        self.root = self.base/"ledger"
        self.value = dict(id="fixture", engine="terraform", executable=str(self.exe),
                          executable_sha256=i.file_hash(self.exe), commit=self.git("rev-parse","HEAD").strip(),
                          directory="infra", environment="staging", credential_env=[], timeout_seconds=10,
                          data_dir=str(data), workspace="staging")

    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.repo),*args],text=True,stderr=subprocess.DEVNULL)

    def record(self, prepared=True):
        i.init(self.root,self.value)
        record=i.common.read_json(self.root/"state.json")
        if prepared: i.prepare(self.root,record,self.repo,Fake)
        return record

    def test_manifest_rejects_production_and_extra_fields(self):
        for extra in ({"environment":"production"},{"workspace":"default"},{"credential_env":["TF_CLI_ARGS"]},
                      {"directory":"../infra"},{"timeout_seconds":0},{"arguments":["destroy"]}):
            with self.subTest(extra=extra), self.assertRaises(i.FactoryError):
                i.plan(dict(self.value,**extra))

    def test_counts_no_values(self):
        s=i.summarize(raw(["create"],["update"],["read"],["no-op"]),2)
        self.assertEqual(s["resource_counts"]["create"],1)
        self.assertEqual(s["resource_counts"]["update"],1)
        self.assertEqual(s["blocked_reasons"],[])
        self.assertNotIn("secret",json.dumps(s))

    def test_destructive_unknown_vectors(self):
        for action in (["delete"],["create","delete"],["delete","create"],["forget"],[],["invoke"]):
            with self.subTest(action=action):
                self.assertIn("destructive_or_unknown_action",i.summarize(raw(action),2)["blocked_reasons"])

    def test_moves_imports_drift_checks_and_actions_blocked(self):
        for field in ("previous_address","deposed","importing"):
            value=raw(["create"]);value["resource_changes"][0][field]="fixture"
            self.assertIn("move_import_or_deposed",i.summarize(value,2)["blocked_reasons"])
        for extra in ({"resource_drift":[{}]},{"complete":False},{"deferred_changes":[{}]},
                      {"applyable":False},{"action_invocations":[{}]},{"checks":[{"status":"fail"}]}):
            self.assertTrue(i.summarize(raw(["create"],**extra),2)["blocked_reasons"])

    def test_no_changes_and_inconsistent_exit(self):
        self.assertFalse(i.summarize(raw(["no-op"]),0)["blocked_reasons"])
        self.assertTrue(i.summarize(raw(["create"]),0)["blocked_reasons"])
        self.assertTrue(i.summarize(raw(["no-op"]),2)["blocked_reasons"])

    def test_human_approval_apply_verify(self):
        r=self.record()
        self.assertEqual(r["state"],"planned")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)
        with self.assertRaises(i.FactoryError): i.approve(r,"0"*64,"review")
        i.approve(r,r["saved_plan_sha256"],"review")
        i.apply(self.root,r,self.repo,Fake)
        self.assertEqual(r["state"],"applied_unverified")
        i.confirm(r,"verified")
        self.assertEqual(r["state"],"verified")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)

    def test_digest_tampering(self):
        r=self.record()
        i.approve(r,r["saved_plan_sha256"],"review")
        (self.root/"saved.plan").write_bytes(b"changed")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)

    def test_expiry(self):
        r=self.record(); i.approve(r,r["saved_plan_sha256"],"review")
        r["approved_until"]="2000-01-01T00:00:00+00:00"
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)

    def test_failure_never_retries(self):
        r=self.record();i.approve(r,r["saved_plan_sha256"],"review")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Failing)
        self.assertEqual(i.common.read_json(self.root/"state.json")["state"],"recovery_required")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)
        i.withdraw(r,"reconciled")
        self.assertEqual(r["state"],"withdrawn")

    def test_dirty_ignored_source(self):
        r=self.record(False)
        (self.work/"ignored.tfvars").write_text("ignored")
        with self.assertRaises(i.FactoryError): i.prepare(self.root,r,self.repo,Fake)
        (self.work/"ignored.tfvars").unlink()
        (self.work/"main.tf").write_text("changed")
        with self.assertRaises(i.FactoryError): i.prepare(self.root,r,self.repo,Fake)

    def test_assume_unchanged_cannot_hide_modified_source(self):
        r=self.record(False)
        self.git("update-index","--assume-unchanged","infra/main.tf")
        (self.work/"main.tf").write_text("hidden modification")
        with self.assertRaises(i.FactoryError): i.prepare(self.root,r,self.repo,Fake)

    def test_changed_executable_refused(self):
        r=self.record(False)
        self.exe.write_text("#!/bin/sh\nexit 1\n")
        with self.assertRaises(i.FactoryError): i.prepare(self.root,r,self.repo,Fake)

    def test_ansible_is_check_only(self):
        self.value.pop("data_dir");self.value.pop("workspace")
        self.value.update(engine="ansible-playbook",inventory="inventory.ini",playbook="check.yml")
        r=self.record()
        self.assertEqual(r["state"],"check_completed")
        with self.assertRaises(i.FactoryError): i.approve(r,"x","review")
        with self.assertRaises(i.FactoryError): i.apply(self.root,r,self.repo,Fake)

    def test_engine_fixed_commands_and_environment(self):
        r=self.record(False)
        with patch.dict(os.environ,{"TF_CLI_ARGS":"-destroy","CLOUDFLARE_API_TOKEN":"secret","OPENAI_API_KEY":"secret"}):
            engine=i.Engine(self.value,self.work,self.root)
        self.assertNotIn("TF_CLI_ARGS",engine.env)
        self.assertNotIn("CLOUDFLARE_API_TOKEN",engine.env)
        self.assertNotIn("OPENAI_API_KEY",engine.env)
        with patch.object(engine,"run",return_value=(0,b"production")):
            with self.assertRaises(i.FactoryError): engine.workspace()
        with patch.object(engine,"workspace"),patch.object(engine,"run",return_value=(0,b"")) as run:
            engine.terraform_apply(self.root/"saved.plan")
            self.assertEqual(run.call_args.args[0],["apply","-input=false","-no-color","-lock=true","-lock-timeout=30s",str(self.root/"saved.plan")])

    def test_independent_module_bundle(self):
        bundle=self.base/"bundle"
        modules.install(modules.SOURCE,bundle,modules.configuration("infrastructure",[],[]))
        self.assertEqual(modules.verify(bundle)["enabled"],["core","infrastructure_manager"])
        out=subprocess.run([sys.executable,"-B",str(bundle/"scripts/factory_infrastructure.py"),"--help"],capture_output=True)
        self.assertEqual(out.returncode,0,out.stderr)
        self.assertFalse((bundle/"scripts/factory_launcher.py").exists())

    def test_time_limit_lets_the_engine_save_its_state(self):
        marker = self.base / "saved"
        self.exe.write_text("#!/usr/bin/python3\nimport pathlib, sys, time\n"
            "try: time.sleep(30)\nexcept KeyboardInterrupt:\n"
            "    time.sleep(0.5); pathlib.Path(%r).touch(); sys.exit(1)\n" % str(marker))
        self.root.mkdir(mode=0o700)
        engine = i.Engine(dict(self.value, timeout_seconds=1), self.work, self.root)
        with patch("sys.stderr"), self.assertRaisesRegex(i.FactoryError, "time limit"):
            engine.run(["apply"])
        self.assertTrue(marker.exists())
        self.exe.write_text("#!/usr/bin/python3\nimport signal, time\nsignal.signal(signal.SIGINT, signal.SIG_IGN)\ntime.sleep(30)\n")
        with patch("sys.stderr"), patch.object(i, "GRACE_SECONDS", 0.5), self.assertRaises(i.FactoryError):
            start = time.monotonic()
            engine.run(["apply"])
        self.assertLess(time.monotonic() - start, 10)

    def test_repeated_signals_wait_for_the_engine(self):
        self.exe.write_text("#!/usr/bin/python3\nimport pathlib, sys, time\nbase = pathlib.Path(sys.argv[1])\n"
            "try: (base / 'started').touch(); time.sleep(30)\nexcept KeyboardInterrupt:\n"
            "    time.sleep(1.5); (base / 'saved').touch(); sys.exit(1)\n")
        program = ("import sys, json; from pathlib import Path; import factory_infrastructure as i\n"
                   "value, work, root = json.loads(sys.argv[1]), *map(Path, sys.argv[2:])\n"
                   "try: i.Engine(value, work, root).run([str(root)])\n"
                   "except i.FactoryError as exc: print(exc); sys.exit(5)")
        running = []
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            root = self.base / number.name; root.mkdir(mode=0o700)
            running.append((number, root, subprocess.Popen([sys.executable, "-B", "-c", program, json.dumps(self.value), str(self.work), str(root)],
                            cwd=Path(i.__file__).parent, start_new_session=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)))
        for number, root, process in running:
            limit = time.monotonic() + 8
            while not (root / "started").exists() and time.monotonic() < limit: time.sleep(0.02)
            for _ in range(3):
                os.killpg(process.pid, number); time.sleep(0.2)
        for number, root, process in running:
            with self.subTest(number=number):
                out, _ = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 5)
                self.assertIn(number.name, out)
                self.assertTrue((root / "saved").exists())


if __name__ == "__main__": unittest.main()
