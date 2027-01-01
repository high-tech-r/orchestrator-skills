"""Fixed Git operations for the opt-in Factory coordinator (WSL2/Linux).

A worktree is a checkout, NOT an OS security boundary. Only trusted repositories
and operator-approved roots should be supplied. No push, merge, reset or delete.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
import subprocess

FEATURE = re.compile(r"F-[0-9]{3,8}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
PROTECTED_ROOTS = (".git", ".claude", ".codex", ".orchestrator", ".github",
                   "docs/backlog.html", "scripts/backlog.py")
PROTECTED_NAMES = {".agents", ".mcp.json", "agents.md", "claude.md", ".git", ".gitmodules", ".gitattributes",
                   ".gitignore", ".pre-commit-config.yaml", ".zshrc", ".bashrc"}


NO_HOOKS = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


class FactoryError(RuntimeError):
    """Expected refusal or failed Git operation; do not turn it into success."""


def feature_id(value: object) -> str:
    if not isinstance(value, str) or not FEATURE.fullmatch(value):
        raise FactoryError("Feature id must match F- followed by 3–8 digits.")
    return value


def commit_id(value: object) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise FactoryError("Expected a full lowercase commit SHA.")
    return value


def path_scope(value: object) -> str:
    if (not isinstance(value, str) or not value or len(value) > 240
            or any(ord(c) < 32 or ord(c) == 127 or c in "\\:*?[]" for c in value)
            or value.startswith(("/", "-"))):
        raise FactoryError("Invalid repository-relative path scope.")
    parts = value.split("/")
    if any(p in ("", ".", "..") or p.startswith("-") for p in parts):
        raise FactoryError("Invalid repository-relative path scope.")
    if str(PurePosixPath(value)) != value:
        raise FactoryError("Path scope must be canonical.")
    return value


def tracked_path(value: object) -> str:
    """A real file name, for example `app/[id]/page.tsx`. Approved scopes stay strict.

    Such a name must never be passed to Git as a pattern: use --literal-pathspecs.
    """
    if not isinstance(value, str) or len(value) > 1000:
        raise FactoryError("Invalid repository-relative file name.")
    parts = value.split("/")
    for part in parts:
        path_scope(part.replace("[", "_").replace("]", "_"))
    return value


def within(path: str, scope: str) -> bool:
    # Git paths are case-sensitive; overlap detection separately folds case for WSL.
    return path == scope or path.startswith(scope + "/")


def overlaps(a: str, b: str) -> bool:
    return within(a.casefold(), b.casefold()) or within(b.casefold(), a.casefold())


def protected(path: str) -> bool:
    lowered = path.casefold()
    if any(within(lowered, scope) for scope in PROTECTED_ROOTS):
        return True
    parts = lowered.split("/")
    return any(part in PROTECTED_NAMES or part.startswith(".env") or
               part in {".ssh", ".aws", ".gnupg", ".git", ".claude", ".codex", ".orchestrator"} or
               part.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"))
               for part in parts)


def canonical_dir(value: str | Path, *, require_exists: bool = True) -> Path:
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise FactoryError("Directory must be an absolute canonical path, without symlinks.")
    if require_exists and not path.is_dir():
        raise FactoryError("Directory does not exist.")
    return path


def git(repo: Path, *args: str, allow_one: bool = False, agent: bool = False,
        hooks: bool = False) -> bytes | int:
    # Do not inherit GIT_DIR/GIT_WORK_TREE/GIT_CONFIG_* overrides. Existing trusted
    # repository/user config and policy remain active. Project hooks run only where a
    # caller asks for them: any other command, even `add` or `status`, could otherwise
    # execute files that an isolated worker has just written.
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "HOME", "USER", "LOGNAME", "XDG_CONFIG_HOME", "LANG", "LC_ALL",
    }}
    env["GIT_TERMINAL_PROMPT"] = "0"
    # Only for calls that contact the remote or sign, and never where project hooks run.
    if agent and "SSH_AUTH_SOCK" in os.environ:
        env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
    try:
        completed = subprocess.run(["git", "-C", str(repo), *([] if hooks else NO_HOOKS), *args],
                                   env=env, capture_output=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FactoryError("Git unavailable or timed out.") from exc
    if allow_one and completed.returncode in (0, 1):
        return completed.returncode
    if completed.returncode:
        # Avoid echoing potentially sensitive Git diagnostics into shared receipts.
        raise FactoryError(f"Git {args[0]} failed (exit {completed.returncode}).")
    return completed.stdout


def git_text(repo: Path, *args: str, agent: bool = False) -> str:
    output = git(repo, *args, agent=agent)
    assert isinstance(output, bytes)
    try:
        return output.decode("utf-8").strip()
    except UnicodeError as exc:
        raise FactoryError("Git output is not UTF-8.") from exc


def verify_repo(repo: Path, root: Path) -> None:
    canonical_dir(repo)
    canonical_dir(root, require_exists=False)
    if Path(git_text(repo, "rev-parse", "--show-toplevel")) != repo:
        raise FactoryError("Repository path must be its checkout root.")
    common = Path(git_text(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    if root == repo or root.is_relative_to(repo) or repo.is_relative_to(root):
        raise FactoryError("Factory root must be disjoint from the source checkout.")
    if root == common or root.is_relative_to(common) or common.is_relative_to(root):
        raise FactoryError("Factory root must be disjoint from Git metadata.")


def clean(repo: Path) -> bool:
    return git(repo, "status", "--porcelain=v1", "--untracked-files=all") == b""


def verify_commit(repo: Path, sha: str) -> None:
    commit_id(sha)
    if git_text(repo, "cat-file", "-t", sha) != "commit":
        raise FactoryError("Base must be an existing commit object, not a tag or branch.")


def ancestor(repo: Path, old: str, new: str) -> bool:
    commit_id(old)
    commit_id(new)
    return git(repo, "merge-base", "--is-ancestor", old, new, allow_one=True) == 0


def branch_name(task_id: str) -> str:
    return "factory/" + feature_id(task_id)


def worktree_path(root: Path, task_id: str) -> Path:
    return root / "worktrees" / feature_id(task_id)


def leftovers(repo: Path, root: Path, task_id: str) -> list[str]:
    """What an earlier provisioning attempt left behind, for the operator to inspect."""
    path = worktree_path(root, task_id)
    found = ["worktree " + str(path)] if path.exists() or path.is_symlink() else []
    if git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch_name(task_id), allow_one=True) == 0:
        found.append("branch " + branch_name(task_id))
    return found


def provision(repo: Path, root: Path, task_id: str, base: str) -> Path:
    verify_repo(repo, root)
    verify_commit(repo, base)
    if not clean(repo):
        raise FactoryError("Coordinator checkout is dirty; no worktree created.")
    path = worktree_path(root, task_id)
    canonical_dir(path.parent)
    if path.exists() or path.is_symlink():
        raise FactoryError("Worktree path already exists; refusing to adopt it.")
    branch = branch_name(task_id)
    if git(repo, "show-ref", "--verify", "--quiet", "refs/heads/" + branch,
           allow_one=True) == 0:
        raise FactoryError("Feature branch already exists; refusing to reuse it.")
    git(repo, "worktree", "add", "-b", branch, str(path), base, hooks=True)
    if verify_checkout(repo, root, task_id, base) != base:
        raise FactoryError("New worktree did not start at the approved base.")
    if not clean(path):
        raise FactoryError("New worktree is not clean.")
    return path


def verify_checkout(repo: Path, root: Path, task_id: str, base: str) -> str:
    path = canonical_dir(worktree_path(root, task_id))
    if Path(git_text(path, "rev-parse", "--show-toplevel")) != path:
        raise FactoryError("Worktree does not match designated path.")
    common = git_text(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if git_text(path, "rev-parse", "--path-format=absolute", "--git-common-dir") != common:
        raise FactoryError("Worktree is not attached to the approved repository.")
    if git_text(path, "symbolic-ref", "--short", "HEAD") != branch_name(task_id):
        raise FactoryError("Worktree not on its designated feature branch.")
    head = commit_id(git_text(path, "rev-parse", "HEAD"))
    if not ancestor(path, base, head):
        raise FactoryError("Worktree HEAD does not descend from approved base.")
    return head


def verify_changes(repo: Path, root: Path, task_id: str, base: str,
                   scopes: list[str]) -> tuple[str, list[str]]:
    head = verify_checkout(repo, root, task_id, base)
    path = worktree_path(root, task_id)
    if not clean(path):
        raise FactoryError("Worktree has uncommitted changes; checkpoint first.")
    # --no-renames means both paths of a rename are checked. Raw modes forbid new
    # or modified symlink/submodule entries. This validates committed diff only.
    raw = git(path, "diff", "--raw", "--no-renames", "-z", base, head, "--")
    assert isinstance(raw, bytes)
    records = raw.split(b"\0")
    if records[-1] != b"":
        raise FactoryError("Malformed Git diff.")
    records.pop()
    if len(records) % 2:
        raise FactoryError("Malformed Git diff.")
    changed = []
    for i in range(0, len(records), 2):
        try:
            meta = records[i].decode("ascii").split()
            name = tracked_path(records[i + 1].decode("utf-8"))
        except UnicodeError as exc:
            raise FactoryError("Unsupported filename in diff.") from exc
        if len(meta) != 5 or not meta[0].startswith(":"):
            raise FactoryError("Malformed Git diff metadata.")
        if meta[0][1:] in ("120000", "160000") or meta[1] in ("120000", "160000"):
            raise FactoryError("Symlink or submodule changes require a separate workflow.")
        if protected(name) or not any(within(name, scope) for scope in scopes):
            raise FactoryError(f"Changed path outside approved scope: {name}")
        changed.append(name)
    if not changed:
        raise FactoryError("Feature has no committed changes; cannot submit as completed.")
    return head, changed
