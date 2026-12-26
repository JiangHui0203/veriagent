"""Canonical SHA-256 hashing utilities shared across all VeriAgent planes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def canonical_json(value: Any) -> str:
    """Serialize `value` deterministically (matches historical memory/store.digest)."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonical_sha256(value: Any) -> str:
    """Compute SHA-256 hex digest of a canonicalized JSON-compatible object."""
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def text_sha256(text: str) -> str:
    """Compute SHA-256 hex digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_sha256(path: Path) -> str:
    """Compute streaming SHA-256 hex digest of a file on disk."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def short_hash(value: Any, *, length: int = 16) -> str:
    """Compute a fixed-length prefix of canonical_sha256."""
    return canonical_sha256(value)[:length]
