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
