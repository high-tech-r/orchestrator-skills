"""Trusted image entrypoint: verify subscription login inside container, exec CLI."""
import os
from pathlib import Path
import re
import sys

from factory_launcher import Adapter


def proxy_env(value):
    """Explicitly restore only the coordinator's proxy; subscription_env drops it."""
    if not re.fullmatch(r"http://[a-z0-9-]+:[0-9]{1,5}", value or ""):
        return None
    env = {name: value for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy")}
    env.update(NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
    return env


# Model-issued commands: write only the snapshot, no network, no access to the
# login volume. Docker alone would leave the volume readable to them.
CODEX_PROFILE = ["-c", 'permissions.factory={extends=":workspace",filesystem={"/home/factory"="deny"},'
                       'network={enabled=false}}',
                 "-c", 'default_permissions="factory"',
                 # ChatGPT connectors (mail, drive, ...) are not part of an approved task.
                 "--disable", "apps"]


def isolate_codex(command):
    """Replace the generic workspace-write sandbox by the stricter container profile."""
    command = list(command)
    for pair in (["--sandbox", "workspace-write"], ["-c", "sandbox_workspace_write.network_access=false"]):
        index = next(i for i in range(len(command) - 1) if command[i:i + 2] == pair)
        del command[index:index + 2]
    # Isolated snapshot intentionally contains no host Git metadata.
    return command[:-1] + CODEX_PROFILE + ["--skip-git-repo-check", command[-1]]


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("claude", "codex"):
        return 64
    provider = sys.argv[1]
    adapter = Adapter(provider)
    adapter.env["DISABLE_UPDATES"] = "1"
    proxy = proxy_env(os.environ.get("FACTORY_EGRESS_PROXY"))
    if proxy is None:
        print("Approved egress proxy not configured for worker container.", file=sys.stderr)
        return 78
    adapter.env.update(proxy)
    if not adapter.authenticate(Path("/workspace"), 15):
        print("Subscription login not confirmed inside worker container.", file=sys.stderr)
        return 78
    command = adapter.command(Path("/exchange"))
    if provider == "codex":
        command = isolate_codex(command)
    os.execve(command[0], command, adapter.env)


if __name__ == "__main__":
    sys.exit(main())
