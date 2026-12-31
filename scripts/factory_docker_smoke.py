"""Account-free Docker/WSL smoke test. Never uses provider network or credentials."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import tempfile

from factory_docker import DockerCLI, IMAGE_ID, mount
from factory_worktree import FactoryError

PROBE = """
import os, pathlib
# A non-root UID may lack write access even on a writable mount.
for path in ("/", "/workspace/AGENTS.md"):
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise RuntimeError("Expected read-only mount: " + path)
assert os.getuid() != 0
assert not pathlib.Path('/var/run/docker.sock').exists()
assert not pathlib.Path('/workspace/.git').exists()
assert pathlib.Path('/workspace/AGENTS.md').read_text() == 'policy'
try:
    pathlib.Path('/workspace/AGENTS.md').write_text('tamper')
except OSError:
    pass
else:
    raise RuntimeError('policy was writable')
try:
    pathlib.Path('/opt/factory/probe').write_text('tamper')
except OSError:
    pass
else:
    raise RuntimeError('root filesystem was writable')
assert set(os.listdir('/sys/class/net')) == {'lo'}
pathlib.Path('/workspace/probe.txt').write_text('ok')
print('container probe passed')
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    args = p.parse_args()
    try:
        if not IMAGE_ID.fullmatch(args.image) or not os.getuid() or not os.getgid():
            raise FactoryError("Use immutable image ID and non-root WSL user.")
        cli = DockerCLI()
        image = cli.inspect("image", args.image)
        if image.get("Id") != args.image or image.get("Config", {}).get("Volumes"):
            raise FactoryError("Unexpected image or implicit volume.")
        # Temp directory on WSL Linux filesystem, no auth volume, no network.
        folder = Path(tempfile.mkdtemp(prefix="factory-docker-smoke-")).resolve()
        (folder / "AGENTS.md").write_text("policy")
        name = "factory-smoke-" + secrets.token_hex(10)
        command = ["run", "--rm", "--name", name, "--pull", "never", "--network", "none",
                   "--init", "--read-only", "--user", f"{os.getuid()}:{os.getgid()}",
                   "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                   "--pids-limit", "64", "--memory", "256m", "--memory-swap", "256m",
                   "--cpus", "1", "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m",
                   "--workdir", "/workspace", "--entrypoint", "/usr/bin/python3"]
        command += mount("bind", folder, "/workspace")
        command += mount("bind", folder / "AGENTS.md", "/workspace/AGENTS.md", True)
        try:
            output = cli.call(*command, args.image, "-I", "-c", PROBE, timeout=45)
            if output != "container probe passed" or (folder / "probe.txt").read_text() != "ok":
                raise FactoryError("Probe result did not match expected filesystem changes.")
        except (FactoryError, OSError) as exc:
            # Timeout of attached Docker client may leave container active.
            # Print exact random name for operator reconciliation, no blind kill.
            raise FactoryError("Smoke failed; inspect container name " + name + "; scratch " + str(folder)) from exc
        shutil.rmtree(folder)
        print(json.dumps({"status": "passed", "scope": "Docker filesystem/network isolation smoke; no CLI login/model call"}))
        return 0
    except (FactoryError, OSError, ValueError) as exc:
        print(json.dumps({"status": "failed", "detail": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
