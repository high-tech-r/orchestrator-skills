"""Trusted image entrypoint: verify subscription login inside container, exec CLI."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile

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


# Claude Code's own Bash sandbox plus fixed permissions. Arrays from project settings
# merge into these, so only restricting project keys are accepted (see below).
CLAUDE_SETTINGS = {
    "sandbox": {
        "enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
        "autoAllowBashIfSandboxed": True,
        "enableWeakerNestedSandbox": True,  # a container cannot mount a fresh /proc
        "filesystem": {"denyRead": ["/home/factory", "/exchange", "/tmp/cc-socks"], "denyWrite": ["/home/factory", "/exchange"]},
        # The Unix-socket filter needs namespaces our seccomp profile refuses. No
        # service socket exists in the container; network stays unshared.
        "network": {"allowedDomains": [], "strictAllowlist": True, "allowAllUnixSockets": True}},
    "permissions": {
        "defaultMode": "dontAsk",
        "allow": ["Read(//workspace/**)", "Edit(//workspace/**)"],
        "deny": ["Read(//home/factory/**)", "Edit(//home/factory/**)", "Read(//exchange/**)", "Edit(//exchange/**)",
                 "Read(//proc/**)", "WebFetch", "WebSearch"],
        "blockReadsOutsideWorkingDirectories": True, "blockWritesOutsideWorkingDirectories": True},
    "disableAllHooks": True,  # hooks run outside the sandbox, next to the login
    "disableClaudeAiConnectors": True}
CLAUDE_TOOLS = "Bash,Edit,Read,Write"  # each one is exercised by the probe
CLAUDE_ENV = {"ENABLE_CLAUDEAI_MCP_SERVERS": "false", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def isolate_claude(command):
    return [*command, "--settings", json.dumps(CLAUDE_SETTINGS), "--setting-sources", "project",
            "--strict-mcp-config", "--tools", CLAUDE_TOOLS]


def project_settings_allowed(workspace):
    """Accept only keys that restrict; anything else, known or not, needs review first.

    Hooks cannot run here, so a project that relies on any hook is refused: a
    missing preventive check must stop the worker, not pass silently.
    """
    path = workspace / ".claude" / "settings.json"
    if not path.exists() and not path.is_symlink():
        return True
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(value, dict) or set(value) - {"$schema", "permissions", "hooks"}:
        return False
    if value.get("hooks", {}) != {}:
        return False
    rules = value.get("permissions", {})
    return (isinstance(rules, dict) and not set(rules) - {"deny", "ask"}
            and all(isinstance(v, list) and all(isinstance(r, str) for r in v) for v in rules.values()))


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("claude", "codex"):
        return 64
    provider = sys.argv[1]
    adapter = Adapter(provider)
    adapter.env["DISABLE_UPDATES"] = "1"
    adapter.env["PYTHONDONTWRITEBYTECODE"] = "1"  # subscription_env drops the image setting
    proxy = proxy_env(os.environ.get("FACTORY_EGRESS_PROXY"))
    if proxy is None:
        print("Approved egress proxy not configured for worker container.", file=sys.stderr)
        return 78
    adapter.env.update(proxy)
    # Before any provider CLI runs, and never start one inside an unchecked project.
    if provider == "claude":
        if not project_settings_allowed(Path("/workspace")):
            print("Project Claude settings are invalid, carry hooks or do more than restrict; not started.", file=sys.stderr)
            return 78
        adapter.env.update(CLAUDE_ENV)
    neutral = Path(tempfile.mkdtemp(prefix="auth-", dir="/tmp"))
    if not adapter.authenticate(neutral, 15):
        print("Subscription login not confirmed inside worker container.", file=sys.stderr)
        return 78
    command = adapter.command(Path("/exchange"))
    if provider == "codex":
        command = isolate_codex(command)
    else:
        command = isolate_claude(command)
    os.execve(command[0], command, adapter.env)


if __name__ == "__main__":
    sys.exit(main())
