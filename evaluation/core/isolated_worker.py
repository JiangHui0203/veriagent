"""Reusable offline subprocess worker helpers for isolated verifier evaluations."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional, Sequence


def disable_network_sockets(reason: str = "Network is disabled in offline evaluation") -> None:
    """Block outbound socket connections inside an isolated worker subprocess."""

    def _deny(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError(reason)

    socket.create_connection = _deny  # type: ignore[assignment]
    socket.socket.connect = _deny  # type: ignore[assignment]
    socket.socket.connect_ex = _deny  # type: ignore[assignment]


def run_isolated_python_worker(
    worker_script: Path,
    args: Sequence[str],
    payload: Any,
    *,
    cwd: Optional[Path] = None,
    timeout_seconds: float = 1800.0,
) -> dict[str, Any]:
    """Run a Python worker script with `-I -B` isolation, JSON stdin, and JSON stdout."""
    cmd = [sys.executable, "-I", "-B", str(Path(worker_script).resolve()), *args]
    proc = subprocess.run(
        cmd,
        input=json.dumps(payload, ensure_ascii=False),
        text=True,
        capture_output=True,
        cwd=str(cwd) if cwd is not None else None,
        timeout=timeout_seconds,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Isolated worker {worker_script.name} exited {proc.returncode}: {proc.stderr[-1500:]}"
        )
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise ValueError(f"Isolated worker {worker_script.name} must return a JSON object")
    return data
