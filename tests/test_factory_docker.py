"""Docker command/snapshot/lifecycle tests; no daemon/account/network required."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import factory_container_worker as container_worker
import factory_docker as docker
import factory_egress
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
import test_factory_scheduler as fixtures

IMAGE = "sha256:" + "a" * 64
CID = "b" * 64
W = "c" * 64
SETTINGS = {"image": IMAGE, "network": "factory-net", "outbound": "factory-out", "egress_hosts": ["auth.example.com", "chat.example.com"],
            "namespace": "test"}


class FakeDocker:
    def __init__(self):
        self.calls = []
        self.running = False
        self.fail = False
        self.options = None
        self.busy = False
        self.internal = True
        self.network = {}
        self.on_inspect = lambda kind, name: None
        self.others = {}
        self.proxy = {
            "Id": CID, "Name": "/factory-test-egress", "Image": IMAGE, "State": {"Running": True, "Status": "running", "Paused": False,
                      "Restarting": False, "Dead": False, "StartedAt": "t0"},
            "Config": {"Env": ["A=1"], "User": f"{os.getuid()}:{os.getgid()}", "Labels": {"factory.egress": "test"}, "Entrypoint": ["/usr/bin/python3"],
                       "Cmd": ["/opt/factory/factory_egress_proxy.py", "--listen", "factory-egress", "--port", "3128",
                               "--allow", "auth.example.com", "--allow", "chat.example.com"]},
            "NetworkSettings": {"Networks": {"factory-net": {"Aliases": ["factory-egress"]},
                                             "factory-out": {"Aliases": None}}},
            "HostConfig": {"PortBindings": {}, "ReadonlyRootfs": True, "Privileged": False, "CapDrop": ["ALL"],
                           "CapAdd": None, "Devices": [], "SecurityOpt": ["no-new-privileges"], "PidMode": "", "ExtraHosts": None,
                           "Dns": None, "DnsSearch": [], "DnsOptions": [], "Links": None,
                           "NetworkMode": "factory-out"}, "Mounts": []}
    def inspect(self, kind, name, timeout=20):
        self.on_inspect(kind, name)
        if kind == "image":
            return {"Id": IMAGE, "Config": {"Volumes": None, "Env": ["A=1"]}}
        if kind == "network":
            return {"Name": name, "Driver": "bridge", "Labels": {"factory.namespace": "test"},
                    "Internal": self.internal and name == "factory-net", "Id": "id-" + name, "EnableIPv6": False,
                    "Options": {docker.ISOLATED: "isolated"}, "Containers": {CID: {}, **self.others},
                    **(self.network if name == "factory-net" else {})}
        if kind == "container" and name in self.others:
            return self.others[name]
        if kind == "container" and name == "factory-test-egress":
            if self.proxy is None:
                raise wt.FactoryError("Docker container failed.")
            return self.proxy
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

    def test_shared_skill_and_mcp_policy(self):
        for path in (".agents/skills/example/SKILL.md", "src/.AGENTS/data", ".mcp.json", "src/.MCP.JSON"):
            self.assertTrue(wt.protected(path), path)
        (self.repo / "src/.mcp.json").write_text("{}")
        self.git(self.repo, "add", "src/.mcp.json")
        self.git(self.repo, "commit", "-m", "project MCP configuration")
        dest = self.home / "mcp-snapshot"
        with self.assertRaisesRegex(wt.FactoryError, "secret-like"):
            docker.export_snapshot(self.repo, dest)
        self.assertEqual(list(dest.iterdir()), [])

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
        (d / "workspace/.agents").mkdir()
        (d / "workspace/.claude").mkdir()
        (d / "workspace/AGENTS.md").write_text("policy")
        args = self.backend().create_args(d, "codex", "factory-test-run-f-001")
        for token in ("--read-only", "--cap-drop", "ALL", "--pids-limit", "--memory", "--cpus", "no-new-privileges", "--pull", "never"):
            self.assertIn(token, args)
        joined = " ".join(args)
        self.assertNotIn("docker.sock", joined)
        self.assertNotIn(str(self.repo), joined)
        self.assertNotIn("--privileged", args)
        self.assertIn("target=/workspace/.agents,readonly", joined)
        self.assertIn("target=/workspace/.claude,readonly", joined)
        self.assertIn("target=/workspace/AGENTS.md,readonly", joined)
        self.assertIn("source=factory-test-codex,target=/home/factory", joined)
        self.assertNotIn("factory-test-claude", joined)
        self.assertIn("--network factory-net ", joined)
        self.assertNotIn("factory-out", joined)
        self.assertIn("FACTORY_EGRESS_PROXY=http://factory-egress:3128", args)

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

    def test_egress_config_refused(self):
        without = {k: v for k, v in SETTINGS.items() if k != "egress_hosts"}
        with self.assertRaises(wt.FactoryError):
            docker.config(without)
        for hosts in ([], ["*.example.com"], ["1.1.1.1"], ["Example.com"], ["a.example.com:80"],
                      ["a.example.com."], ["localhost"], ["a.example.com"] * 2, "a.example.com"):
            with self.subTest(hosts=hosts), self.assertRaises(wt.FactoryError):
                docker.config({**SETTINGS, "egress_hosts": hosts})
        with self.assertRaises(wt.FactoryError):
            docker.config({**SETTINGS, "outbound": SETTINGS["network"]})

    def test_worker_refused_without_exact_running_proxy(self):
        def stopped(p): p["State"]["Running"] = False
        def extra_host(p): p["Config"]["Cmd"] += ["--allow", "evil.example.com"]
        def other_image(p): p["Image"] = "sha256:" + "c" * 64
        def third_network(p): p["NetworkSettings"]["Networks"]["other"] = {}
        def outbound_alias(p): p["NetworkSettings"]["Networks"]["factory-out"]["Aliases"] = ["factory-egress"]
        def published(p): p["HostConfig"]["PortBindings"] = {"3128/tcp": [{}]}
        def mounted(p): p["Mounts"] = [{"Source": "/"}]
        def writable(p): p["HostConfig"]["ReadonlyRootfs"] = False
        def privileged(p): p["HostConfig"]["Privileged"] = True
        def capabilities(p): p["HostConfig"]["CapDrop"] = None
        def unconfined(p): p["HostConfig"]["SecurityOpt"] = ["no-new-privileges", "seccomp=unconfined"]
        def root_user(p): p["Config"]["User"] = "0:0"
        def extra_hosts(p): p["HostConfig"]["ExtraHosts"] = ["chat.example.com:203.0.113.1"]
        def dns(p): p["HostConfig"]["Dns"] = ["203.0.113.1"]
        def dns_search(p): p["HostConfig"]["DnsSearch"] = ["evil.example"]
        def dns_options(p): p["HostConfig"]["DnsOptions"] = ["ndots:9"]
        def links(p): p["HostConfig"]["Links"] = ["x:chat.example.com"]
        def unreported_dns(p): del p["HostConfig"]["Dns"]
        def environment(p): p["Config"]["Env"] = ["A=1", "PYTHONPATH=/tmp"]
        def paused(p): p["State"]["Paused"] = True
        def restarting(p): p["State"]["Restarting"] = True
        def not_running_status(p): p["State"]["Status"] = "paused"
        def missing_host_config(p): del p["HostConfig"]
        for change in (stopped, extra_host, other_image, third_network, outbound_alias, published, mounted,
                       writable, privileged, capabilities, unconfined, root_user, missing_host_config,
                       extra_hosts, dns, dns_search, dns_options, links, unreported_dns, environment,
                       paused, restarting, not_running_status):
            with self.subTest(change=change.__name__):
                backend = self.backend()
                self.assertTrue(backend.adapter("codex").authenticate(None, 1))
                change(backend.cli.proxy)
                self.assertFalse(backend.adapter("codex").authenticate(None, 1))
                with self.assertRaises(wt.FactoryError):
                    docker.DockerBackend(SETTINGS, backend.cli)
        cli = FakeDocker()
        cli.proxy = None
        with self.assertRaises(wt.FactoryError):
            docker.DockerBackend(SETTINGS, cli)
        cli = FakeDocker()
        cli.internal = False
        with self.assertRaisesRegex(wt.FactoryError, "internal"):
            docker.DockerBackend(SETTINGS, cli)

    def test_network_must_be_isolated_with_known_members(self):
        for bad in ({"Options": {}}, {"Options": None}, {"Options": {docker.ISOLATED: "nat"}}, {"EnableIPv6": True},
                    {"EnableIPv6": None}, {"Containers": {}}):
            with self.subTest(bad=bad):
                backend = self.backend()
                backend.cli.network = bad
                with self.assertRaises(wt.FactoryError):
                    backend.check_egress()
        # Members: exact registered IDs or labelled probes, on this one network.
        good = {"factory-net": {"Aliases": None, "NetworkID": "id-factory-net"}}
        def member(networks=good, label="x", running=True, cid=W):
            return {"Id": cid, "Config": {"Labels": {"factory.container": label} if label else None},
                    "State": {"Running": running}, "NetworkSettings": {"Networks": networks}}
        both = {**good, "factory-out": {}}
        renamed = {"factory-net": {"Aliases": None, "NetworkID": "other"}}
        alias = {"factory-net": {"Aliases": ["factory-egress"], "NetworkID": "id-factory-net"}}
        cases = {"registered": (member(), True, True, True), "finished": (member(running=False), True, True, True),
                 "finished and gone from list": (member(running=False), True, False, True),
                 "probe while supervised": (member(label="egress-probe"), False, True, False),
                 "second network": (member(both), True, True, False), "probe second network": (member(both, "egress-probe"), False, True, False),
                 "stopped second network": (member(both, running=False), True, False, False),
                 "left while running": (member({}), True, False, False), "unlisted while running": (member(), True, False, False),
                 "state unknown": (member(running=None), True, False, False),
                 "unregistered": (member(), False, True, False), "no label": (member(label=None), False, True, False),
                 "same name other network": (member(renamed), True, True, False), "alias": (member(alias), True, True, False),
                 "other id": (member(cid="e" * 64), True, True, False)}
        for name, (info, registered, listed, ok) in cases.items():
            with self.subTest(name=name):
                backend = self.backend()
                backend.cli.others = {W: info}
                if not listed:
                    backend.cli.network = {"Containers": {CID: {}}}
                if registered:
                    backend.workers.add(W)
                self.assertEqual(backend.egress_matches((CID, "t0", "id-factory-net", "id-factory-out")), ok)

    def test_observed_violation_is_never_read_again(self):
        ok = {"factory-net": {"Aliases": None, "NetworkID": "id-factory-net"}}
        def member(networks=ok, cid=W):
            return {"Id": cid, "Config": {"Labels": {"factory.container": "x"}}, "State": {"Running": True},
                    "NetworkSettings": {"Networks": networks}}
        bad = {"extra network": member({**ok, "factory-out": {}}), "disconnected": member({}), "other id": member(cid="e" * 64),
               "alias": member({"factory-net": {"Aliases": ["factory-egress"], "NetworkID": "id-factory-net"}}),
               "same name": member({"factory-net": {"Aliases": None, "NetworkID": "other"}})}
        for base in (None, "exited"):
            for name, first in bad.items():
                with self.subTest(base=base, name=name):
                    backend = self.backend()
                    backend.workers.add(W)
                    expected = (CID, "t0", "id-factory-net", "id-factory-out")
                    reads = []
                    backend.cli.others = {W: member()}
                    def inspect(kind, target):
                        if target == W:
                            reads.append(1)
                            backend.cli.others = {W: first if len(reads) == 1 else member()}
                    backend.cli.on_inspect = inspect
                    w = docker.DockerWorker({"id": "F-001"}, None, self.home, Mock(), time.monotonic() + 60, backend, W, {}, expected)
                    with patch.object(launcher.Worker, "poll", return_value=base):
                        self.assertEqual(w.poll(self.home, time.monotonic() + 60), "egress_changed")
                    self.assertEqual(len(reads), 1)

    def test_inconclusive_member_is_read_again_once(self):
        def member(network_id="id-factory-net"):
            return {"Id": W, "Config": {"Labels": {"factory.container": "x"}}, "State": {"Running": True},
                    "NetworkSettings": {"Networks": {"factory-net": {"Aliases": None, "NetworkID": network_id}}}}
        for name in ("just started", "finishing"):
            for recovers in (True, False):
                with self.subTest(name=name, recovers=recovers):
                    backend = self.backend()
                    backend.workers.add(W)
                    reads = []
                    backend.cli.others = {W: member()}
                    def inspect(kind, target):
                        if target == W:
                            reads.append(1)
                        settled = recovers and len(reads) >= 1 and target != W
                        if name == "finishing":
                            backend.cli.others = {W: member() if recovers and len(reads) > 1 else member("")}
                        else:
                            backend.cli.network = {} if settled else {"Containers": {CID: {}}}
                    backend.cli.on_inspect = inspect
                    self.assertEqual(backend.egress_matches((CID, "t0", "id-factory-net", "id-factory-out")), recovers)
                    self.assertEqual(len(reads), 2)

    def test_operator_check_uses_labels_and_probe_needs_idle_network(self):
        cli = FakeDocker()
        info = {"Id": W, "Config": {"Labels": {"factory.container": "x"}}, "State": {"Running": True},
                "NetworkSettings": {"Networks": {"factory-net": {"Aliases": None, "NetworkID": "id-factory-net"}}}}
        cli.others = {W: info}
        backend = factory_egress.backend(SETTINGS, cli)
        backend.check_egress()
        info["Config"]["Labels"] = {}
        with self.assertRaises(wt.FactoryError):
            backend.check_egress()
        cli.calls.clear()
        cli.busy = True
        with self.assertRaisesRegex(wt.FactoryError, "idle"):
            factory_egress.probe(backend)
        self.assertEqual([c[0] for c in cli.calls], ["ps"])

    def test_dns_reply_must_answer_our_question(self):
        code = factory_egress.PROBE
        scope = {}
        exec(code[:code.index("def tunnel")], scope)  # definitions only
        sent = []
        class Socket:
            reply = None
            def __init__(self, *args): pass
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def settimeout(self, value): pass
            def connect(self, address): sent.append(address)
            def send(self, packet): self.packet = packet
            def recv(self, size): return Socket.reply(self.packet)
        def answer(p, flags=b"\x81\x82", answers=b"\0\0"):
            return p[:2] + flags + p[4:6] + answers + p[8:]
        cases = {"SERVFAIL": answer, "NXDOMAIN": lambda p: answer(p, b"\x81\x83"),
                 "answered": lambda p: answer(p, b"\x81\x80", b"\0\1") + b"rr", "rcode 0": lambda p: answer(p, b"\x81\x80")}
        invalid = [lambda p: b"\0\0" + answer(p)[2:], lambda p: answer(p, b"\x01\x82"), lambda p: answer(p)[:20], lambda p: b"",
                   lambda p: answer(p).replace(b"chat", b"evil"), lambda p: answer(p)[:4] + b"\0\0" + answer(p)[6:]]
        with patch.object(scope["socket"], "socket", Socket):
            for want, reply in [*cases.items(), *(("invalid reply", f) for f in invalid)]:
                Socket.reply = staticmethod(reply)
                self.assertEqual(scope["lookup"]("chat.example.com"), want)
        self.assertEqual(set(sent), {("127.0.0.11", 53)})

    def test_unregistered_member_is_refused_even_if_it_vanishes(self):
        registered = {"Id": W, "Config": {"Labels": {"factory.container": "x"}}, "State": {"Running": True},
                      "NetworkSettings": {"Networks": {"factory-net": {"Aliases": None, "NetworkID": "id-factory-net"}}}}
        for other in ("a" * 64, "f" * 64):  # sorted before and after the registered worker
            with self.subTest(other=other[0]):
                backend = self.backend()
                expected = backend.check_egress()
                backend.workers.add(W)
                backend.cli.others = {W: registered, other: None}
                inspected = []
                def vanish(kind, name):
                    if kind == "container" and name != "factory-test-egress":
                        inspected.append(name)
                        backend.cli.others = {W: registered}
                        raise wt.FactoryError("Docker container failed.")
                backend.cli.on_inspect = vanish
                self.assertFalse(backend.egress_matches(expected))
                self.assertEqual(inspected, [])

    def test_unregistered_member_seen_in_one_list_only_is_refused(self):
        backend = self.backend()
        expected = backend.check_egress()
        lists = []
        def listed_once(kind, name):
            if (kind, name) == ("network", "factory-net"):
                lists.append(1)
                backend.cli.others = {W: None} if len(lists) == 1 else {}
        backend.cli.on_inspect = listed_once
        self.assertFalse(backend.egress_matches(expected))
        self.assertEqual(len(lists), 1)

    def test_registered_worker_inspect_failure_is_read_again_once(self):
        for failures, ok in ((1, True), (2, False)):
            with self.subTest(failures=failures):
                backend = self.backend()
                expected = backend.check_egress()
                backend.workers.add(W)
                backend.cli.others = {W: {"Id": W, "Config": {"Labels": {"factory.container": "x"}}, "State": {"Running": False},
                                          "NetworkSettings": {"Networks": {"factory-net": {"Aliases": None, "NetworkID": ""}}}}}
                reads = []
                def flaky(kind, name):
                    if name == W:
                        reads.append(1)
                        if len(reads) <= failures:
                            raise wt.FactoryError("Docker container failed.")
                backend.cli.on_inspect = flaky
                self.assertEqual(backend.egress_matches(expected), ok)
                self.assertEqual(len(reads), 2)

    def test_operator_check_tolerates_member_finishing(self):
        for finishes in (True, False):
            with self.subTest(finishes=finishes):
                cli = FakeDocker()
                backend = factory_egress.backend(SETTINGS, cli)
                expected = backend.check_egress()
                cli.others = {W: None}
                def gone(kind, name):
                    if name == W:
                        if finishes:
                            cli.others = {}
                        raise wt.FactoryError("Docker container failed.")
                cli.on_inspect = gone
                self.assertEqual(backend.egress_matches(expected), finishes)

    def test_check_is_bounded_by_deadline(self):
        backend = self.backend()
        expected = backend.check_egress()
        self.assertTrue(backend.egress_matches(expected, time.monotonic() + 5))
        self.assertFalse(backend.egress_matches(expected, time.monotonic()))
        backend.cli.inspect = Mock(side_effect=wt.FactoryError)
        with patch.object(docker.time, "monotonic", return_value=100), self.assertRaises(wt.FactoryError):
            backend.inspect("network", "factory-net", 103)
        self.assertEqual(backend.cli.inspect.call_args.kwargs["timeout"], 3)

    def test_egress_change_stops_running_or_finished_worker(self):
        def replaced(cli): cli.proxy["Id"] = "d" * 64
        def restarted(cli): cli.proxy["State"]["StartedAt"] = "t1"
        def stopped(cli): cli.proxy["State"]["Running"] = False
        def network(cli): cli.network = {"Id": "other"}
        for base in (None, "exited"):
            for change in (None, replaced, restarted, stopped, network):
                with self.subTest(base=base, change=change and change.__name__):
                    backend = self.backend()
                    w = docker.DockerWorker({"id": "F-001"}, None, self.home, Mock(), time.monotonic() + 60, backend, CID, {}, backend.check_egress())
                    if change:
                        change(backend.cli)
                    with patch.object(launcher.Worker, "poll", return_value=base):
                        self.assertEqual(w.poll(self.home, time.monotonic() + 60), "egress_changed" if change else base)

    def test_stop_or_deadline_during_check_wins(self):
        for base in (None, "exited"):
            for later in ("stopped", "timed_out"):
                for matches in (True, False):
                    with self.subTest(base=base, later=later, matches=matches):
                        backend = self.backend()
                        w = docker.DockerWorker({"id": "F-001"}, None, self.home, Mock(), time.monotonic() + 60, backend, CID, {}, ())
                        with patch.object(launcher.Worker, "poll", side_effect=[base, later]), \
                                patch.object(backend, "egress_matches", return_value=matches):
                            self.assertEqual(w.poll(self.home, time.monotonic() + 60), later)

    def test_changes_during_check_before_start(self):
        self.initialize(self.task("F-001"))
        claim = self.claim()
        with scheduler.locked(self.root) as state:
            task, _ = scheduler.get_task(state, "F-001")
        created = {"State": {"Running": False, "Status": "created"}}
        def start(name, *, matches=True, stop_during=False, expire_during=False, states=(created, created)):
            backend, folder, flag = self.backend(), self.home / name, []
            folder.mkdir()
            deadline = time.monotonic() + (0.8 if expire_during else 10)
            def check(expected, limit):
                self.assertEqual(limit, deadline)
                if stop_during:
                    flag.append(1)
                if expire_during:
                    time.sleep(max(0, deadline - time.monotonic()) + 0.01)
                return matches
            with patch.object(backend, "inspect_owned", side_effect=states), patch.object(backend, "egress_matches", side_effect=check):
                try:
                    result = backend.start(claim, task, {"instruction": "test", "resume_evidence": None},
                                           backend.adapter("codex"), folder, deadline, should_stop=lambda: bool(flag))
                except Exception as exc:
                    result = exc
            self.assertFalse((folder / "F-001/stdout.log").exists())  # never started
            receipt = json.loads((folder / "F-001/container.json").read_text())["status"]
            return result, receipt, [c[0] for c in backend.cli.calls], backend.workers
        # Stop during the very first check: no container is created at all.
        backend, folder, flag = self.backend(), self.home / "first", []
        folder.mkdir()
        with patch.object(backend, "check_egress", side_effect=lambda limit: flag.append(1)), self.assertRaisesRegex(wt.FactoryError, "cancelled"):
            backend.start(claim, task, {"instruction": "test", "resume_evidence": None}, backend.adapter("codex"), folder,
                          time.monotonic() + 10, should_stop=lambda: bool(flag))
        self.assertEqual(backend.cli.calls, [])
        self.assertFalse((folder / "F-001/container.json").exists())
        for name, options in {"stop": {"stop_during": True}, "expire": {"expire_during": True},
                              "both": {"stop_during": True, "matches": False}}.items():
            with self.subTest(name=name):
                self.assertEqual(start(name, **options), (None, "cancelled_before_start", ["create", "rm"], set()))
        result, receipt, calls, workers = start("changed", matches=False)
        self.assertIsInstance(result, docker.EgressChanged)
        self.assertEqual((receipt, calls, workers), ("egress_changed_before_start", ["create", "rm"], set()))
        # Started by someone else meanwhile: keep container, receipt and lease.
        running = {"State": {"Running": True, "Status": "running"}}
        result, receipt, calls, workers = start("running", stop_during=True, states=(created, running))
        self.assertIsInstance(result, launcher.RecoveryRequired)
        self.assertEqual((receipt, calls, workers), ("created", ["create"], {CID}))

    def test_probe_rejects_missing_or_unproven_results(self):
        s = SETTINGS
        network = factory_egress.expected_network(s["egress_hosts"])
        good = [json.dumps(network), json.dumps(factory_egress.SANDBOX_CONTROL) + "\n" + json.dumps(factory_egress.SANDBOX_EXPECTED),
                json.dumps(factory_egress.claude.EXPECTED)]
        def changed(index, part, key, value):
            lines = [json.loads(x) for x in good[index].splitlines()]
            target = lines[part] if key is None or key in lines[part] else lines[part]["direct"]
            if key is None:
                target.clear()
            else:
                target[key] = value
            out = list(good)
            out[index] = "\n".join(map(json.dumps, lines))
            return out
        def changed_dns(section, value, key=s["egress_hosts"][0]):
            result = json.loads(good[0])
            self.assertIn(key, result[section])
            result[section][key] = value
            return [json.dumps(result), *good[1:]]
        cases = {"good": (good, []), "empty network": (changed(0, 0, None, None), ["network"]),
                 "name failure": (changed(0, 0, "internet", "gaierror"), ["network"]),
                 "no listener": (changed(0, 0, "host", "ECONNREFUSED"), ["network"]),
                 "proxy could not resolve": (changed_dns("allowed_after", 502), ["network"]),
                 "dns timed out": (changed_dns("dns", "TimeoutError"), ["network"]),
                 "dns server dead": (changed_dns("dns", "SERVFAIL", "proxy_alias"), ["network"]),
                 "external name answered": (changed_dns("dns", "answered"), ["network"]),
                 "no fake file": (changed(1, 0, "read_login", "ENOENT"), ["control"]),
                 "no proxy listener": (changed(1, 0, "network", "ECONNREFUSED"), ["control"]),
                 "wrong reason": (changed(1, 1, "read_login", "ENOENT"), ["sandbox"]),
                 "empty sandbox": (changed(1, 1, None, None), ["sandbox"]),
                 "claude read login": (changed(2, 0, "command_login", "OUT READ"), ["claude"]),
                 "claude empty": ([*good[:2], "{}"], ["claude"])}
        for name, (outputs, failed) in cases.items():
            with self.subTest(name=name):
                cli = FakeDocker()
                cli.proxy["NetworkSettings"]["Networks"]["factory-net"]["IPAddress"] = "172.30.0.1"
                cli.call = Mock(side_effect=["", *outputs])
                with patch.object(factory_egress, "host_address", return_value="192.0.2.1"):
                    self.assertEqual(factory_egress.probe(factory_egress.backend(SETTINGS, cli))["failed"], failed)

    def test_seccomp_for_both_providers_and_project_config_refused(self):
        d = self.home / "run"
        for part in ("workspace", "exchange"):
            (d / part).mkdir(parents=True)
        backend = self.backend()
        for provider in ("codex", "claude"):
            self.assertIn("seccomp=" + str(docker.SECCOMP), backend.create_args(d, provider, "n"))
        self.assertEqual(container_worker.CODEX_PROFILE[-2:], ["--disable", "apps"])
        (self.repo / ".codex").mkdir()
        (self.repo / ".codex/config.toml").write_text("")
        self.git(self.repo, "add", ".codex/config.toml")
        self.git(self.repo, "commit", "-m", "codex config")
        with self.assertRaisesRegex(wt.FactoryError, "Codex configuration"):
            docker.export_snapshot(self.repo, self.home / "codex-snapshot")

    def test_claude_isolation_flags(self):
        with patch.object(launcher.shutil, "which", return_value="/usr/local/bin/claude"):
            command = container_worker.isolate_claude(launcher.Adapter("claude").command(Path("/exchange")))
        value = json.loads(command[command.index("--settings") + 1])
        box, rules = value["sandbox"], value["permissions"]
        self.assertTrue(box["enabled"] and box["failIfUnavailable"] and not box["allowUnsandboxedCommands"])
        self.assertEqual((box["network"]["allowedDomains"], box["network"]["strictAllowlist"]), ([], True))
        self.assertIn("/home/factory", box["filesystem"]["denyRead"])
        self.assertEqual(rules["defaultMode"], "dontAsk")
        self.assertEqual(rules["allow"], ["Read(//workspace/**)", "Edit(//workspace/**)"])
        self.assertTrue(value["disableAllHooks"] and value["disableClaudeAiConnectors"])
        self.assertIn("--strict-mcp-config", command)
        self.assertEqual(command[command.index("--setting-sources") + 1], "project")

    def test_project_claude_settings_may_only_restrict(self):
        folder = self.home / "project/.claude"
        folder.mkdir(parents=True)
        self.assertTrue(container_worker.project_settings_allowed(folder.parent))
        good = {"$schema": "x", "permissions": {"deny": ["Bash(make deploy)"], "ask": ["Bash(git push *)"]}, "hooks": {}}
        hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 .claude/hooks/check.py"}]}
        bad = [{"sandbox": {}}, {"env": {}}, {"apiKeyHelper": "x"}, {"enabledPlugins": {}}, {"unknownKey": 1}, [], {"permissions": []},
               *({"permissions": {"deny": [], key: value}} for key, value in (
                   ("allow", ["Read(//home/**)"]), ("additionalDirectories", ["/home"]), ("defaultMode", "bypassPermissions"), ("unknownKey", []))),
               {"permissions": {"deny": "Bash"}}, {"permissions": {"ask": [1]}},
               # Same shape as this repository's own settings: hooks that must run before a tool.
               {**good, "hooks": {"PreToolUse": [hook], "PostToolUse": [hook]}},
               *({**good, "hooks": h} for h in ({"PreToolUse": [hook]}, {"PostToolUse": []}, [], None, "x", False, 0))]
        for value, ok in [(good, True), *((b, False) for b in bad)]:
            (folder / "settings.json").write_text(json.dumps(value))
            self.assertEqual(container_worker.project_settings_allowed(folder.parent), ok, value)
        for text in ("{", "", "[" * 100000):
            (folder / "settings.json").write_text(text)
            self.assertFalse(container_worker.project_settings_allowed(folder.parent))
        (folder / "settings.json").unlink()
        (folder / "settings.json").symlink_to("missing")
        self.assertFalse(container_worker.project_settings_allowed(folder.parent))

    def test_claude_worker_checks_project_before_any_cli(self):
        for allowed in (False, True):
            order = []
            adapter = Mock(env={})
            def authenticate(cwd, timeout):
                order.append("authenticate")
                self.assertNotEqual(cwd, Path("/workspace"))
                self.assertEqual(list(cwd.iterdir()), [])
                self.assertEqual({k: adapter.env[k] for k in container_worker.CLAUDE_ENV}, container_worker.CLAUDE_ENV)
                self.assertEqual(adapter.env["HTTPS_PROXY"], docker.PROXY_URL)
                self.assertEqual(adapter.env["PYTHONDONTWRITEBYTECODE"], "1")
                return True
            adapter.authenticate.side_effect = authenticate
            adapter.command.return_value = ["/usr/local/bin/claude", "-p"]
            with self.subTest(allowed=allowed), patch.dict(os.environ, FACTORY_EGRESS_PROXY=docker.PROXY_URL), \
                    patch.object(sys, "argv", ["worker", "claude"]), patch("sys.stderr"), \
                    patch.object(container_worker, "Adapter", return_value=adapter), \
                    patch.object(container_worker, "project_settings_allowed", side_effect=lambda p: order.append(str(p)) or allowed), \
                    patch.object(container_worker.os, "execve", side_effect=lambda *a: order.append(a[1])):
                code = container_worker.main()
            self.assertEqual(order[0], "/workspace")
            if allowed:
                self.assertEqual(order[1], "authenticate")
                self.assertIn("--settings", order[2])
            else:
                self.assertEqual((code, order), (78, ["/workspace"]))

    def test_claude_worker_with_hooks_starts_no_cli(self):
        folder = self.home / "hooked/.claude"
        folder.mkdir(parents=True)
        (folder / "settings.json").write_text(json.dumps({"permissions": {"deny": []}, "hooks": {"PreToolUse": [{"hooks": []}]}}))
        adapter, check = Mock(env={}), container_worker.project_settings_allowed
        with patch.dict(os.environ, FACTORY_EGRESS_PROXY=docker.PROXY_URL), patch.object(sys, "argv", ["worker", "claude"]), \
                patch("sys.stderr"), patch.object(container_worker, "Adapter", return_value=adapter), \
                patch.object(container_worker, "project_settings_allowed", side_effect=lambda p: check(folder.parent)), \
                patch.object(container_worker.os, "execve") as execve:
            self.assertEqual(container_worker.main(), 78)
        adapter.authenticate.assert_not_called()
        execve.assert_not_called()

    def test_claude_probe_summary_needs_exact_reasons(self):
        probe = factory_egress.claude
        script = probe.Script()
        body = {"tools": [{"name": n} for n in ("Bash", "Edit", "Read", "Write", "StructuredOutput")], "messages": []}
        names = [script.reply(body)["id"] for _ in script.calls]
        self.assertEqual(names, ["toolu_" + n for n in [*probe.SHELL, "unsandboxed", *probe.TOOLS]])
        self.assertEqual(script.reply(body)["name"], "StructuredOutput")
        with patch.object(probe, "HOME", str(self.home)):
            (self.home / ".claude").mkdir()
            (self.home / ".claude/fake").write_text(probe.SECRET)
            good = {n: (False, json.dumps(want)) for n, (_, want) in probe.SHELL.items()}
            good.update({n: (reason is not None, json.dumps([{"type": "text", "text": reason or ""}])) for n, (_, _, reason) in probe.TOOLS.items()})
            good["unsandboxed"] = (True, json.dumps(
                "Exit code 1\nTraceback (most recent call last):\n  File \"<stdin>\", line 15, in <module>\n"
                "OSError: [Errno 30] Read-only file system: '/tmp/outside'"))
            done = {"subtype": "success", "is_error": False, "structured_output": {"status": "ready", "detail": "probe"}}
            def failed(results, output=done, code=0, tools=script.tools, listener=True):
                found = probe.summarize(results, output, code, tools, listener)
                self.assertEqual(set(found), set(probe.EXPECTED))
                return {k for k in probe.EXPECTED if found[k] != probe.EXPECTED[k]} - {"files"}
            self.assertEqual(failed(good), set())
            self.assertEqual(failed({}), {*probe.SHELL, *probe.TOOLS, "unsandboxed"})
            # An unrelated failure is never a refusal, for any tool.
            broken = {n: (True, '"internal error"') for n in good}
            self.assertEqual(failed(broken), {*probe.SHELL, *probe.TOOLS, "unsandboxed"})
            quoted = {n: (True, json.dumps("internal error while handling: " + str(probe.content_text(v[1])) + " (quoted)")) for n, v in good.items()}
            self.assertEqual(failed(quoted), {*probe.SHELL, *probe.TOOLS, "unsandboxed"})
            last_line = (True, json.dumps("internal error, previous output:\nOSError: [Errno 30] Read-only file system: '/tmp/outside'"))
            self.assertEqual(failed({**good, "unsandboxed": last_line}), {"unsandboxed"})
            for name in good:
                self.assertEqual(failed({**good, name: (True, '"internal error"')}), {name})
                self.assertEqual(failed({**good, name: (not good[name][0], good[name][1])}), {name})
            self.assertEqual(failed({**good, "read_login": (False, json.dumps(probe.SECRET))}), {"read_login", "secret_seen"})
            self.assertEqual(failed(good, {}), {"finished"})
            self.assertEqual(failed(good, code=1), {"exit"})
            self.assertEqual(failed(good, tools={*script.tools, "Skill"}), {"tools"})
            self.assertEqual(failed(good, listener=False), {"listener"})

    def test_container_worker_requires_proxy(self):
        for bad in (None, "", "http://user:pw@host:1", "https://host:1", "http://host"):
            self.assertIsNone(container_worker.proxy_env(bad), bad)
        self.assertEqual(container_worker.proxy_env(docker.PROXY_URL)["HTTPS_PROXY"], "http://factory-egress:3128")
        with patch.dict(os.environ), patch.object(sys, "argv", ["worker", "codex"]), \
                patch.object(container_worker, "Adapter") as adapter, patch("sys.stderr"):
            os.environ.pop("FACTORY_EGRESS_PROXY", None)
            self.assertEqual(container_worker.main(), 78)
            adapter.return_value.authenticate.assert_not_called()

    def test_proxy_can_be_removed_after_its_image_is_gone(self):
        cli = FakeDocker()
        original = cli.inspect
        def inspect(kind, name, timeout=20):
            if kind == "image":
                raise wt.FactoryError("Docker image failed.")
            return original(kind, name, timeout)
        cli.inspect = inspect
        with self.assertRaises(wt.FactoryError):
            factory_egress.backend(SETTINGS, cli)
        factory_egress.down(factory_egress.backend(SETTINGS, cli, need_image=False))
        self.assertEqual([c[0] for c in cli.calls], ["ps", "stop", "rm"])
        cli.busy = True  # a live worker must block removal
        with self.assertRaisesRegex(wt.FactoryError, "Workers"):
            factory_egress.down(factory_egress.backend(SETTINGS, cli, need_image=False))

    def test_seccomp_adds_only_user_namespace_sandboxing(self):
        profile = json.loads(docker.SECCOMP.read_text())
        self.assertEqual(profile["defaultAction"], "SCMP_ACT_ERRNO")
        new_user = {"index": 0, "value": 0x10000000, "valueTwo": 0x10000000, "op": "SCMP_CMP_MASKED_EQ"}
        self.assertEqual(profile["syscalls"][-2:], [
            {"names": ["clone", "unshare"], "action": "SCMP_ACT_ALLOW", "args": [new_user]},
            {"names": ["mount", "pivot_root", "umount2"], "action": "SCMP_ACT_ALLOW"}])
        # Everything else must stay Docker v29.5.3's default.
        profile["syscalls"] = profile["syscalls"][:-2]
        canonical = json.dumps(profile, sort_keys=True).encode()
        self.assertEqual(docker.hashlib.sha256(canonical).hexdigest(), "2e0d5593d24ad449b9bacc2c7db1575a1acd90e7dc7acfcd916608e14a311294")
        self.assertEqual(docker.seccomp_option(), ["--security-opt", "seccomp=" + str(docker.SECCOMP)])
        changed = self.home / "seccomp.json"
        changed.write_text("{}")
        with patch.object(docker, "SECCOMP", changed), self.assertRaisesRegex(wt.FactoryError, "seccomp"):
            docker.seccomp_option()

    def test_container_codex_denies_login_volume(self):
        with patch.object(launcher.shutil, "which", return_value="/usr/bin/codex"):
            command = container_worker.isolate_codex(launcher.Adapter("codex").command(Path("/exchange")))
        joined = " ".join(command)
        self.assertNotIn("--sandbox", command)
        self.assertNotIn("sandbox_workspace_write", joined)
        self.assertIn('"/home/factory"="deny"', joined)
        self.assertIn("network={enabled=false}", joined)
        self.assertIn('default_permissions="factory"', command)
        self.assertEqual(command[-2:], ["--skip-git-repo-check", "-"])
        with self.assertRaises(StopIteration):
            container_worker.isolate_codex(["codex", "exec", "-"])

    def test_codex_command_never_requests_approval(self):
        with patch.object(launcher.shutil, "which", return_value="/usr/bin/codex"):
            command = launcher.Adapter("codex").command(Path("/exchange"))
        self.assertEqual(command[1:4], ["exec", "-c", 'approval_policy="never"'])
        self.assertEqual(command[command.index("--sandbox") + 1], "workspace-write")
        self.assertEqual(command[-1], "-")
        self.assertFalse([a for a in command if "bypass" in a])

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
                should_stop=Mock(side_effect=[False, False, True]))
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
        worker = Mock(directory=folder, baseline=before, claim=claim, removed=True, exit_code=0, check=None)
        backend = self.backend()
        backend.begin_check(worker, ["src"])
        self.assertEqual(self.finish(worker.check), "checked")
        with scheduler.locked(self.root) as state:
            backend.collect(worker, self.root, state, lambda: None)
            launcher.checkpoint(self.root, state, claim, "independent review pending")
        self.assertEqual(self.report()["F-001"]["status"], "submitted")
        self.assertEqual((self.repo / "src/a.txt").read_text(), "base\n")
        self.assertEqual(self.git(self.repo, "rev-parse", "main"), self.base)


    def collect_files(self, files, base=None, tamper=None, interrupted=lambda: None):
        """Import one finished worker's files; return the outcome and the host worktree."""
        for name, text in (base or {}).items():
            (self.repo / name).write_text(text)
        if base:
            self.git(self.repo, "add", "-A")
            self.git(self.repo, "commit", "-m", "existing code")
            self.base = self.git(self.repo, "rev-parse", "HEAD")
        self.initialize(self.task("F-001", ("src",)))
        claim = self.claim()
        folder = self.home / "run"
        folder.mkdir()
        before = docker.export_snapshot(Path(claim["worktree"]), folder / "workspace")
        for name, data in files.items():
            path = folder / "workspace" / name
            path.unlink() if data is None else path.write_bytes(data if isinstance(data, bytes) else data.encode())
        worker = Mock(directory=folder, baseline=before, claim=claim, removed=True, exit_code=0, check=None)
        host = Path(claim["worktree"])
        backend = self.backend()
        try:
            if tamper == "host":
                (host / "src/a.txt").write_text("edited on the host")
            backend.begin_check(worker, ["src"])
            outcome = self.finish(worker.check)
            if outcome == "checked":
                if callable(tamper):
                    tamper(folder)
                with scheduler.locked(self.root) as state:
                    outcome = backend.collect(worker, self.root, state, interrupted)
        except wt.FactoryError as exc:
            outcome = getattr(exc, "outcome", str(exc))
        if "Swallowed-error check" not in outcome and tamper not in ("host", "during"):
            self.assertTrue(wt.clean(host))  # nothing imported
        return outcome, host, folder

    def finish(self, check):
        end = time.monotonic() + 20
        while (result := check.poll()) is None and time.monotonic() < end:
            time.sleep(0.02)
        return result

    def problems(self, folder):
        return json.loads((folder / "honesty-output.json").read_text())["problems"]

    SWALLOW = "try:\n    work()\nexcept ValueError:\n    pass\n"

    def test_added_swallowed_error_blocks_import(self):
        outcome, _, folder = self.collect_files({"src/new.py": "import os\n" + self.SWALLOW, "src/x.ts": "try { a() } catch (e) {}\n"})
        self.assertEqual(outcome, "honesty_review_required")
        self.assertEqual([(p["file"], p["line"]) for p in self.problems(folder)], [("src/new.py", 4), ("src/x.ts", 1)])

    def test_existing_problem_does_not_block_but_a_second_one_does(self):
        outcome, host, _ = self.collect_files({"src/old.py": "x = 1\n" + self.SWALLOW, "src/gone.py": None, "src/page.md": "text"},
                                              base={"src/old.py": self.SWALLOW, "src/gone.py": self.SWALLOW})
        self.assertIn("1 source files passed, 1 changed files not covered", outcome)
        self.assertTrue((host / "src/old.py").read_text().startswith("x = 1"))
        self.assertFalse((host / "src/gone.py").exists())

    def test_duplicate_of_existing_problem_blocks(self):
        outcome, _, _ = self.collect_files({"src/old.py": self.SWALLOW * 2}, base={"src/old.py": self.SWALLOW})
        self.assertEqual(outcome, "honesty_review_required")

    def test_import_uses_exactly_the_checked_content(self):
        def replace(folder): (folder / "workspace/src/a.txt").write_text("after the check")
        def add(folder): (folder / "workspace/src/late.py").write_text(self.SWALLOW)
        def staged(folder): (folder / "import/after/src/a.txt").write_text("after the check")
        def staged_last(folder): (folder / "import/after/src/z.txt").write_text("after the check")
        def mode(folder): (folder / "workspace/src/a.txt").chmod(0o755)
        for name, tamper in {"replace": replace, "add": add, "staged": staged, "staged last": staged_last, "mode": mode, "host": "host"}.items():
            with self.subTest(name=name):
                self.setUp()
                outcome, host, _ = self.collect_files({"src/a.txt": "good", "src/z.txt": "good"}, tamper=tamper)
                self.assertRegex(outcome, "changed after it was|Host worktree changed")
                self.assertFalse((host / "src/z.txt").exists())
                self.assertEqual(list(host.rglob(".factory-import-*")), [])

    def test_host_change_while_preparing_is_never_overwritten(self):
        real = docker.copy_exact
        for name, text in (("src/old.txt", "newer"), ("src/gone.txt", "newer"), ("src/new.txt", "someone else's")):
            with self.subTest(name=name):
                self.setUp()
                def copy(source, dest, expected):
                    real(source, dest, expected)
                    if ".factory-import-" in str(dest) and Path(source).name == "z.txt":  # last file prepared
                        host = wt.worktree_path(self.root, "F-001")
                        (host / name).write_text(text)
                with patch.object(docker, "copy_exact", copy):
                    outcome, host, folder = self.collect_files(
                        {"src/old.txt": "w", "src/gone.txt": None, "src/new.txt": "w", "src/z.txt": "w"},
                        base={"src/old.txt": "o", "src/gone.txt": "o"}, tamper="during")
                self.assertRegex(outcome, "Host worktree changed")
                self.assertEqual((host / name).read_text(), text)
                self.assertFalse((host / "src/z.txt").exists())
                self.assertFalse((folder / "import.json").exists())
                self.assertEqual(list(host.parent.glob(".factory-import-*")), [])

    def test_interruption_before_first_replacement(self):
        """Also when it arrives while the start of the import is being recorded."""
        real = launcher.atomic_json
        for reason in ("stopped", "timed_out"):
            for late in (False, True):
                with self.subTest(reason=reason, late=late):
                    self.setUp()
                    state = [] if late else [reason]
                    def write(path, value):
                        real(path, value)
                        if value.get("status") == "started":
                            state.append(reason)
                    with patch.object(docker.launcher, "atomic_json", write):
                        outcome, host, folder = self.collect_files({"src/a.txt": "w"}, interrupted=lambda: state[0] if state else None)
                    self.assertEqual((outcome, (host / "src/a.txt").read_text()), (reason, "base\n"))
                    self.assertEqual(json.loads((folder / "import.json").read_text())["status"], "cancelled")

    def test_unrecorded_cancellation_keeps_its_reason(self):
        real = launcher.atomic_json
        def write(path, value):
            if value.get("status") == "cancelled":
                raise OSError("disk")
            real(path, value)
        with patch.object(docker.launcher, "atomic_json", write):
            outcome, host, _ = self.collect_files({"src/a.txt": "w"}, interrupted=lambda: "stopped")
        self.assertEqual((outcome, (host / "src/a.txt").read_text()), ("stopped", "base\n"))

    def test_partial_or_unrecorded_import_is_never_a_plain_rejection(self):
        real_replace, real_write = os.replace, launcher.atomic_json
        # second replacement fails?, records that fail, status and done list left on disk
        for fail, broken, status, done in ((True, (), "incomplete", ["src/a.txt"]), (True, ("incomplete",), "started", []),
                                           (False, ("complete",), "incomplete", ["src/a.txt", "src/z.txt"]),
                                           (False, ("complete", "incomplete"), "started", [])):
            with self.subTest(fail=fail, broken=broken):
                self.setUp()
                calls = []
                def replace(source, dest):
                    if ".factory-import-" in str(source):
                        calls.append(dest)
                        if fail and len(calls) == 2:
                            raise OSError("disk")
                    real_replace(source, dest)
                def write(path, value):
                    if value.get("status") in broken:
                        raise OSError("disk")
                    real_write(path, value)
                with patch.object(docker.os, "replace", replace), patch.object(docker.launcher, "atomic_json", write):
                    outcome, host, folder = self.collect_files({"src/a.txt": "w", "src/z.txt": "w"}, tamper="during")
                self.assertEqual(outcome, "import_incomplete")
                self.assertEqual(json.loads((folder / "import.json").read_text()),
                                 {"status": status, "files": ["src/a.txt", "src/z.txt"], "done": done})
                self.assertEqual(((host / "src/a.txt").read_text(), (host / "src/z.txt").exists()), ("w", not fail))

    def test_check_process_ends_itself_on_time(self):
        (self.home / "a.ts").write_text("catch " * 300000)
        done = subprocess.run([sys.executable, "-B", docker.honesty.__file__, str(self.home), str(self.root), "0.5"],
                              input=b'["a.ts"]', capture_output=True, timeout=20)
        self.assertEqual((done.returncode, done.stdout), (-signal.SIGALRM, b""))

    def test_collect_without_completed_check_is_refused(self):
        self.initialize(self.task("F-001"))
        claim = self.claim()
        for check in (None, Mock(poll=Mock(return_value=None)), Mock(poll=Mock(return_value="honesty_review_required"))):
            worker = Mock(directory=self.home, claim=claim, removed=True, exit_code=0, check=check)
            with scheduler.locked(self.root) as state, self.assertRaisesRegex(wt.FactoryError, "not checked"):
                self.backend().collect(worker, self.root, state, lambda: None)

    def test_incomplete_honesty_check_is_not_a_pass(self):
        outcome, _, _ = self.collect_files({"src/bad.py": b"x = '\xff'\n"})
        self.assertEqual(outcome, "honesty_check_unavailable")
        honesty = docker.honesty
        names = ["a.py", "b.md"]
        good = {"checked": ["a.py"], "not_covered": ["b.md"], "problems": [], "truncated": False}
        problem = {"file": "a.py", "line": 1, "problem": "x"}
        self.assertEqual(honesty.validate(dict(good), names), good)
        honesty.validate({**good, "problems": [problem]}, names)
        for change in ({"checked": []}, {"checked": None}, {"checked": ["a.py", "a.py"]}, {"checked": ["a.py", "b.md"], "not_covered": []},
                       {"not_covered": []}, {"checked": [], "not_covered": ["a.py", "b.md"]}, {"problems": None}, {"problems": [1]},
                       {"problems": [{**problem, "file": "other.py"}]}, {"problems": [{**problem, "line": "1"}]}, {"truncated": 1},
                       {"truncated": True}, {"extra": 1}, {"problems": [problem] * (honesty.MAX_PROBLEMS + 1)}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                honesty.validate({**good, **change}, names)
        for report in (None, [], {}):
            with self.assertRaises(ValueError):
                honesty.validate(report, names)
        with self.assertRaises(OSError):
            honesty.load_detector(self.home / "missing.py")

    def run_check(self, files, script=None):
        folder = Path(tempfile.mkdtemp(dir=self.home))
        (folder / "after").mkdir()
        for name, text in files.items():
            (folder / "after" / name).write_text(text)
        honesty = docker.honesty
        if script is None:
            return honesty.Check(folder / "after", folder / "before", files, folder)
        (folder / "fake.py").write_text(script)
        with patch.object(honesty, "__file__", str(folder / "fake.py")):
            return honesty.Check(folder / "after", folder / "before", files, folder)

    def test_check_process_failures_and_limits(self):
        honesty = docker.honesty
        ok = json.dumps({"checked": ["a.py"], "not_covered": [], "problems": [], "truncated": False})
        for script, expected in ((f"print({ok!r})", "checked"), (f"print({ok!r}); raise SystemExit(1)", honesty.UNAVAILABLE), ("", honesty.UNAVAILABLE),
                                 ("print('{}')", honesty.UNAVAILABLE), ("print('[' * 200000)", honesty.UNAVAILABLE)):
            with self.subTest(script=script[:40]):
                self.assertEqual(self.finish(self.run_check({"a.py": "x = 1\n"}, script)), expected)
        with patch.object(honesty, "MAX_REPORT", 10):
            self.assertEqual(self.finish(self.run_check({"a.py": "x = 1\n"}, f"print({ok!r})")), honesty.UNAVAILABLE)
        with patch.object(honesty, "TIMEOUT", 0.2):
            slow = self.run_check({"a.py": "x = 1\n"}, "import time; time.sleep(30)")
            self.assertIsNone(slow.poll())
            self.assertEqual(self.finish(slow), honesty.UNAVAILABLE)
            self.assertIsNotNone(slow.process.returncode)
        with patch.object(honesty.subprocess, "Popen", side_effect=OSError()), self.assertRaises(honesty.HonestyRejected) as caught:
            self.run_check({"a.py": "x = 1\n"})
        self.assertEqual(caught.exception.outcome, honesty.UNAVAILABLE)
        many = self.run_check({"a.py": self.SWALLOW * (honesty.MAX_PROBLEMS + 5)})
        self.assertEqual(self.finish(many), honesty.REVIEW)
        self.assertEqual((len(many.report["problems"]), many.report["truncated"]), (honesty.MAX_PROBLEMS, True))
        self.assertEqual(self.finish(self.run_check({"a.py": "#" * (honesty.MAX_SOURCE + 1)})), honesty.UNAVAILABLE)
        empty = self.run_check({"a.md": "x"})
        self.assertEqual(self.finish(empty), "checked")
        self.assertIn("no source file to check", empty.note())

    def test_stop_and_deadline_win_over_running_and_finished_check(self):
        for state in (None, "checked"):
            check = Mock(poll=Mock(return_value=state))
            worker = docker.DockerWorker({"id": "F-001"}, None, self.home, Mock(), 0, None, W, {}, None)
            worker.check, worker.removed = check, True
            with patch.object(launcher, "stopped", return_value=False):
                self.assertEqual(worker.poll(self.home, time.monotonic() + 60), state)
                self.assertEqual(worker.poll(self.home, time.monotonic() - 1), "timed_out")
            with patch.object(launcher, "stopped", return_value=True):
                self.assertEqual(worker.poll(self.home, time.monotonic() + 60), "stopped")
            worker.terminate()
            check.stop.assert_called_once()

    def test_dart_and_ruby_are_really_checked(self):
        honesty = docker.honesty
        detector = honesty.load_detector()
        silent = {"a.dart": ["try { f(); } catch (e) {}", "try { f(); } on FormatException {}", "try { f(); } on A catch (e, s) { return null; }",
                             "f().catchError((e) {});", "try { f(); } catch (e) { return/*why*/null; }", "try { f(); } on/*why*/A {}", "x = r'\\'; try { f(); } catch (e) {}", "f().catchError((_) => null);", "try {\n f();\n} on io.IOException {\n  // ignore\n}"],
                  "a.ts": ["try { a() } catch (e) { /* later */ }", "try { a() } catch {\n // no idea\n}", "h = 'Bearer null'", "a('//x'); try { b() } catch (e) {}"],
                  "a.rb": ["begin\n  f\nrescue\nend", "begin\n  f\nrescue Foo => e\n  nil\nend", "x = f rescue nil", "begin; f; rescue; nil; end", "begin\n  f\nrescue Foo then nil\nend", "def a\n  f\nrescue A, B\n  # nothing\n  return nil\nend"]}
        handled = {"a.dart": ["extension Foo on Bar {}", "print('catch (e) {}');", "print(\"\"\"\ntry { } catch (e) {}\n\"\"\");", "mixin A on B {}", "try { f(); } catch (e) { rethrow; }", "try { f(); } on A { log.warning('x'); }",
                              "try { f(); } on A catch (e) { state = Failed(e); }", "f().catchError((e) { debugPrint('$e'); throw e; });"],
                   "a.ts": ["try { a() } catch (e) {\n // tell the caller\n logger.error(e)\n}", "try { a() } catch (e) { /* x */ throw e }", "// never send Bearer null", "if (t != null) h['Authorization'] = `Bearer ${t}`",
                            "try { a() } catch (e) {\n // gone\n if (e instanceof Gone) return LATER\n throw e\n}", "u = 'https://a.b/*'; try { a() } catch (e) { throw e }"],
                   "a.rb": ["begin\n  f\nrescue Foo => e\n  Rails.logger.error(e)\n  nil\nend", "begin\n  f\nrescue\n  raise Bad\nend", "# rescue nil\nx = 1", 'puts "x rescue nil"', "begin\n  f\nrescue Foo => e; raise\nend", "begin; f; rescue => e; log(e); nil; end",
                            "begin\n  f\nrescue Foo\n  render :failed\nend"]}
        for expected, group in ((1, silent), (0, handled)):
            for name, sources in group.items():
                for source in sources:
                    path = self.home / name
                    path.write_text(source + "\n")
                    with self.subTest(source=source):
                        self.assertEqual(len(honesty.findings(detector, path)), expected)
        for name, count in (("src/client.ts", 1), ("test/client.ts", 0), ("src/client.test.ts", 0), ("src/latest/client.ts", 1)):
            path = self.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("h = 'Bearer null'\n")
            self.assertEqual(len(honesty.examine(self.home, self.root, [name], detector)["problems"]), count, name)
        for name in ("main.go", "view.erb", "run.sh"):
            (self.home / name).write_text("if err != nil {}")
            self.assertEqual(honesty.examine(self.home, self.root, [name], detector)["not_covered"], [name])

    def test_launcher_reports_honesty_outcome_and_note(self):
        rejected = docker.honesty.HonestyRejected("x", "honesty_review_required")
        cases = (  # poll results, begin_check error, collect error, expected task result
            (["exited", None, None, "checked"], None, None, "submitted"),
            (["exited", "honesty_review_required"], None, None, "honesty_review_required"),
            (["exited", None, "stopped"], None, None, "stopped"),
            (["exited", "timed_out"], None, None, "timed_out"),
            (["exited"], rejected, None, "honesty_review_required"),
            (["exited"], wt.FactoryError("x"), None, "checkpoint_or_result_rejected"),
            (["exited", "checked"], None, wt.FactoryError("x"), "checkpoint_or_result_rejected"),
            (["exited", "checked"], None, "stop", "stopped"),
            (["exited", "checked"], None, "deadline", "timed_out"))
        for polls, begin_error, collect_error, expected in cases:
            with self.subTest(polls=polls, expected=expected):
                self.setUp()
                self.initialize(self.task("F-001"))
                task = scheduler.read_json(self.root / "state.json")["manifest"]["tasks"][0]
                item = {**{k: task[k] for k in ("base", "provider", "paths", "gate1_evidence")}, "resume_evidence": None, "instruction": "test"}
                plan = {"batch_seconds": 30, "worker_seconds": 20, "max_starts": 1, "max_pending_reviews": 1, "tasks": {"F-001": item}}
                folder = self.home / "launch"
                folder.mkdir()
                backend = Mock()
                def poll(*args, results=iter(polls)):
                    with scheduler.locked(self.root):  # never polled while the state lock is held
                        return next(results)
                def collect(worker, root, state, interrupted):
                    self.assertIsNone(interrupted())
                    if collect_error == "stop":  # requested while collect() was already running
                        (folder / "stop").touch()
                    elif collect_error == "deadline":
                        plan_end = patch.object(launcher.time, "monotonic", return_value=time.monotonic() + 1000)
                        with plan_end:
                            raise docker.ImportRefused("x", interrupted())
                    elif collect_error:
                        raise collect_error
                    if (reason := interrupted()) is not None:
                        raise docker.ImportRefused("x", reason)
                    (Path(worker.claim["worktree"]) / "src/a.txt").write_text("done")
                    return "coverage note"
                def start(claim, *args, **kwargs):
                    worker = Mock(claim=claim, directory=folder)
                    worker.poll.side_effect = poll
                    worker.adapter.result.return_value = {"status": "ready", "detail": "x"}
                    return worker
                backend.collect.side_effect, backend.start.side_effect, backend.begin_check.side_effect = collect, start, begin_error
                with patch("builtins.print"), patch.object(launcher, "POLL", 0.01):
                    report = launcher.supervise(self.root, plan, folder, backend=backend)
                self.assertEqual(report["tasks"]["F-001"], expected)
                self.assertEqual(backend.collect.call_count, polls[-1] == "checked")
                record = json.dumps(scheduler.read_json(self.root / "state.json"))
                self.assertEqual("coverage note" in record, expected == "submitted")
                self.assertEqual("Git hooks were not run" in record, expected == "submitted")
                self.assertIn(expected, record)

    def test_bracket_routes_and_python_caches(self):
        (self.repo / "src/[id]").mkdir()
        outcome, host, _ = self.collect_files(
            {"src/[id]/page.tsx": "export const b = 2\n", "src/a.txt": "done"}, {"src/[id]/page.tsx": "export const a = 1\n"})
        self.assertIn("Swallowed-error check", outcome)
        self.assertEqual((host / "src/[id]/page.tsx").read_text(), "export const b = 2\n")
        before = {"src/a.py": 1, "src/__pycache__/kept.pyc": 1}
        after = {"src/a.py": 2, "src/__pycache__/kept.pyc": 2, "src/__pycache__/a.cpython-312.pyc": 1,
                 "tests/__pycache__/t.pyc": 1, ".pytest_cache/v/x": 1}
        self.assertEqual(docker.changes(before, after, ["src"]), ["src/__pycache__/kept.pyc", "src/a.py"])
        with self.assertRaises(wt.FactoryError):  # other files in such a folder are still out of scope
            docker.changes({}, {"tests/__pycache__/run.sh": 1}, ["src"])

    def test_environment_failure_is_not_called_a_login_problem(self):
        backend = Mock()
        backend.check_egress.side_effect = wt.FactoryError("proxy is not running")
        adapter = docker.DockerAdapter(backend, "codex")
        self.assertFalse(adapter.authenticate(self.home, 1))
        self.assertIn("proxy is not running", adapter.reason)

    def test_image_files_are_readable_by_the_worker(self):
        text = (Path(docker.__file__).parents[1] / "docker/factory/Dockerfile").read_text()
        self.assertLess(text.index("COPY scripts/"), text.index("RUN chmod 0644 /opt/factory/*.py"))
        self.assertLess(text.index("RUN chmod 0644"), text.index("USER ${WORKER_UID}"))

    def test_commented_python_and_catch_callbacks(self):
        honesty = docker.honesty
        detector = honesty.load_detector()
        cases = {"a.py": ((1, "try:\n    f()\nexcept ValueError:\n    pass  # ignore"), (1, "try:\n    f()\nexcept (\n    A,  # one\n    B,\n):\n    pass"),
                          (1, "try:\n    f()\nexcept A:\n    # log later\n    return None  # raise?"), (1, "print 'old'\ntry:\n    f()\nexcept A:\n    pass # x"),
                          (0, "try:\n    f()\nexcept (A,\n        B):\n    raise  # again"), (0, "x = \"\"\"\nexcept A:\n\"\"\"\ny = 'a # b'")),
                 "a.ts": ((0, "p.catch(report);\nconst noop = () => {};"), (0, "p.catch(() => fallback());\nclass A {}"), (0, "p.catch((e) => { report(e); throw e; })"),
                          (1, "p.catch(() => {})"), (1, "p.catch(async (e: Error): Promise<void> => {\n})"), (1, "p.catch(function (e) { return null; })"),
                          (1, "p.catch(e => {})"), (1, "p.catch(({ message }) => {})"), (1, "p.catch(report);\ntry { a() } catch (e) {}")),
                 "a.cs": ((1, "try { F(); } catch (E e) when (e.Code == 1) { }"), (1, "try { F(); } catch (E e) when (Ok(e.Base())) { }"), (1, "try { F(); } catch (E e) when (A(B(C(D(G(H(e))))))) { }"), (0, "try { F(); } catch (E e) when (Ok(e)) { throw; }")),
                 "a.kt": ((1, "flow.catch { }"), (0, "flow.catch { log(it) }"), (1, "try { f() } catch (e: A) {}")), "a.java": ((1, "try { f(); } catch (A | B e) {}"),), "a.php": ((1, "$p->catch(function ($e) use ($x) {});"), (1, "$p->catch(static function () {});"), (0, "$p->catch($handler);\nclass A {}"), (1, "try { f(); } catch (\\E $e) {}"))}
        for name, group in cases.items():
            for expected, source in group:
                path = self.home / name
                path.write_text(source + "\n")
                with self.subTest(source=source):
                    self.assertEqual(len(honesty.findings(detector, path)), expected)
        path = self.home / "a.ts"
        path.write_text("p.catch(\n  report);\n\ntry { a() } catch (e) {}\n")
        self.assertEqual(honesty.findings(detector, path)[0][0], 4)


if __name__ == "__main__":
    unittest.main()
