"""Shared trusted Factory runtime: private state, atomic receipts and scoped Git diffs.

No agent/provider or release dependency; keep compatibility exports in old CLIs.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import stat
import tempfile
import threading
from typing import Any

import factory_worktree as wt
from factory_worktree import FactoryError

MAX_STATE_BYTES = 2 * 1024 * 1024


@contextmanager
def stop_signals(*numbers):
    """Note these signals instead of ending at once, so that child processes are stopped first."""
    received = []
    previous = {}
    if threading.current_thread() is threading.main_thread():
        for number in numbers:
            if signal.getsignal(number) != signal.SIG_IGN:  # keep nohup working
                previous[number] = signal.signal(number, lambda n, _: received.append(n))
    try:
        yield received
    finally:
        for number, handler in previous.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def nonempty(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise FactoryError("Evidence/reason must be nonempty and at most 1000 characters.")
    return value


def read_json(path: Path, limit: int = MAX_STATE_BYTES) -> Any:
    if path.is_symlink() or not path.is_file():
        raise FactoryError("Expected a real regular file.")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise FactoryError("JSON file too large.")
    try:
        return json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise FactoryError("Invalid JSON.") from exc


def write_state(root: Path, state: dict) -> None:
    payload = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    if len(payload) > MAX_STATE_BYTES:
        raise FactoryError("State size limit reached; archive and start a new batch.")
    target = root / "state.json"
    if target.is_symlink():
        raise FactoryError("State file is a symlink.")
    with tempfile.NamedTemporaryFile(dir=root, prefix=".state-", delete=False) as file:
        name = Path(file.name)
        try:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
            os.replace(name, target)
        finally:
            if name.exists():
                name.unlink()
    fd = os.open(root, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_root(root: Path) -> None:
    wt.canonical_dir(root)
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise FactoryError("Factory root must be private (owner, mode 0700).")


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".receipt-", delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


@contextmanager
def launcher_lock(root):
    private_root(root)
    fd = os.open(root / "launcher.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FactoryError("Another launcher owns this factory.") from exc
        yield


def scoped_dirty(path, scopes):
    # No staging by agents. Detect tracked modifications/deletions and untracked
    # regular files. Never follow a symlink or stage an ignored file.
    if wt.git(path, "diff", "--cached", "--name-only", "-z") != b"":
        raise FactoryError("Worker changed Git index; manual inspection required.")
    raw = wt.git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames")
    names = []
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        if entry[:3] not in (b" M ", b" D ", b"?? "):
            raise FactoryError("Unsupported worktree change; inspect manually.")
        try:
            name = wt.tracked_path(entry[3:].decode("utf-8"))
        except UnicodeError as exc:
            raise FactoryError("Invalid changed filename.") from exc
        if wt.protected(name) or not any(wt.within(name, scope) for scope in scopes):
            raise FactoryError("Worker changed a path outside the approved scope.")
        target = path / name
        if target.resolve() != target:
            raise FactoryError("Symlink in changed path.")
        if target.exists() and not stat.S_ISREG(target.lstat().st_mode):
            raise FactoryError("Only regular file changes may be checkpointed.")
        # Existing tracked symlinks/submodules must not be deleted/modified either.
        if entry[:3] != b"?? ":
            mode = wt.git(path, "--literal-pathspecs", "ls-files", "--stage", "--", name).split(b" ", 1)[0]
            if mode not in (b"100644", b"100755"):
                raise FactoryError("Unsupported tracked file mode.")
        names.append(name)
    return names


