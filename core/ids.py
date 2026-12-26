"""Unified immutable identifier generators and validators across VeriAgent."""

from __future__ import annotations

import re
import uuid


READABLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def validate_readable_id(value: str, *, label: str = "id") -> str:
    """Validate that an identifier is non-empty, path-safe, and readable."""
    if not isinstance(value, str) or not READABLE_ID_RE.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"{label} must be a simple readable identifier: {value!r}")
    return value


def _mint(prefix: str, length: int = 12) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:length]}"


def new_task_id(prefix: str = "tsk") -> str:
    return _mint(prefix, 12)


def new_run_id(prefix: str = "run") -> str:
    return _mint(prefix, 12)


def new_trace_id() -> str:
    return _mint("trc", 12)


def new_receipt_id() -> str:
    return _mint("rcp", 12)


def new_eval_id() -> str:
    return _mint("evl", 12)


def new_bad_case_id() -> str:
    return _mint("bc", 12)


def new_dataset_id(kind: str = "ds") -> str:
    clean = re.sub(r"[^a-z0-9_]+", "_", kind.strip().lower()).strip("_") or "ds"
    return _mint(clean, 12)


def new_experiment_id() -> str:
    return _mint("exp", 12)
