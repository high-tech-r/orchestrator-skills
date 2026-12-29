"""Trusted image entrypoint: verify subscription login inside container, exec CLI."""
import os
from pathlib import Path
import sys

from factory_launcher import Adapter


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("claude", "codex"):
        return 64
    provider = sys.argv[1]
    adapter = Adapter(provider)
    adapter.env["DISABLE_UPDATES"] = "1"
    if not adapter.authenticate(Path("/workspace"), 15):
        print("Subscription login not confirmed inside worker container.", file=sys.stderr)
        return 78
    command = adapter.command(Path("/exchange"))
    if provider == "codex":
        # Isolated snapshot intentionally contains no host Git metadata.
        command.insert(-1, "--skip-git-repo-check")
    os.execve(command[0], command, adapter.env)


if __name__ == "__main__":
    sys.exit(main())
