"""Cross-process safe file locking and atomic JSON/text persistence."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.RLock] = {}
_THREAD_STATE = threading.local()


def _lock_path_for(target: Path) -> Path:
    resolved = Path(target).resolve()
    return resolved.parent / f".{resolved.name}.lock"


def _get_thread_lock(lock_path: Path) -> threading.RLock:
    with _GUARD:
        lock = _THREAD_LOCKS.get(lock_path)
        if lock is None:
            lock = threading.RLock()
            _THREAD_LOCKS[lock_path] = lock
        return lock


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Acquire a re-entrant cross-thread and cross-process exclusive lock for `path`."""
    lock_path = _lock_path_for(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    tlock = _get_thread_lock(lock_path)

    held: dict[Path, int] = getattr(_THREAD_STATE, "held", None)
    if held is None:
        held = {}
        _THREAD_STATE.held = held

    tlock.acquire()
    fd: int | None = None
    depth = held.get(lock_path, 0)
    try:
        if depth == 0:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
        held[lock_path] = depth + 1
        try:
            yield
        finally:
            remaining = held.get(lock_path, 1) - 1
            if remaining <= 0:
                held.pop(lock_path, None)
            else:
                held[lock_path] = remaining
    finally:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        tlock.release()


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically replace `path` via a unique sibling temp file and fsync."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def atomic_write_json(
    path: Path,
    payload: Any,
    *,
    indent: int | None = 2,
    allow_nan: bool = False,
) -> None:
    """Atomically serialize JSON to `path`."""
    serialized = json.dumps(payload, ensure_ascii=False, indent=indent, allow_nan=allow_nan) + "\n"
    atomic_write_text(path, serialized)
