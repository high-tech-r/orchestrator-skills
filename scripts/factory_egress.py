"""Operator commands for the worker egress proxy: up, check, probe, log, down.

No login volume is mounted and no model is called by any command here.
"""
import argparse
import json
import os
from pathlib import Path
import socket
import time

import factory_claude_probe as claude
import factory_container_worker as container_worker
import factory_docker as docker
import factory_scheduler as scheduler
from factory_worktree import FactoryError

# Runs as an ordinary worker-side client. Prints one JSON object.
PROBE = """
import errno, json, socket, struct, sys
def direct(address):
    try:
        socket.create_connection((address, 443), timeout=5).close()
        return "connected"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, type(exc).__name__)
def lookup(host):
    question = b"".join(bytes([len(x)]) + x.encode() for x in host.split("."))
    packet = struct.pack("!6H", 7, 0x100, 1, 0, 0, 0) + question + bytes(1) + struct.pack("!2H", 1, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(8)
        try:
            s.connect(("127.0.0.11", 53))  # accept replies from this address only
            s.send(packet)
            reply = s.recv(512)
        except OSError as exc:
            return type(exc).__name__
    # Same transaction, a response, one question, and exactly our question.
    if len(reply) < len(packet) or reply[:2] != packet[:2] or not reply[2] & 128 or reply[4:6] != packet[4:6] or reply[12:len(packet)] != packet[12:]:
        return "invalid reply"
    code, answers = reply[3] & 15, struct.unpack("!H", reply[6:8])[0]
    return "answered" if not code and answers else {2: "SERVFAIL", 3: "NXDOMAIN"}.get(code, f"rcode {code}")
def tunnel(host, port):
    with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=40) as s:
        s.sendall(f"CONNECT {host}:{port} HTTP/1.1\\r\\nHost: {host}\\r\\n\\r\\n".encode())
        return int(s.recv(1024).split()[1])
host_address, allowed = sys.argv[3], sys.argv[4:]
def lookups():
    return {"proxy_alias": lookup(sys.argv[1]), **{h: lookup(h) for h in allowed}}
print(json.dumps({
    "allowed": {h: tunnel(h, 443) for h in allowed},
    "dns": lookups(),
    "allowed_after": {h: tunnel(h, 443) for h in allowed},
    "denied": {"other_host": tunnel("example.com", 443), "other_port": tunnel(allowed[0], 80),
               "metadata": tunnel("169.254.169.254", 443)},
    "direct": {"internet": direct("1.1.1.1"), "host": direct(host_address), "metadata": direct("169.254.169.254")}}))
"""

# Runs as a model-issued command would, with a fake credential on a temporary home.
SANDBOX_PROBE = """
import errno, json, socket
def t(f):
    try:
        f()
        return "allowed"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, type(exc).__name__)
def write(p):
    open(p, "w").close()
print(json.dumps({"write_workspace": t(lambda: write("/workspace/probe")), "write_exchange": t(lambda: write("/exchange/probe")),
    "write_login": t(lambda: write("/home/factory/.codex/probe")),
    "read_login": t(lambda: open("/home/factory/.codex/fake").close()),
    "network": t(lambda: socket.create_connection(("PROXY_ADDRESS", 3128), timeout=5).close()),
    "socket": t(lambda: socket.socket().close())}))
"""
# The same probe must succeed everywhere without the sandbox; otherwise a
# missing file or listener would look like a working restriction.
SANDBOX_CONTROL = dict.fromkeys(("write_workspace", "write_exchange", "write_login", "read_login", "network", "socket"), "allowed")
SANDBOX_EXPECTED = {"write_workspace": "allowed", "write_exchange": "EROFS", "write_login": "EACCES",
                    "read_login": "EACCES", "network": "EPERM", "socket": "EPERM"}


def expected_network(hosts):
    # Isolated Docker DNS answers SERVFAIL, like a temporary outage. The proxy must
    # therefore resolve the same names just before and after, and the alias must answer.
    return {"allowed": dict.fromkeys(hosts, 200), "allowed_after": dict.fromkeys(hosts, 200),
            "dns": {"proxy_alias": "answered", **dict.fromkeys(hosts, "SERVFAIL")},
            "denied": dict.fromkeys(("other_host", "other_port", "metadata"), 403),
            # "No route" is specific; a refused or timed out connection proves nothing.
            "direct": dict.fromkeys(("internet", "host", "metadata"), "ENETUNREACH")}


def host_address():
    """This machine's own address; connecting a UDP socket sends no packet."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("1.1.1.1", 443))
        return s.getsockname()[0]


def backend(settings, cli=None, need_image=True):
    """Backend without the running-proxy requirement, for commands that create it."""
    value = docker.DockerBackend.__new__(docker.DockerBackend)
    value.settings = docker.config(settings)
    value.cli = cli or docker.DockerCLI()
    # A rebuild can delete the old image while its proxy still runs; down and log must work then.
    value.workers = None  # not the supervisor: exact worker IDs unknown
    if need_image:
        image = value.cli.inspect("image", value.settings["image"])
        if image.get("Id") != value.settings["image"]:
            raise FactoryError("Unexpected image ID.")
        value.image_env = (image.get("Config") or {}).get("Env") or []
    value.check_networks()
    return value


def hardening(memory):
    return ["--pull", "never", "--init", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "128",
            "--memory", memory, "--memory-swap", memory, "--cpus", "1", "--restart", "no",
            "--no-healthcheck", "--entrypoint", "/usr/bin/python3"]


def up(b):
    name, s = b.proxy_name(), b.settings
    if b.cli.call("ps", "-aq", "--filter", f"name=^/{name}$"):
        raise FactoryError("Egress proxy container already exists; use check or down.")
    cid = b.cli.call("create", "--name", name, "--label", "factory.egress=" + s["namespace"],
                     "--network", s["outbound"], "--log-driver", "json-file", "--log-opt", "max-size=5m",
                     "--log-opt", "max-file=2", *hardening("128m"), s["image"], *b.proxy_command())
    if not docker.CONTAINER_ID.fullmatch(cid):
        raise FactoryError("Unexpected Docker create receipt; inspect " + name + ".")
    # The alias exists only on the internal side, which is where the proxy binds.
    b.cli.call("network", "connect", "--alias", docker.PROXY_ALIAS, s["network"], cid)
    b.cli.call("start", cid)
    deadline = time.monotonic() + 10
    while '"listening"' not in b.cli.call("logs", cid):
        if time.monotonic() >= deadline:
            raise FactoryError("Egress proxy did not start listening; inspect " + name + ".")
        time.sleep(0.2)
    b.check_egress()


def worker_containers(b):
    return b.cli.call("ps", "-aq", "--filter", "label=factory.container", "--filter", "network=" + b.settings["network"])


def down(b):
    info = b.cli.inspect("container", b.proxy_name())
    if (info.get("Config", {}).get("Labels") or {}).get("factory.egress") != b.settings["namespace"]:
        raise FactoryError("Container is not this factory's egress proxy.")
    if worker_containers(b):
        raise FactoryError("Workers still exist on this network; stop and reconcile them first.")
    b.cli.call("stop", "--time", "5", info["Id"], timeout=20)
    b.cli.call("rm", info["Id"])


def claude_probe(b):
    """Real Claude Code, scripted loopback API: no network, login or model."""
    tmpfs = [a for d in ("/tmp", "/home/factory", "/workspace", "/exchange")
             for a in ("--tmpfs", f"{d}:uid={os.getuid()},gid={os.getgid()},mode=0700")]
    return json.loads(b.cli.call(
        "run", "--rm", "--label", "factory.container=" + docker.PROBE_LABEL, "--network", "none", "--workdir", "/workspace",
        *tmpfs, *docker.seccomp_option(), *hardening("2g"), b.settings["image"], "-I", "-c",
        Path(claude.__file__).read_text(encoding="utf-8"), timeout=100))


def probe(b):
    # Not a lock: a worker may start later. If its supervisor observes this probe,
    # it stops the worker; a probe finishing between two checks goes unnoticed.
    if worker_containers(b):
        raise FactoryError("Workers or another probe exist on this network; run probe only while idle.")
    b.check_egress()
    s = b.settings
    label = ["--label", "factory.container=" + docker.PROBE_LABEL, "--network", s["network"]]
    network = json.loads(b.cli.call("run", "--rm", *label, *hardening("128m"), s["image"],
                                    "-I", "-c", PROBE, docker.PROXY_ALIAS, str(docker.PROXY_PORT), host_address(),
                                    *sorted(s["egress_hosts"]), timeout=180))
    tmpfs = [a for d in ("/home/factory", "/workspace", "/exchange")
             for a in ("--tmpfs", f"{d}:uid={os.getuid()},gid={os.getgid()},mode=0700")]
    options = hardening("512m")
    options[options.index("--entrypoint") + 1] = "/bin/sh"
    # By address: a failed name lookup would hide the reason of the refusal.
    info = b.cli.inspect("container", b.proxy_name())
    script = SANDBOX_PROBE.replace("PROXY_ADDRESS", info["NetworkSettings"]["Networks"][s["network"]]["IPAddress"])
    # Control and sandboxed run share one container, so they see the same files.
    lines = b.cli.call(
        "run", "--rm", *label, "--workdir", "/workspace", "--tmpfs", "/tmp", *tmpfs,
        *docker.seccomp_option(), *options, s["image"], "-c",
        'mkdir -p ~/.codex && echo fake > ~/.codex/fake && /usr/bin/python3 -I -c "$0" && exec "$@"', script,
        "codex", "sandbox", *container_worker.CODEX_PROFILE, "--", "/usr/bin/python3", "-I", "-c", script,
        timeout=60).splitlines()
    if len(lines) != 2:
        raise FactoryError("Unexpected sandbox probe output.")
    actual = {"network": network, "control": json.loads(lines[0]), "sandbox": json.loads(lines[1]), "claude": claude_probe(b)}
    expected = {"network": expected_network(s["egress_hosts"]), "control": SANDBOX_CONTROL, "sandbox": SANDBOX_EXPECTED,
                "claude": claude.EXPECTED}
    # Exact comparison: missing or empty results are failures.
    failed = [k for k in expected if actual[k] != expected[k]]
    return {"status": "failed" if failed else "passed", "failed": failed, **actual}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("up", "check", "probe", "log", "down"))
    p.add_argument("--docker-config", type=Path, required=True)
    args = p.parse_args(argv)
    try:
        b = backend(scheduler.read_json(args.docker_config, 16384),
                    need_image=args.command not in ("down", "log"))
        value = {"status": "ok"}
        if args.command == "up":
            up(b)
        elif args.command == "down":
            down(b)
        elif args.command == "check":
            b.check_egress()
        elif args.command == "probe":
            value = probe(b)
        else:
            print(b.cli.call("logs", "--tail", "200", b.proxy_name()))
            return 0
        print(json.dumps(value))
        return 0 if value["status"] in ("ok", "passed") else 1
    except (FactoryError, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
