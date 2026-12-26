"""Lightweight version stamping and provenance metadata."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional


SCHEMA_VERSION = "2.0"


@lru_cache(maxsize=4)
def current_git_sha(repo_root: Optional[Path] = None) -> Optional[str]:
    """Read HEAD commit SHA directly from .git without spawning a subprocess."""
    root = Path(repo_root).resolve() if repo_root is not None else Path(__file__).resolve().parents[1]
    git_dir = root / ".git"
    if git_dir.is_file():
        # Worktree/submodule pointer: `gitdir: <path>`
        try:
            text = git_dir.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                git_dir = (root / text.split(":", 1)[1].strip()).resolve()
        except OSError:
            return None
    head = git_dir / "HEAD"
    if not head.is_file():
        return None
    try:
        ref_line = head.read_text(encoding="utf-8").strip()
        if ref_line.startswith("ref: "):
            ref_path = git_dir / ref_line[5:].strip()
            if ref_path.is_file():
                return ref_path.read_text(encoding="utf-8").strip()[:40]
            packed = git_dir / "packed-refs"
            if packed.is_file():
                target = ref_line[5:].strip()
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if not line.startswith("#") and " " in line:
                        sha, ref_name = line.split(" ", 1)
                        if ref_name.strip() == target:
                            return sha.strip()[:40]
            return None
        return ref_line[:40] if ref_line else None
    except OSError:
        return None


@dataclass(frozen=True)
class VersionStamp:
    schema_version: str = SCHEMA_VERSION
    code_git_sha: Optional[str] = None
    dataset_sha256: str = ""
    metric_contract_sha256: str = ""
    model_id: str = ""
    prompt_version: str = ""
    verifier_version: str = "v2"
    eval_version: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Optional[dict[str, Any]]) -> "VersionStamp":
        if not payload or not isinstance(payload, dict):
            return cls()
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in payload.items() if k in known})
